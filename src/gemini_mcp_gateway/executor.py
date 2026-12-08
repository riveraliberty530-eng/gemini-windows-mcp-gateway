"""Command execution backend supporting local Windows shell and SSH-over-Tailscale relay.

Large scripts are never placed on the command line (cmd.exe caps it at 8191 characters and
Windows OpenSSH runs remote commands through its DefaultShell, cmd.exe by default):

* local mode: the script is written to a private temp ``.ps1`` and run with a tiny bootstrap.
* ssh mode: small scripts are embedded in the bootstrap (single round trip); larger ones are
  uploaded over SFTP to ``~/.mcpgw/`` on the Windows host first, then run and deleted.
  stdin is deliberately NOT used: when the DefaultShell is PowerShell, the outer shell races the
  child for stdin and payloads are lost intermittently (verified against Windows OpenSSH 9.x).

The script's exit code is reported on stderr as a sentinel line, because a PowerShell
DefaultShell collapses every exit code to 0/1.
"""

from __future__ import annotations

import base64
import os
import subprocess
import tempfile
import uuid
from dataclasses import dataclass

from .config import GatewayConfig

EXIT_SENTINEL = "__MCP_GW_EXIT__:"
# Keep the whole remote command comfortably under cmd.exe's 8191-character limit.
MAX_INLINE_REMOTE_COMMAND = 7000
REMOTE_STAGING_DIR = ".mcpgw"


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _bootstrap(path_expr: str, embedded_b64: str | None = None) -> str:
    """PowerShell that runs the script at ``path_expr`` (optionally writing it there first),
    deletes it, and reports the exit code via the stderr sentinel."""
    parts = [
        "$ProgressPreference='SilentlyContinue';",
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;",
        "$OutputEncoding=[System.Text.Encoding]::UTF8;",
        f"$__f={path_expr};",
    ]
    if embedded_b64 is not None:
        parts.append(
            "[System.IO.File]::WriteAllText($__f,[System.Text.Encoding]::UTF8.GetString("
            f"[System.Convert]::FromBase64String('{embedded_b64}')),(New-Object System.Text.UTF8Encoding($true)));"
        )
    parts += [
        "$__c=0;",
        "try{ $global:LASTEXITCODE=0; & $__f; $__ok=$?;",
        " if($LASTEXITCODE -is [int] -and $LASTEXITCODE -ne 0){$__c=$LASTEXITCODE}elseif(-not $__ok){$__c=1} }",
        "catch{ [Console]::Error.WriteLine($_.Exception.Message); $__c=1 }",
        "finally{ Remove-Item -LiteralPath $__f -Force -ErrorAction SilentlyContinue }",
        f"[Console]::Error.WriteLine('{EXIT_SENTINEL}'+$__c);exit $__c",
    ]
    return "".join(parts)


def _encode_ps(script: str) -> str:
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def _ps_invocation(shell: str, bootstrap: str) -> list[str]:
    return [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", _encode_ps(bootstrap)]


@dataclass
class CommandResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False

    def format_output(self) -> str:
        parts = [f"exit={self.exit_code}"]
        if self.timed_out:
            parts.append("status=timed_out")
        if self.stdout:
            parts.append(self.stdout.rstrip())
        if self.stderr:
            parts.append(f"STDERR:\n{self.stderr.rstrip()}")
        return "\n".join(parts)


def _ssh_common_opts(cfg: GatewayConfig) -> list[str]:
    ex = cfg.execution
    opts = [
        "-o", f"StrictHostKeyChecking={ex.ssh_strict_host_key_checking}",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=15",
        "-o", "ServerAliveInterval=30",
    ]
    if ex.ssh_known_hosts_path:
        opts += ["-o", f"UserKnownHostsFile={ex.ssh_known_hosts_path}"]
    if ex.ssh_key_path:
        opts += ["-i", ex.ssh_key_path, "-o", "IdentitiesOnly=yes"]
    if ex.ssh_multiplex and os.name != "nt":
        # Reuse one TCP/SSH connection for the sftp upload + exec pair (OpenSSH client on the relay).
        opts += ["-o", "ControlMaster=auto", "-o", "ControlPath=~/.ssh/mcpgw-%C", "-o", "ControlPersist=120"]
    opts += [str(a) for a in (ex.ssh_extra_args or [])]
    return opts


def _ssh_destination(cfg: GatewayConfig) -> str:
    ex = cfg.execution
    if not ex.ssh_host or not ex.ssh_user:
        raise ValueError("SSH execution mode requires execution.ssh_host and execution.ssh_user.")
    return f"{ex.ssh_user}@{ex.ssh_host}"


def build_ssh_base_argv(cfg: GatewayConfig) -> list[str]:
    """ssh client argv up to and including the destination (no remote command)."""
    dest = _ssh_destination(cfg)
    return [cfg.execution.ssh_command or "ssh", "-n", *_ssh_common_opts(cfg), "-p", str(cfg.execution.ssh_port), dest]


def build_sftp_argv(cfg: GatewayConfig) -> list[str]:
    dest = _ssh_destination(cfg)
    return [cfg.execution.sftp_command or "sftp", "-q", "-b", "-", *_ssh_common_opts(cfg), "-P", str(cfg.execution.ssh_port), dest]


def _remote_shell(cfg: GatewayConfig) -> str:
    shell = cfg.execution.shell or "powershell"
    return f'"{shell}"' if " " in shell else shell


def build_execution_argv(cfg: GatewayConfig, command: str) -> list[str]:
    """argv that runs ``command`` inline (local, or ssh when it fits on the command line).

    Raises ValueError in ssh mode when the command is too large to inline; run_command then
    stages it over SFTP instead.
    """
    shell = cfg.execution.shell or "powershell"
    if cfg.execution.mode == "ssh":
        b64 = base64.b64encode(command.encode("utf-8")).decode("ascii")
        boot = _bootstrap(
            "Join-Path ([System.IO.Path]::GetTempPath()) ('mcpgw_'+[guid]::NewGuid().ToString('N')+'.ps1')", b64
        )
        remote = f"{_remote_shell(cfg)} -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand {_encode_ps(boot)}"
        if len(remote) > MAX_INLINE_REMOTE_COMMAND:
            raise ValueError("command too large to inline")
        return [*build_ssh_base_argv(cfg), remote]
    raise ValueError("local mode stages scripts in a temp file; use run_command")


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill a process and all of its children (PowerShell spawns grandchildren)."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    try:
        proc.kill()
    except OSError:
        pass


def _run_argv(argv: list[str], timeout: int, cwd: str | None, stdin_data: bytes | None = None) -> CommandResult:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        creationflags=creationflags,
    )
    try:
        out_b, err_b = proc.communicate(stdin_data, timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            out_b, err_b = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            out_b, err_b = b"", b""
        stderr, _ = _split_sentinel(_clean_stderr(_decode(err_b)))
        return CommandResult(exit_code=124, stdout=_decode(out_b), stderr=stderr, timed_out=True)
    stderr, sentinel_code = _split_sentinel(_clean_stderr(_decode(err_b)))
    exit_code = sentinel_code if sentinel_code is not None else proc.returncode
    return CommandResult(exit_code=exit_code, stdout=_decode(out_b), stderr=stderr)


def _write_bom_script(path: str, command: str) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="\r\n") as fh:
        fh.write(command)


def run_command(cfg: GatewayConfig, command: str, timeout: int | None = None) -> CommandResult:
    """Run a PowerShell script locally or over SSH (VPS relay -> Windows OpenSSH).

    On timeout the whole local process tree is killed. In SSH mode killing the ssh client
    closes the session, and Windows OpenSSH terminates every process in that session's job.
    """
    effective_timeout = timeout or cfg.server.default_command_timeout_sec
    effective_timeout = max(1, min(int(effective_timeout), cfg.server.max_command_timeout_sec))
    shell = cfg.execution.shell or "powershell"

    if cfg.execution.mode != "ssh":
        fd, path = tempfile.mkstemp(prefix="mcpgw_", suffix=".ps1")
        os.close(fd)
        try:
            _write_bom_script(path, command)
            cwd = str(cfg.workspace_root_path) if cfg.workspace_root_path.exists() else None
            return _run_argv(_ps_invocation(shell, _bootstrap(_ps_quote(path))), effective_timeout, cwd)
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    try:
        return _run_argv(build_execution_argv(cfg, command), effective_timeout, None)
    except ValueError as exc:
        if "too large" not in str(exc):
            raise

    # Stage the script over SFTP, then execute it.
    name = f"{uuid.uuid4().hex}.ps1"
    fd, local = tempfile.mkstemp(prefix="mcpgw_", suffix=".ps1")
    os.close(fd)
    try:
        _write_bom_script(local, command)
        batch = f"-mkdir {REMOTE_STAGING_DIR}\nput \"{local}\" {REMOTE_STAGING_DIR}/{name}\n".encode("utf-8")
        up = _run_argv(build_sftp_argv(cfg), min(effective_timeout, 120), None, stdin_data=batch)
        if up.exit_code != 0:
            return CommandResult(exit_code=up.exit_code, stdout="", stderr="SFTP upload failed: " + (up.stderr or up.stdout))
    finally:
        try:
            os.remove(local)
        except OSError:
            pass
    boot = _bootstrap(f"Join-Path $HOME {_ps_quote(REMOTE_STAGING_DIR + chr(92) + name)}")
    remote = f"{_remote_shell(cfg)} -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand {_encode_ps(boot)}"
    return _run_argv([*build_ssh_base_argv(cfg), remote], effective_timeout, None)


def _split_sentinel(stderr: str) -> tuple[str, int | None]:
    code: int | None = None
    kept: list[str] = []
    for line in stderr.splitlines():
        stripped = line.strip()
        if stripped.startswith(EXIT_SENTINEL):
            try:
                code = int(stripped[len(EXIT_SENTINEL):])
            except ValueError:
                pass
            continue
        kept.append(line)
    return "\n".join(kept), code


def _decode(data: bytes | None) -> str:
    if not data:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        # Native console tools on Chinese Windows may still emit the OEM/ANSI code page.
        for enc in ("gbk", "cp1252"):
            try:
                return data.decode(enc)
            except UnicodeDecodeError:
                continue
        return data.decode("utf-8", errors="replace")


def _clean_stderr(text: str) -> str:
    """PowerShell may serialize error streams as CLIXML when stdout is redirected."""
    if not text.lstrip().startswith("#< CLIXML"):
        return text
    import html
    import re

    parts = re.findall(r'<S S="Error">(.*?)</S>', text, re.S)
    joined = html.unescape("".join(parts))
    return re.sub(r"_x([0-9A-Fa-f]{4})_", lambda m: chr(int(m.group(1), 16)), joined)
