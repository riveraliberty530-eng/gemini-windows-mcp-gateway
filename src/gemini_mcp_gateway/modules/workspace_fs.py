"""Workspace filesystem module with automatic pre-write backup and one-click restore.

Supports both execution.mode == "local" (native Python I/O) and execution.mode == "ssh"
(VPS relay -> Windows OpenSSH via base64-encoded PowerShell payload).
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import shutil
import uuid
from pathlib import Path
from typing import Any

from ..config import GatewayConfig
from ..executor import run_command
from ..security import SecurityError, display_path, resolve_safe_path, sanitize_message
from . import ToolDefinition, ToolRegistry


def _create_backup(cfg: GatewayConfig, target: Path) -> Path | None:
    if not cfg.workspace.auto_backup_on_write or not target.is_file():
        return None
    backup_root = cfg.backup_dir_path
    backup_root.mkdir(parents=True, exist_ok=True)
    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    safe_name = target.name.replace(" ", "_")
    backup_path = backup_root / f"{safe_name}.{ts}.{uuid.uuid4().hex[:6]}.bak"
    shutil.copy2(target, backup_path)
    return backup_path


def _run_remote_fs_op(cfg: GatewayConfig, op: str, payload: dict[str, Any]) -> str:
    """Execute a workspace filesystem operation on the remote Windows host over SSH."""
    req = {
        "op": op,
        "root": cfg.workspace.root,
        "backup_dir": cfg.workspace.backup_dir,
        "allow_outside": cfg.workspace.allow_outside_workspace,
        "auto_backup": cfg.workspace.auto_backup_on_write,
        "blocked": cfg.workspace.blocked_path_patterns,
        "max_bytes": cfg.max_file_size_bytes,
        "payload": payload,
    }
    req_b64 = base64.b64encode(json.dumps(req, ensure_ascii=False).encode("utf-8")).decode("ascii")
    ps_script = f"""
$ErrorActionPreference = 'Stop'
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
try {{
$req = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String('{req_b64}')) | ConvertFrom-Json
$rootPath = [System.IO.Path]::GetFullPath($req.root)
if (-not (Test-Path -LiteralPath $rootPath)) {{ New-Item -ItemType Directory -Path $rootPath -Force | Out-Null }}

$rootTrim = $rootPath.TrimEnd('\\')

function Get-Rel([string]$full) {{
    if ($full.StartsWith($rootTrim + '\\', [System.StringComparison]::OrdinalIgnoreCase)) {{
        return $full.Substring($rootTrim.Length + 1).Replace('\\', '/')
    }}
    return [System.IO.Path]::GetFileName($full)
}}

function Find-Blocked([string[]]$parts) {{
    foreach ($part in $parts) {{
        if (-not $part) {{ continue }}
        $c = $part.ToLowerInvariant()
        if ($c -match '^[a-z]:[\\\\/]?$') {{ continue }}
        if ($c.Contains(':')) {{ $c = $c.Split(':')[0] }}
        $c = $c.TrimEnd(' ', '.')
        if (-not $c) {{ continue }}
        foreach ($pat in $req.blocked) {{
            $p = ([string]$pat).ToLowerInvariant().Trim()
            if (-not $p) {{ continue }}
            if ($p.IndexOfAny([char[]]@('*', '?', '[')) -ge 0) {{
                if ($c -like $p) {{ return [string]$pat }}
            }} elseif ($c -eq $p) {{
                return [string]$pat
            }}
        }}
    }}
    return $null
}}

function Resolve-Safe([string]$raw) {{
    $combined = if ([System.IO.Path]::IsPathRooted($raw)) {{ $raw }} else {{ Join-Path $rootPath $raw }}
    $full = [System.IO.Path]::GetFullPath($combined)
    $inside = ($full -eq $rootPath) -or ($full -eq $rootTrim) -or $full.StartsWith($rootTrim + '\\', [System.StringComparison]::OrdinalIgnoreCase)
    if (-not $req.allow_outside) {{
        if (-not $inside) {{ throw "Access denied: path '$raw' escapes workspace root." }}
        # Refuse to traverse symlinks / junctions / mount points below the root: GetFullPath is
        # purely lexical, so a junction inside the workspace could otherwise point anywhere.
        $cur = $rootTrim
        foreach ($seg in ($full.Substring($rootTrim.Length).TrimStart('\\') -split '\\\\')) {{
            if (-not $seg) {{ continue }}
            $cur = $cur + '\\' + $seg
            $item = Get-Item -LiteralPath $cur -Force -ErrorAction SilentlyContinue
            if ($null -eq $item) {{ break }}
            if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {{
                throw "Access denied: path '$raw' traverses a symlink or junction."
            }}
        }}
    }}
    $relParts = if ($inside) {{ $full.Substring($rootTrim.Length).TrimStart('\\') -split '\\\\' }} else {{ $full -split '\\\\' }}
    $hit = Find-Blocked (@($relParts) + @(($raw -split '[\\\\/]')[-1]))
    if ($hit) {{ throw "Access denied: path matches blocked sensitive pattern '$hit'." }}
    return $full
}}

function Make-Backup([string]$targetFile) {{
    if (-not $req.auto_backup -or -not (Test-Path -LiteralPath $targetFile -PathType Leaf)) {{ return $null }}
    $bRoot = if ([System.IO.Path]::IsPathRooted($req.backup_dir)) {{ $req.backup_dir }} else {{ Join-Path $rootPath $req.backup_dir }}
    if (-not (Test-Path -LiteralPath $bRoot)) {{ New-Item -ItemType Directory -Path $bRoot -Force | Out-Null }}
    $ts = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmss_ffffffZ')
    $rand = [Guid]::NewGuid().ToString('N').Substring(0, 6)
    $safeName = ([System.IO.Path]::GetFileName($targetFile)) -replace ' ', '_'
    $bPath = Join-Path $bRoot "$safeName.$ts.$rand.bak"
    Copy-Item -LiteralPath $targetFile -Destination $bPath -Force
    return $bPath
}}

switch ($req.op) {{
    'list_dir' {{
        $target = Resolve-Safe ($req.payload.path)
        if (-not (Test-Path -LiteralPath $target -PathType Container)) {{ throw "Directory does not exist: $($req.payload.path)" }}
        Write-Output "Type  Size        Modified (UTC)        Name"
        Write-Output "----  ----------  --------------------  ----"
        Get-ChildItem -LiteralPath $target -Force | Sort-Object @{{Expression={{-not $_.PSIsContainer}}}}, Name | ForEach-Object {{
            $kind = if ($_.PSIsContainer) {{ 'DIR ' }} else {{ 'FILE' }}
            $sz = if ($_.PSIsContainer) {{ '-' }} else {{ $_.Length.ToString() }}
            $mt = $_.LastWriteTimeUtc.ToString('yyyy-MM-dd HH:mm:ss')
            Write-Output ("{{0}}  {{1,10}}  {{2}}  {{3}}" -f $kind, $sz, $mt, $_.Name)
        }}
    }}
    'read_file' {{
        $target = Resolve-Safe ($req.payload.path)
        if (-not (Test-Path -LiteralPath $target -PathType Leaf)) {{ throw "File not found: $($req.payload.path)" }}
        $info = Get-Item -LiteralPath $target
        if ($info.Length -gt $req.max_bytes) {{ throw "File exceeds configured size limit." }}
        $bytes = [System.IO.File]::ReadAllBytes($target)
        if ($req.payload.encoding -eq 'base64') {{
            Write-Output ([System.Convert]::ToBase64String($bytes))
        }} else {{
            Write-Output ($utf8NoBom.GetString($bytes))
        }}
    }}
    'write_file' {{
        $target = Resolve-Safe ($req.payload.path)
        $parent = [System.IO.Path]::GetDirectoryName($target)
        if ($parent -and -not (Test-Path -LiteralPath $parent)) {{ [System.IO.Directory]::CreateDirectory($parent) | Out-Null }}
        $bytes = if ($req.payload.encoding -eq 'base64') {{
            [System.Convert]::FromBase64String($req.payload.content)
        }} else {{
            $utf8NoBom.GetBytes($req.payload.content)
        }}
        if ($bytes.Length -gt $req.max_bytes) {{ throw "Payload exceeds configured size limit." }}
        $bak = Make-Backup $target
        [System.IO.File]::WriteAllBytes($target, $bytes)
        $msg = "Wrote $($bytes.Length) bytes to $($req.payload.path)"
        if ($bak) {{ $msg += " (backup: $(Get-Rel $bak))" }}
        Write-Output $msg
    }}
    'edit_file' {{
        $target = Resolve-Safe ($req.payload.path)
        if (-not (Test-Path -LiteralPath $target -PathType Leaf)) {{ throw "File not found: $($req.payload.path)" }}
        $text = [System.IO.File]::ReadAllText($target, $utf8NoBom)
        $oldStr = [string]$req.payload.old_string
        $newStr = [string]$req.payload.new_string
        if ($oldStr.Length -eq 0) {{ throw "old_string must not be empty." }}
        $idx = $text.IndexOf($oldStr, [System.StringComparison]::Ordinal)
        if ($idx -lt 0) {{ throw "old_string not found in target file." }}
        $secondIdx = $text.IndexOf($oldStr, $idx + [Math]::Max(1, $oldStr.Length), [System.StringComparison]::Ordinal)
        if (($secondIdx -ge 0) -and (-not $req.payload.replace_all)) {{
            throw "old_string matched multiple times; set replace_all=true or provide more context."
        }}
        $bak = Make-Backup $target
        $updated = if ($req.payload.replace_all) {{ $text.Replace($oldStr, $newStr) }} else {{ $text.Substring(0, $idx) + $newStr + $text.Substring($idx + $oldStr.Length) }}
        [System.IO.File]::WriteAllText($target, $updated, $utf8NoBom)
        $msg = "Updated $($req.payload.path)"
        if ($bak) {{ $msg += " (backup: $(Get-Rel $bak))" }}
        Write-Output $msg
    }}
    'restore_file' {{
        $target = Resolve-Safe ($req.payload.path)
        $bakSrc = Resolve-Safe ($req.payload.backup)
        if (-not (Test-Path -LiteralPath $bakSrc -PathType Leaf)) {{ throw "Backup file not found: $($req.payload.backup)" }}
        $bRootRaw = if ([System.IO.Path]::IsPathRooted($req.backup_dir)) {{ $req.backup_dir }} else {{ Join-Path $rootPath $req.backup_dir }}
        $bRoot = [System.IO.Path]::GetFullPath($bRootRaw)
        if (-not $bakSrc.StartsWith($bRoot.TrimEnd('\\') + '\\', [System.StringComparison]::OrdinalIgnoreCase)) {{
            throw "Restore source must be located inside the configured backup directory."
        }}
        $preBak = Make-Backup $target
        $tParent = [System.IO.Path]::GetDirectoryName($target)
        if ($tParent -and -not (Test-Path -LiteralPath $tParent)) {{ [System.IO.Directory]::CreateDirectory($tParent) | Out-Null }}
        Copy-Item -LiteralPath $bakSrc -Destination $target -Force
        $msg = "Restored $($req.payload.path) from $($req.payload.backup)"
        if ($preBak) {{ $msg += " (previous version backed up to: $(Get-Rel $preBak))" }}
        Write-Output $msg
    }}
}}
}} catch {{
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}}
"""
    result = run_command(cfg, ps_script)
    if result.exit_code != 0:
        detail = result.stderr.strip() or result.stdout.strip() or f"Remote FS operation failed (exit={result.exit_code})"
        raise RuntimeError(sanitize_message(cfg, detail))
    return result.stdout.rstrip("\r\n")


def register_workspace_fs_tools(registry: ToolRegistry, cfg: GatewayConfig) -> None:
    def list_dir(args: dict[str, Any]) -> str:
        raw_path = args.get("path", ".")
        if cfg.execution.mode == "ssh":
            return _run_remote_fs_op(cfg, "list_dir", {"path": raw_path})
        target = resolve_safe_path(cfg, raw_path)
        if not target.exists():
            raise FileNotFoundError(f"Directory does not exist: {raw_path}")
        if not target.is_dir():
            raise NotADirectoryError(f"Not a directory: {raw_path}")

        rows = ["Type  Size        Modified (UTC)        Name", "----  ----------  --------------------  ----"]
        for entry in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            stat = entry.stat()
            kind = "DIR " if entry.is_dir() else "FILE"
            size = "-" if entry.is_dir() else str(stat.st_size)
            mtime = dt.datetime.fromtimestamp(stat.st_mtime, tz=dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            rows.append(f"{kind}  {size:>10}  {mtime}  {entry.name}")
        return "\n".join(rows)

    def read_file(args: dict[str, Any]) -> str:
        raw_path = args["path"]
        encoding = args.get("encoding", "text")
        if cfg.execution.mode == "ssh":
            return _run_remote_fs_op(cfg, "read_file", {"path": raw_path, "encoding": encoding})
        target = resolve_safe_path(cfg, raw_path)
        if not target.is_file():
            raise FileNotFoundError(f"File not found: {raw_path}")
        size = target.stat().st_size
        if size > cfg.max_file_size_bytes:
            raise ValueError(
                f"File size ({size} bytes) exceeds limit ({cfg.server.max_file_size_mb} MB). "
                "Process large files locally via scripts instead."
            )
        if encoding == "base64":
            return base64.b64encode(target.read_bytes()).decode("ascii")
        return target.read_text(encoding="utf-8")

    def write_file(args: dict[str, Any]) -> str:
        raw_path = args["path"]
        content = args["content"]
        encoding = args.get("encoding", "text")
        if cfg.execution.mode == "ssh":
            return _run_remote_fs_op(cfg, "write_file", {"path": raw_path, "content": content, "encoding": encoding})
        target = resolve_safe_path(cfg, raw_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        backup = _create_backup(cfg, target)
        if encoding == "base64":
            data = base64.b64decode(content)
            if len(data) > cfg.max_file_size_bytes:
                raise ValueError(f"Payload exceeds {cfg.server.max_file_size_mb} MB limit.")
            target.write_bytes(data)
            written = len(data)
        else:
            data = content.encode("utf-8")
            if len(data) > cfg.max_file_size_bytes:
                raise ValueError(f"Payload exceeds {cfg.server.max_file_size_mb} MB limit.")
            target.write_bytes(data)
            written = len(data)
        msg = f"Wrote {written} bytes to {raw_path}"
        if backup:
            msg += f" (backup: {display_path(cfg, backup)})"
        return msg

    def edit_file(args: dict[str, Any]) -> str:
        raw_path = args["path"]
        old_string = args["old_string"]
        new_string = args["new_string"]
        replace_all = bool(args.get("replace_all", False))
        if not isinstance(old_string, str) or old_string == "":
            raise ValueError("old_string must not be empty.")
        if cfg.execution.mode == "ssh":
            return _run_remote_fs_op(
                cfg,
                "edit_file",
                {"path": raw_path, "old_string": old_string, "new_string": new_string, "replace_all": replace_all},
            )
        target = resolve_safe_path(cfg, raw_path)
        if not target.is_file():
            raise FileNotFoundError(f"File not found: {raw_path}")
        text = target.read_text(encoding="utf-8")
        count = text.count(old_string)
        if count == 0:
            raise ValueError("old_string not found in target file.")
        if count > 1 and not replace_all:
            raise ValueError(
                f"old_string matched {count} times; provide a more specific snippet or set replace_all=true."
            )
        backup = _create_backup(cfg, target)
        updated = text.replace(old_string, new_string) if replace_all else text.replace(old_string, new_string, 1)
        target.write_text(updated, encoding="utf-8")
        msg = f"Updated {raw_path} ({count if replace_all else 1} replacement(s))"
        if backup:
            msg += f" (backup: {display_path(cfg, backup)})"
        return msg

    def restore_file(args: dict[str, Any]) -> str:
        raw_path = args["path"]
        raw_backup = args["backup"]
        if cfg.execution.mode == "ssh":
            return _run_remote_fs_op(cfg, "restore_file", {"path": raw_path, "backup": raw_backup})
        target = resolve_safe_path(cfg, raw_path)
        backup = resolve_safe_path(cfg, raw_backup)
        if not backup.is_file():
            raise FileNotFoundError(f"Backup file not found: {raw_backup}")
        if not backup.is_relative_to(cfg.backup_dir_path.resolve()):
            raise SecurityError("Restore source must be located inside the configured backup directory.")
        pre_restore_backup = _create_backup(cfg, target)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(backup, target)
        msg = f"Restored {raw_path} from {raw_backup}"
        if pre_restore_backup:
            msg += f" (previous version backed up to: {display_path(cfg, pre_restore_backup)})"
        return msg

    registry.register(
        ToolDefinition(
            name="list_dir",
            description="List files and subdirectories inside the workspace.",
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "default": ".", "description": "Path relative to workspace root."}
                },
            },
            handler=list_dir,
            mutating=False,
        )
    )
    registry.register(
        ToolDefinition(
            name="read_file",
            description="Read a file as UTF-8 text or base64 binary (enforces configured size limit).",
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Target file path."},
                    "encoding": {"type": "string", "enum": ["text", "base64"], "default": "text"},
                },
                "required": ["path"],
            },
            handler=read_file,
            mutating=False,
        )
    )
    registry.register(
        ToolDefinition(
            name="write_file",
            description="Write UTF-8 text or base64 binary to a file with automatic pre-write snapshot backup.",
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Target file path."},
                    "content": {"type": "string", "description": "File content (text or base64)."},
                    "encoding": {"type": "string", "enum": ["text", "base64"], "default": "text"},
                },
                "required": ["path", "content"],
            },
            handler=write_file,
            mutating=True,
        )
    )
    registry.register(
        ToolDefinition(
            name="edit_file",
            description="Replace exact text in a UTF-8 file with automatic pre-edit snapshot backup.",
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old_string": {"type": "string"},
                    "new_string": {"type": "string"},
                    "replace_all": {"type": "boolean", "default": False},
                },
                "required": ["path", "old_string", "new_string"],
            },
            handler=edit_file,
            mutating=True,
        )
    )
    registry.register(
        ToolDefinition(
            name="restore_file",
            description="Restore a file from a snapshot backup created by write_file or edit_file.",
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Target file path to restore."},
                    "backup": {"type": "string", "description": "Backup file path returned by write_file/edit_file."},
                },
                "required": ["path", "backup"],
            },
            handler=restore_file,
            mutating=True,
        )
    )
