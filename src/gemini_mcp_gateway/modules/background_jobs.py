"""Detached background job management module for long-running tasks (>300s).

Supports both local Windows execution and remote SSH execution (VPS relay -> Windows).
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
import subprocess
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any

from ..config import GatewayConfig
from ..executor import run_command
from ..security import check_command_safety, sanitize_message
from . import ToolDefinition, ToolRegistry


@dataclass
class JobRecord:
    job_id: str
    name: str
    command: str
    log_path: str
    started_at: str
    remote: bool = False
    process: subprocess.Popen[bytes] | None = field(default=None, repr=False)
    pid: int | None = None
    exit_path: str = ""
    stopped: bool = False

    @property
    def log_name(self) -> str:
        # Remote log paths are Windows paths even when the gateway runs on Linux.
        return PureWindowsPath(self.log_path).name if self.remote else Path(self.log_path).name

    def local_status_dict(self) -> dict[str, Any]:
        if self.process is None:
            state = "unknown"
            exit_code = None
        else:
            rc = self.process.poll()
            state = "running" if rc is None else ("stopped" if self.stopped else "exited")
            exit_code = rc
        return {
            "job_id": self.job_id,
            "name": self.name,
            "pid": self.pid,
            "state": state,
            "exit_code": exit_code,
            "started_at": self.started_at,
            "log_file": self.log_name,
        }


# Remote launcher: writes a runner script next to the log and starts it through WMI
# (Win32_Process.Create). Processes started this way are children of the WMI provider host,
# NOT of sshd, so they survive the SSH session (sshd kills its session job on disconnect).
_REMOTE_START = r"""
$ErrorActionPreference = 'Stop'
$req = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String('__REQ__')) | ConvertFrom-Json
$root = [System.IO.Path]::GetFullPath($req.root)
$logsDir = if ([System.IO.Path]::IsPathRooted($req.logs_dir)) { $req.logs_dir } else { Join-Path $root $req.logs_dir }
if (-not (Test-Path -LiteralPath $logsDir)) { [System.IO.Directory]::CreateDirectory($logsDir) | Out-Null }
$base = Join-Path $logsDir $req.base_name
$logPath = $base + '.log'; $errPath = $base + '.log.err'; $exitPath = $base + '.exit'; $runner = $base + '.runner.ps1'
$userScript = $base + '.ps1'
$header = "`$ProgressPreference = 'SilentlyContinue'`r`n[Console]::OutputEncoding = [System.Text.Encoding]::UTF8`r`n`$OutputEncoding = [System.Text.Encoding]::UTF8`r`n"
[System.IO.File]::WriteAllText($userScript, $header + $req.command, (New-Object System.Text.UTF8Encoding($true)))
function Q([string]$s) { return "'" + $s.Replace("'", "''") + "'" }
$runnerText = @"
`$p = Start-Process -FilePath $(Q $req.shell) -ArgumentList @('-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',$(Q ('"' + $userScript + '"'))) -WorkingDirectory $(Q $root) -RedirectStandardOutput $(Q $logPath) -RedirectStandardError $(Q $errPath) -NoNewWindow -PassThru
`$null = `$p.Handle
`$p.WaitForExit()
[System.IO.File]::WriteAllText($(Q $exitPath), [string]`$p.ExitCode)
"@
[System.IO.File]::WriteAllText($runner, $runnerText, (New-Object System.Text.UTF8Encoding($true)))
$line = '"' + $req.shell + '" -NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + $runner + '"'
$startup = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ ShowWindow = [uint16]0 }
$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $line; CurrentDirectory = $root; ProcessStartupInformation = $startup }
if ($r.ReturnValue -ne 0) { throw "Win32_Process.Create failed with code $($r.ReturnValue)" }
@{ pid = [int]$r.ProcessId; log_path = $logPath; exit_path = $exitPath } | ConvertTo-Json -Compress
"""

_REMOTE_STATUS = r"""
$req = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String('__REQ__')) | ConvertFrom-Json
$code = $null
if (Test-Path -LiteralPath $req.exit_path) { $code = ([System.IO.File]::ReadAllText($req.exit_path)).Trim() }
$p = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $([int]$req.pid)" -ErrorAction SilentlyContinue
$alive = ($null -ne $p) -and ($p.CommandLine -like ('*' + $req.marker + '*'))
$state = if ($alive) { 'running' } elseif ($null -ne $code) { 'exited' } else { 'exited' }
@{ state = $state; exit_code = $code } | ConvertTo-Json -Compress
"""


def _b64json(obj: dict[str, Any]) -> str:
    return base64.b64encode(json.dumps(obj, ensure_ascii=False).encode("utf-8")).decode("ascii")


class JobManager:
    def __init__(self, cfg: GatewayConfig) -> None:
        self.cfg = cfg
        self._jobs: dict[str, JobRecord] = {}
        self._lock = threading.Lock()

    def _get(self, job_id: str) -> JobRecord:
        with self._lock:
            rec = self._jobs.get(job_id)
        if rec is None:
            raise ValueError(f"Job not found: {job_id}")
        return rec

    def start_job(self, command: str, name: str = "background-job") -> dict[str, Any]:
        check_command_safety(self.cfg, command)
        job_id = uuid.uuid4().hex[:10]
        ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safe_name = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in name)[:40] or "job"
        base_name = f"{safe_name}_{ts}_{job_id}"

        if self.cfg.execution.mode == "ssh":
            return self._start_remote_job(job_id, name, command, base_name, ts)

        logs_dir = self.cfg.logs_dir_path
        logs_dir.mkdir(parents=True, exist_ok=True)
        log_path = logs_dir / f"{base_name}.log"

        shell = self.cfg.execution.shell or "powershell"
        wrapped = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; $ProgressPreference='SilentlyContinue'; " + command
        encoded = base64.b64encode(wrapped.encode("utf-16-le")).decode("ascii")
        argv = [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"]
        if len(encoded) < 30000:
            argv += ["-EncodedCommand", encoded]
        else:
            script_path = logs_dir / f"{base_name}.ps1"
            script_path.write_text(wrapped, encoding="utf-8-sig")
            argv += ["-File", str(script_path)]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        with log_path.open("wb") as log_fp:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=log_fp,
                stderr=subprocess.STDOUT,
                cwd=str(self.cfg.workspace_root_path) if self.cfg.workspace_root_path.exists() else None,
                creationflags=creationflags,
            )

        record = JobRecord(
            job_id=job_id,
            name=name,
            command=command,
            log_path=str(log_path),
            started_at=ts,
            remote=False,
            process=proc,
            pid=proc.pid,
        )
        with self._lock:
            self._jobs[job_id] = record
        return record.local_status_dict()

    def _start_remote_job(self, job_id: str, name: str, command: str, base_name: str, ts: str) -> dict[str, Any]:
        req = {
            "root": self.cfg.workspace.root,
            "logs_dir": self.cfg.workspace.logs_dir,
            "base_name": base_name,
            "shell": self.cfg.execution.shell or "powershell",
            "command": command,
        }
        res = run_command(self.cfg, _REMOTE_START.replace("__REQ__", _b64json(req)))
        if res.exit_code != 0:
            raise RuntimeError("Failed to start remote job: " + sanitize_message(self.cfg, res.stderr.strip() or res.stdout.strip()))
        data = json.loads(res.stdout.strip().splitlines()[-1])
        record = JobRecord(
            job_id=job_id,
            name=name,
            command=command,
            log_path=data["log_path"],
            started_at=ts,
            remote=True,
            pid=int(data["pid"]),
            exit_path=data["exit_path"],
        )
        with self._lock:
            self._jobs[job_id] = record
        return self.get_status(job_id)

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            ids = list(self._jobs)
        return [self.get_status(jid) for jid in ids]

    def get_status(self, job_id: str) -> dict[str, Any]:
        rec = self._get(job_id)
        if not rec.remote:
            return rec.local_status_dict()
        marker = PureWindowsPath(rec.log_path).stem  # unique base name, guards against PID reuse
        req = {"pid": rec.pid, "exit_path": rec.exit_path, "marker": marker}
        res = run_command(self.cfg, _REMOTE_STATUS.replace("__REQ__", _b64json(req)))
        state, exit_code = "unknown", None
        try:
            data = json.loads(res.stdout.strip().splitlines()[-1])
            state = data.get("state") or "unknown"
            raw_code = data.get("exit_code")
            exit_code = int(raw_code) if raw_code not in (None, "") else None
        except (ValueError, IndexError):
            pass
        if rec.stopped and state != "running":
            state = "stopped"
        return {
            "job_id": rec.job_id,
            "name": rec.name,
            "pid": rec.pid,
            "state": state,
            "exit_code": exit_code,
            "started_at": rec.started_at,
            "log_file": rec.log_name,
        }

    def read_log(self, job_id: str, tail_lines: int = 100) -> str:
        rec = self._get(job_id)
        limit = max(1, min(int(tail_lines), 1000))
        if not rec.remote:
            log_path = Path(rec.log_path)
            if not log_path.is_file():
                return "(log file not created yet)"
            raw = log_path.read_bytes()
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = raw.decode("gbk", errors="replace")
            return "\n".join(text.splitlines()[-limit:])
        path_b64 = base64.b64encode(rec.log_path.encode("utf-8")).decode("ascii")
        ps = (
            f"$p = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String('{path_b64}')); "
            f"$out = @(); "
            f"if (Test-Path -LiteralPath $p) {{ $out += (Get-Content -LiteralPath $p -Tail {limit} -Encoding UTF8) }}; "
            f"$ep = $p + '.err'; "
            f"if ((Test-Path -LiteralPath $ep) -and ((Get-Item -LiteralPath $ep).Length -gt 0)) {{ "
            f"$out += '--- STDERR ---'; $out += (Get-Content -LiteralPath $ep -Tail {limit} -Encoding UTF8) }}; "
            f"if ($out.Count -eq 0) {{ '(log file not created yet)' }} else {{ $out -join [Environment]::NewLine }}"
        )
        res = run_command(self.cfg, ps)
        return res.stdout.rstrip("\r\n")

    def stop_job(self, job_id: str) -> dict[str, Any]:
        rec = self._get(job_id)
        rec.stopped = True
        if not rec.remote:
            if rec.process and rec.process.poll() is None:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/PID", str(rec.process.pid), "/T", "/F"],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                    )
                else:
                    rec.process.terminate()
                try:
                    rec.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    rec.process.kill()
            return rec.local_status_dict()
        marker = PureWindowsPath(rec.log_path).stem
        run_command(
            self.cfg,
            f"$p = Get-CimInstance -ClassName Win32_Process -Filter 'ProcessId = {int(rec.pid)}' -ErrorAction SilentlyContinue; "
            f"if ($p -and $p.CommandLine -like '*{marker}*') {{ & taskkill.exe /PID {int(rec.pid)} /T /F | Out-Null }}",
        )
        return self.get_status(job_id)


def register_background_job_tools(registry: ToolRegistry, cfg: GatewayConfig) -> None:
    manager = JobManager(cfg)

    registry.register(
        ToolDefinition(
            name="start_background_job",
            description="Launch a long-running command in the background and stream output to workspace logs/.",
            input_schema={
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Command to execute asynchronously."},
                    "name": {"type": "string", "default": "background-job", "description": "Human-readable label."},
                },
                "required": ["command"],
            },
            handler=lambda args: json.dumps(
                manager.start_job(args["command"], args.get("name", "background-job")), ensure_ascii=False, indent=2
            ),
            mutating=True,
        )
    )
    registry.register(
        ToolDefinition(
            name="list_jobs",
            description="List background jobs managed by this gateway session.",
            input_schema={"type": "object", "properties": {}},
            handler=lambda _args: json.dumps(manager.list_jobs(), ensure_ascii=False, indent=2),
            mutating=False,
        )
    )
    registry.register(
        ToolDefinition(
            name="get_job_status",
            description="Check the running status and exit code of a background job.",
            input_schema={
                "type": "object",
                "properties": {"job_id": {"type": "string"}},
                "required": ["job_id"],
            },
            handler=lambda args: json.dumps(manager.get_status(args["job_id"]), ensure_ascii=False, indent=2),
            mutating=False,
        )
    )
    registry.register(
        ToolDefinition(
            name="read_job_log",
            description="Read the tail of a background job's log file.",
            input_schema={
                "type": "object",
                "properties": {
                    "job_id": {"type": "string"},
                    "tail_lines": {"type": "integer", "default": 100, "minimum": 1, "maximum": 1000},
                },
                "required": ["job_id"],
            },
            handler=lambda args: manager.read_log(args["job_id"], int(args.get("tail_lines", 100))),
            mutating=False,
        )
    )
    registry.register(
        ToolDefinition(
            name="stop_background_job",
            description="Terminate a running background job.",
            input_schema={
                "type": "object",
                "properties": {"job_id": {"type": "string"}},
                "required": ["job_id"],
            },
            handler=lambda args: json.dumps(manager.stop_job(args["job_id"]), ensure_ascii=False, indent=2),
            mutating=True,
        )
    )
