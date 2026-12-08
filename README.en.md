# Gemini Windows MCP Gateway

[简体中文 README](./README.md)

A **workstation-grade, modular Model Context Protocol (MCP) gateway** connecting **Gemini Web custom connectors** and local MCP clients to a Windows PC.

Unlike lightweight bridges limited to reading and writing code repositories, this project combines **workstation-level control** (workspace snapshots/rollback, PowerShell execution, detached background job management, optional desktop UI/GUI automation, and local creative-app scripting) with a **high-stability Cloud VPS Relay + Google Official IP Allowlist** architecture—while also supporting zero-VPS **Cloudflare Tunnel**, **Tailscale Funnel**, and local **`stdio`** mode.

The core server runs on **Python 3.10+ standard library only** (zero mandatory runtime dependencies) and can be packaged into a single Windows `.exe`.

## Highlights

- **Standard MCP Dual Transport**: Native Streamable HTTP (`/mcp`) for Gemini Web custom connectors, plus `--transport stdio` for local clients (Claude Desktop, Cursor, Codex, Grok CLI).
- **Flexible Exposure Options**:
  - **Flagship — Cloud VPS Relay + Google IP Allowlist**: Fixed HTTPS domain + Tailscale encrypted mesh + public-key-only Windows OpenSSH + optional Google-owned IP allowlist (`goog.json` minus `cloud.json`). No random tunnel URL resets.
  - **Zero-VPS Alternatives**: Ready-to-use guides for Cloudflare Tunnel and Tailscale Funnel.
- **Modular Capability Switches**:
  - **Enabled by default**: Workspace file CRUD with automatic pre-write backup & rollback (`_backups/`), confined to the workspace sandbox.
  - **Disabled by default, opt-in**: PowerShell execution and background jobs (survive the SSH session, with logs and exit codes in `logs/`).
  - **Optional Advanced Modules (disabled by default)**: Desktop accessibility (`AX`) & pixel (`GUI`) driver bridge, plus local creative-app integration guides (Photoshop, Krita, Illustrator, OBS, ComfyUI).
- **Security controls**: mandatory auth (the server refuses to start without a token of at least 32 characters), Origin and Content-Type checks, a workspace sandbox that resolves symlinks/junctions, a glob blocklist for credentials, `--read-only` mode, pre-write backups, host-path redaction in tool output, and a secret-leak scanner (`scripts/scan_secrets.py`). See **Security model** below.

## Quick Start

```powershell
git clone <YOUR_REPO_URL>
cd gemini-windows-mcp-gateway
copy .env.example .env
copy config.example.json config.json

# Edit .env / config.json: MCP_AUTH_TOKEN (required, >= 32 random chars) and MCP_WORKSPACE_ROOT
# python -c "import secrets; print(secrets.token_urlsafe(32))"
$env:PYTHONPATH = "src"
python -m gemini_mcp_gateway --transport http --config config.json
```

For read-only mode (disables all mutating tools and shell execution):

```powershell
python -m gemini_mcp_gateway --transport http --config config.json --port 8766 --read-only
```

For local `stdio` MCP clients:

```powershell
python -m gemini_mcp_gateway --transport stdio --config config.json
```

## Authenticating Gemini Web

Use either form:

1. Header `Authorization: Bearer <MCP_AUTH_TOKEN>` with the URL `https://your-host/mcp`.
2. If the client cannot send custom headers: `https://your-host/mcp/<MCP_AUTH_TOKEN>`. Keep reverse-proxy access logs off (the bundled Nginx/Caddy templates do).

Which auth fields the Gemini Web custom connector accepts has not been verified by this project. If Bearer does not work, use form 2. There is no unauthenticated mode.

## Security model

- **The token is the only real access control.** IP allowlists and hidden paths are defence in depth.
- **Enabling `shell_exec` or `background_jobs` hands over the whole Windows account.** They run arbitrary PowerShell; the workspace sandbox and blocklist do not apply. The destructive-command guard is a regex speed bump, not a security boundary. Use a dedicated non-admin Windows account.
- **With only `workspace_fs`**, access is confined to the workspace: symlinks/junctions are resolved and escapes are refused; `.ssh`, `.git`, `.env*`, private keys, certificates, `.git-credentials`, `.npmrc`, `.netrc`, `*secret*` and similar are blocked by default (`workspace.blocked_path_patterns`).
- **Prompt injection**: content Gemini reads can try to make it call tools. Keep a human in the loop for writes and commands, or expose a `--read-only` endpoint.
- **SSH relay mode**: dedicated non-admin account, key-only auth, listen on the Tailscale address only, SFTP subsystem enabled (large scripts are staged in `%USERPROFILE%\.mcpgw`). The relay defaults to `StrictHostKeyChecking=yes`: build and verify `known_hosts` with `ssh-keyscan`, then set `MCP_SSH_KNOWN_HOSTS_PATH`.
- Report vulnerabilities privately as described in [SECURITY.md](./SECURITY.md).

## Deployment Guides

- **Cloud VPS + Tailscale + Windows OpenSSH + Google IP Allowlist**: [`deploy/vps-relay/README.md`](./deploy/vps-relay/README.md)
- **Cloudflare Tunnel (Zero-VPS)**: [`deploy/cloudflare-tunnel/README.md`](./deploy/cloudflare-tunnel/README.md)
- **Tailscale Funnel (Zero-VPS)**: [`deploy/tailscale-funnel/README.md`](./deploy/tailscale-funnel/README.md)
- **Optional Desktop Automation (AX / GUI)**: [`docs/desktop-automation.md`](./docs/desktop-automation.md)
- **Creative Software Scripting Guide**: [`docs/creative-apps-extension.md`](./docs/creative-apps-extension.md)
- **Workspace Agent Rules Template**: [`AGENTS.example.md`](./AGENTS.example.md)

## Testing & Secret Scan

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
python scripts/scan_secrets.py .
```

Optional integration test against a real Windows OpenSSH server (needs an empty scratch directory):

```bash
MCP_IT_SSH_HOST=<host> MCP_IT_SSH_USER=<user> MCP_IT_WORKSPACE='<WINDOWS_EMPTY_SCRATCH_DIR>' \
MCP_IT_SSH_KEY_PATH=~/.ssh/id_ed25519 MCP_IT_SSH_KNOWN_HOSTS=./known_hosts \
PYTHONPATH=src python -m unittest tests.test_ssh_integration -v
```

## License

Released under the [MIT License](./LICENSE).
