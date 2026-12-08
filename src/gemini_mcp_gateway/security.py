"""Security helpers: path sandboxing, token verification, and dangerous command guardrails."""

from __future__ import annotations

import fnmatch
import hmac
import re
from pathlib import Path, PureWindowsPath

from .config import MIN_AUTH_TOKEN_LENGTH, GatewayConfig


class SecurityError(PermissionError):
    """Raised when a request violates workspace or command security rules."""


PLACEHOLDER_TOKEN_PREFIXES = ("<REPLACE_", "<YOUR_")

# NOTE: this guard is a speed bump against accidental damage by a well-behaved model.
# It is a regex blocklist and CANNOT stop a determined or prompt-injected caller: anyone who
# can call run_powershell already controls the Windows account the gateway runs as.
_DANGEROUS_COMMAND_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("disk-format", re.compile(r"\b(format-volume|format\s+[a-z]:|diskpart|clear-disk)\b", re.IGNORECASE)),
    ("system-power", re.compile(r"\b(shutdown|restart-computer|stop-computer)\b", re.IGNORECASE)),
    (
        "recursive-force-delete",
        re.compile(r"\b(remove-item|rm|ri|rd|del|erase|rmdir)\b.*(-recurse|-force|/s\b|/q\b|-rf\b)", re.IGNORECASE),
    ),
    ("registry-delete", re.compile(r"\b(reg\s+delete|remove-itemproperty)\b", re.IGNORECASE)),
    ("firewall-disable", re.compile(r"\b(set-netfirewallprofile.*disabled|netsh\s+advfirewall.*off)\b", re.IGNORECASE)),
    ("dotnet-delete", re.compile(r"\[\s*(system\.)?io\.(directory|file)\s*\]\s*::\s*delete", re.IGNORECASE)),
    ("shadow-copy-delete", re.compile(r"\b(vssadmin|wbadmin)\b.*\bdelete\b", re.IGNORECASE)),
]


def is_placeholder_token(token: str) -> bool:
    stripped = token.strip()
    return any(stripped.startswith(prefix) for prefix in PLACEHOLDER_TOKEN_PREFIXES)


def validate_http_auth_token(token: str) -> None:
    """Refuse to serve HTTP without a real, long token. There is no 'auth disabled' mode."""
    stripped = (token or "").strip()
    if not stripped:
        raise ValueError(
            "Refusing to start HTTP server without auth_token. Set MCP_AUTH_TOKEN to a random value of at least "
            f"{MIN_AUTH_TOKEN_LENGTH} characters, e.g. python -c \"import secrets;print(secrets.token_urlsafe(32))\"."
        )
    if is_placeholder_token(stripped):
        raise ValueError(
            "Refusing to start HTTP server with placeholder auth_token. "
            "Set a strong random MCP_AUTH_TOKEN in .env or config.json."
        )
    if len(stripped) < MIN_AUTH_TOKEN_LENGTH:
        raise ValueError(f"auth_token is too short; use at least {MIN_AUTH_TOKEN_LENGTH} random characters.")


def tokens_equal(expected_token: str, provided: str) -> bool:
    if not expected_token or not provided:
        return False
    return hmac.compare_digest(expected_token.encode("utf-8"), provided.encode("utf-8"))


def verify_bearer_token(expected_token: str, auth_header: str | None) -> bool:
    """Constant-time check for Bearer token. An empty expected token never authenticates."""
    if not expected_token:
        return False
    if not auth_header:
        return False
    prefix = "Bearer "
    if not auth_header.startswith(prefix):
        return False
    provided = auth_header[len(prefix) :].strip()
    return tokens_equal(expected_token, provided)


def _component_blocked(component: str, pattern: str) -> bool:
    if any(ch in pattern for ch in "*?["):
        return fnmatch.fnmatchcase(component, pattern)
    return component == pattern


def find_blocked_pattern(cfg: GatewayConfig, parts: list[str]) -> str | None:
    """Return the first blocklist pattern matching any path component (case-insensitive)."""
    lowered = []
    for part in parts:
        comp = part.lower()
        if ":" in comp and not re.fullmatch(r"[a-z]:[\\/]?", comp):
            comp = comp.split(":", 1)[0]  # NTFS alternate data stream suffix (name.key::$DATA)
        comp = comp.rstrip(" .")  # Win32 ignores trailing dots/spaces (name.key. == name.key)
        if comp and comp not in ("/", "\\"):
            lowered.append(comp)
    for pattern in cfg.workspace.blocked_path_patterns:
        pat = pattern.lower().strip()
        if not pat:
            continue
        for comp in lowered:
            if _component_blocked(comp, pat):
                return pattern
    return None


def resolve_safe_path(cfg: GatewayConfig, raw_path: str) -> Path:
    """Resolve a user-supplied path against workspace root and enforce sandbox & blocklist."""
    root = cfg.workspace_root_path
    candidate = Path(raw_path).expanduser()
    resolved = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()

    if not cfg.workspace.allow_outside_workspace:
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise SecurityError(
                f"Access denied: path '{raw_path}' escapes workspace root (symlinks/junctions are resolved). "
                "Enable workspace.allow_outside_workspace only if explicitly intended."
            ) from exc

    rel_parts = list(resolved.relative_to(root).parts) if resolved.is_relative_to(root) else list(resolved.parts)
    hit = find_blocked_pattern(cfg, rel_parts + [raw_path.replace("\\", "/").split("/")[-1]])
    if hit:
        raise SecurityError(f"Access denied: path matches blocked sensitive pattern '{hit}'.")

    return resolved


def check_command_safety(cfg: GatewayConfig, command: str) -> None:
    """Reject destructive commands when read_only or dangerous_command_guard is enabled."""
    if cfg.server.read_only:
        raise SecurityError("Shell execution is disabled in read-only mode.")
    if not cfg.execution.dangerous_command_guard:
        return
    for label, pattern in _DANGEROUS_COMMAND_PATTERNS:
        if pattern.search(command):
            raise SecurityError(
                f"Blocked potentially destructive command (rule: {label}). "
                "Perform destructive system actions manually or adjust execution.dangerous_command_guard."
            )


def display_path(cfg: GatewayConfig, path: Path | str) -> str:
    """Render a path relative to the workspace root so absolute host paths never reach the model."""
    p = Path(path)
    try:
        return p.resolve().relative_to(cfg.workspace_root_path).as_posix()
    except (ValueError, OSError):
        return p.name


def sanitize_message(cfg: GatewayConfig, text: str) -> str:
    """Strip host-identifying details (workspace absolute path, SSH host/user) from error text."""
    if not text:
        return text
    out = text
    roots = {str(cfg.workspace.root), str(cfg.workspace_root_path)}
    if cfg.execution.mode == "ssh":
        roots.add(str(PureWindowsPath(cfg.workspace.root)))
    for r in sorted((r for r in roots if r and r not in (".", "/")), key=len, reverse=True):
        for variant in {r, r.replace("\\", "/"), r.replace("/", "\\")}:
            out = re.sub(re.escape(variant), "<workspace>", out, flags=re.IGNORECASE)
    for secret in (cfg.execution.ssh_host, cfg.execution.ssh_user, cfg.execution.ssh_key_path):
        if secret and len(secret) >= 3:
            out = re.sub(re.escape(secret), "<redacted>", out, flags=re.IGNORECASE)
    return out
