# Changelog

## 1.1.0 (unreleased)

Security
- HTTP mode refuses to start without an auth token of at least 32 characters; there is no unauthenticated mode.
- Requests with a foreign `Origin` are rejected (403) and POST bodies must be `application/json` (415), closing cross-site / DNS-rebinding access from browsers.
- Token may also be supplied as the last path segment (`/mcp/<token>`) for clients that cannot send headers.
- SSH mode: the workspace sandbox now refuses paths that traverse symlinks, junctions or mount points (previously a junction inside the workspace could read files outside it).
- Path blocklist rewritten as case-insensitive globs over every path component, extended to `.git`, `.aws`, `.kube`, `id_ecdsa*`, `*.ppk`, `.git-credentials`, `.npmrc`, `.netrc`, `*secret*`, `*.pem.*`, and others; trailing dots/spaces and NTFS stream suffixes are normalised.
- `shell_exec` and `background_jobs` are now **disabled by default**.
- Tool output and errors no longer expose absolute host paths, the SSH host or user.
- `/health` returns only `{"status": "ok"}`.
- Concurrent request cap and per-connection socket timeout (slow-client DoS).
- SSH defaults to `StrictHostKeyChecking=yes` with optional pinned `known_hosts`.

Fixes
- SSH mode works with real Windows OpenSSH: scripts are no longer placed on the command line (cmd.exe 8191-char limit); large scripts are staged over SFTP, and exit codes survive a PowerShell DefaultShell.
- Remote background jobs are launched through WMI and survive the SSH session; status reports real exit codes from a state file.
- Command timeouts kill the whole process tree (locally) or the SSH session (remote).
- Subprocesses no longer inherit the stdio transport's stdin.
- `edit_file` rejects an empty `old_string` instead of corrupting the file.
- Remote log paths are handled as Windows paths on a Linux relay.
- Streamable HTTP: stateless (no fake session ids), GET/DELETE on `/mcp` return 405, protocol version is negotiated instead of echoed, `MCP-Protocol-Version` is validated, 401 carries `WWW-Authenticate`.
- Desktop driver command lines keep Windows backslashes.
- `.env` placeholders no longer override `config.json`; precedence is documented.
- Request body limit follows `max_file_size_mb` (base64 overhead included).

Deployment / build
- Google IP allowlist now uses goog.json minus cloud.json and rolls back if `nginx -t` fails.
- Nginx template: `http2 on`, access log off; Caddy template: real allowlist snippet; systemd unit: `PYTHONPATH` and stronger sandboxing; sshd template: Match blocks last, Tailscale-only listen, SFTP required; Cloudflare template: removed `noTLSVerify`.
- `build_exe.ps1` checks PyInstaller's exit code and writes a SHA256 file; CI uses least-privilege permissions and publishes a GitHub Release on version tags.
- New opt-in integration test against a real Windows OpenSSH server (`tests/test_ssh_integration.py`).
