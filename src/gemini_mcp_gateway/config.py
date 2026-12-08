"""Configuration loader with JSON file + environment variable overrides."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


MIN_AUTH_TOKEN_LENGTH = 32

# Matched case-insensitively against EVERY path component (directory and file names).
# Entries containing * ? [ are shell-style globs; plain entries match a component exactly.
DEFAULT_BLOCKED_PATH_PATTERNS: tuple[str, ...] = (
    # directories that hold credentials
    ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".git", "secrets",
    # dotenv files
    ".env", ".env.*", "*.env",
    # private keys / certificates / keystores
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*",
    "*.pem", "*.pem.*", "*.key", "*.key.*", "*.ppk", "*.p12", "*.pfx", "*.jks", "*.keystore", "*.kdbx",
    # credential stores
    ".git-credentials", ".netrc", "_netrc", ".npmrc", ".pypirc", ".pgpass",
    "credentials", "credentials.*", "secrets.*", "*secret*", "*.token",
)


@dataclass
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8765
    mcp_path: str = "/mcp"
    auth_token: str = ""
    read_only: bool = False
    server_name: str = "gemini-windows-mcp-gateway"
    max_file_size_mb: int = 20
    default_command_timeout_sec: int = 60
    max_command_timeout_sec: int = 300
    # Origins allowed to call the HTTP endpoint from a browser. Requests with any other
    # Origin header are rejected (DNS-rebinding / cross-site protection). Server-to-server
    # clients such as Gemini's backend normally send no Origin header at all.
    allowed_origins: list[str] = field(default_factory=lambda: ["https://gemini.google.com"])
    # Max concurrent HTTP requests handled at once (slow-client DoS protection).
    max_concurrent_requests: int = 16


@dataclass
class WorkspaceConfig:
    root: str = "./workspace"
    backup_dir: str = "_backups"
    logs_dir: str = "logs"
    allow_outside_workspace: bool = False
    auto_backup_on_write: bool = True
    blocked_path_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_BLOCKED_PATH_PATTERNS))


@dataclass
class ExecutionConfig:
    """Execution backend: 'local' (Windows direct) or 'ssh' (VPS relay -> Windows OpenSSH)."""

    mode: str = "local"
    shell: str = "powershell"
    ssh_host: str = ""
    ssh_port: int = 22
    ssh_user: str = ""
    ssh_key_path: str = ""
    ssh_strict_host_key_checking: str = "yes"
    # Optional path to a known_hosts file pinned for the Windows host (recommended).
    ssh_known_hosts_path: str = ""
    # ssh client binary and extra raw arguments (e.g. ["-J", "jump-host"]).
    ssh_command: str = "ssh"
    sftp_command: str = "sftp"
    # Reuse one SSH connection for upload + exec (ControlMaster; ignored on Windows clients).
    ssh_multiplex: bool = True
    ssh_extra_args: list[str] = field(default_factory=list)
    dangerous_command_guard: bool = True


@dataclass
class ModulesConfig:
    """Modular capability switches. Advanced modules are disabled by default."""

    workspace_fs: bool = True
    # Shell execution grants full control of the Windows account the gateway runs as.
    # The workspace sandbox and the dangerous-command guard do NOT apply to it.
    shell_exec: bool = False
    background_jobs: bool = False
    desktop_automation: bool = False
    desktop_driver_command: str = ""


@dataclass
class GatewayConfig:
    server: ServerConfig = field(default_factory=ServerConfig)
    workspace: WorkspaceConfig = field(default_factory=WorkspaceConfig)
    execution: ExecutionConfig = field(default_factory=ExecutionConfig)
    modules: ModulesConfig = field(default_factory=ModulesConfig)

    @property
    def workspace_root_path(self) -> Path:
        return Path(self.workspace.root).expanduser().resolve()

    @property
    def backup_dir_path(self) -> Path:
        p = Path(self.workspace.backup_dir)
        return p if p.is_absolute() else (self.workspace_root_path / p)

    @property
    def logs_dir_path(self) -> Path:
        p = Path(self.workspace.logs_dir)
        return p if p.is_absolute() else (self.workspace_root_path / p)

    @property
    def max_file_size_bytes(self) -> int:
        return max(1, self.server.max_file_size_mb) * 1024 * 1024

    @property
    def max_http_body_bytes(self) -> int:
        # base64 inflates by 4/3 and JSON-RPC framing adds a little; leave 1 MiB headroom.
        return int(self.max_file_size_bytes * 4 / 3) + 1024 * 1024


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _load_dotenv(dotenv_path: Path) -> None:
    """Minimal .env parser without external dependencies."""
    if not dotenv_path.is_file():
        return
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if not key or key in os.environ:
            continue
        if val.startswith("<") and val.endswith(">"):
            # Unfilled template placeholder: ignore so it cannot shadow config.json.
            continue
        os.environ[key] = val


def _apply_section(target: Any, data: dict[str, Any]) -> None:
    for key, value in data.items():
        if hasattr(target, key):
            setattr(target, key, value)


def load_config(config_path: str | Path | None = None, env_file: str | Path | None = None) -> GatewayConfig:
    """Load configuration.

    Precedence (highest first): real environment variables > .env file > config.json > defaults.
    Unfilled ``<PLACEHOLDER>`` values in .env are ignored.
    """
    if env_file:
        _load_dotenv(Path(env_file))
    elif Path(".env").is_file():
        _load_dotenv(Path(".env"))

    cfg = GatewayConfig()

    resolved_config = config_path or os.environ.get("MCP_CONFIG_PATH")
    if resolved_config:
        path_obj = Path(resolved_config)
        if path_obj.is_file():
            raw = json.loads(path_obj.read_text(encoding="utf-8"))
            if isinstance(raw.get("server"), dict):
                _apply_section(cfg.server, raw["server"])
            if isinstance(raw.get("workspace"), dict):
                _apply_section(cfg.workspace, raw["workspace"])
            if isinstance(raw.get("execution"), dict):
                _apply_section(cfg.execution, raw["execution"])
            if isinstance(raw.get("modules"), dict):
                _apply_section(cfg.modules, raw["modules"])

    # Environment variable overrides
    env = os.environ
    if env.get("MCP_HOST"):
        cfg.server.host = env["MCP_HOST"]
    if env.get("MCP_PORT"):
        cfg.server.port = int(env["MCP_PORT"])
    if env.get("MCP_PATH"):
        cfg.server.mcp_path = env["MCP_PATH"]
    if env.get("MCP_AUTH_TOKEN"):
        cfg.server.auth_token = env["MCP_AUTH_TOKEN"]
    if env.get("MCP_READ_ONLY"):
        cfg.server.read_only = _parse_bool(env.get("MCP_READ_ONLY"), cfg.server.read_only)
    if env.get("MCP_WORKSPACE_ROOT"):
        cfg.workspace.root = env["MCP_WORKSPACE_ROOT"]
    if env.get("MCP_ALLOW_OUTSIDE_WORKSPACE"):
        cfg.workspace.allow_outside_workspace = _parse_bool(
            env.get("MCP_ALLOW_OUTSIDE_WORKSPACE"), cfg.workspace.allow_outside_workspace
        )
    if env.get("MCP_EXECUTION_MODE"):
        cfg.execution.mode = env["MCP_EXECUTION_MODE"].strip().lower()
    if env.get("MCP_SSH_HOST"):
        cfg.execution.ssh_host = env["MCP_SSH_HOST"]
    if env.get("MCP_SSH_PORT"):
        cfg.execution.ssh_port = int(env["MCP_SSH_PORT"])
    if env.get("MCP_SSH_USER"):
        cfg.execution.ssh_user = env["MCP_SSH_USER"]
    if env.get("MCP_SSH_KEY_PATH"):
        cfg.execution.ssh_key_path = env["MCP_SSH_KEY_PATH"]
    if env.get("MCP_SSH_KNOWN_HOSTS_PATH"):
        cfg.execution.ssh_known_hosts_path = env["MCP_SSH_KNOWN_HOSTS_PATH"]
    if env.get("MCP_ALLOWED_ORIGINS"):
        cfg.server.allowed_origins = [o.strip() for o in env["MCP_ALLOWED_ORIGINS"].split(",") if o.strip()]
    if env.get("MCP_ENABLE_WORKSPACE_FS"):
        cfg.modules.workspace_fs = _parse_bool(env.get("MCP_ENABLE_WORKSPACE_FS"), cfg.modules.workspace_fs)
    if env.get("MCP_ENABLE_SHELL_EXEC"):
        cfg.modules.shell_exec = _parse_bool(env.get("MCP_ENABLE_SHELL_EXEC"), cfg.modules.shell_exec)
    if env.get("MCP_ENABLE_BACKGROUND_JOBS"):
        cfg.modules.background_jobs = _parse_bool(
            env.get("MCP_ENABLE_BACKGROUND_JOBS"), cfg.modules.background_jobs
        )
    if env.get("MCP_ENABLE_DESKTOP_AUTOMATION"):
        cfg.modules.desktop_automation = _parse_bool(
            env.get("MCP_ENABLE_DESKTOP_AUTOMATION"), cfg.modules.desktop_automation
        )
    if env.get("MCP_DESKTOP_DRIVER_COMMAND"):
        cfg.modules.desktop_driver_command = env["MCP_DESKTOP_DRIVER_COMMAND"]

    if not cfg.server.mcp_path.startswith("/"):
        cfg.server.mcp_path = "/" + cfg.server.mcp_path

    return cfg
