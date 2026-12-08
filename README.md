# Gemini Windows MCP Gateway

[English README](./README.en.md)

面向 **Gemini 网页版自定义连接器** 与本地 MCP 客户端打造的 **Windows 工作站级模块化 MCP 网关**。

与市面上仅限「代码目录读写」的轻量桥接工具不同，本项目主打 **工作站级控制能力 + 自有云服务器固定中转 + 谷歌官方 IP 白名单**，同时兼容无服务器用户的 Cloudflare Tunnel、Tailscale Funnel 以及本地 `stdio` 模式。核心运行零第三方依赖（纯 Python 3.10+ 标准库），支持一键打包 Windows 单文件 `.exe`。

## 核心亮点

- **标准 MCP 双传输兼容**：原生实现 Streamable HTTP（`/mcp`）接口，直接适配 Gemini 网页版自定义连接器；同时支持 `--transport stdio`，无缝接入 Claude Desktop、Cursor、Codex、Grok CLI 等本地客户端。
- **高稳定多模式穿透**：
  - **主打推荐 — 自有云服务器中转 + 谷歌官方 IP 白名单**：通过固定公网域名 + Tailscale 私网加密组网 + Windows OpenSSH 公钥认证，彻底告别临时隧道重启换域名导致授权失效的烦恼，附完整 Nginx / Caddy 模板与谷歌 IP 自动同步脚本。
  - **无服务器可选**：内置 Cloudflare Tunnel 与 Tailscale Funnel 接入文档，零服务器成本也能 5 分钟跑通。
- **能力模块化开关（安全优先）**：
  - **默认开启**：工作区文件读写（带**写前自动快照与一键回滚**），受工作区沙箱与敏感文件黑名单约束。
  - **默认关闭，需显式开启**：PowerShell 命令执行、后台长任务管理（跨 SSH 会话存活，独立日志与退出码）。
  - **可选高级模块（默认关闭）**：桌面窗口控件检查（AX）与全屏键鼠控制（GUI）驱动桥接、专业本地软件（Photoshop / Krita / Illustrator / OBS / ComfyUI）脚本联动指南。
- **安全措施**：强制鉴权（未设置或短于 32 字符的 token 拒绝启动）、Origin 与 Content-Type 校验、工作区沙箱（解析符号链接/junction，拒绝穿越）、敏感路径 glob 黑名单、`--read-only` 只读模式、写前自动备份、返回信息不暴露主机绝对路径与 SSH 地址、内置仓库脱敏扫描脚本。详见下方「安全模型」。

## 架构总览

```text
模式 1：高稳定云服务器中转（推荐，国内网络长期稳定）
Gemini Web ──HTTPS /mcp (Token 鉴权，可选 Google IP 白名单)──► Cloud VPS (Nginx + Gateway)
                                                           │ Tailscale + OpenSSH (仅公钥) + SFTP
                                                           ▼
                                                  Local Windows Workstation

模式 2：本机直连穿透（无云服务器）
Gemini Web ──HTTPS /mcp──► Cloudflare Tunnel / Tailscale Funnel ──► Local Windows Gateway

模式 3：本地桌面客户端（stdio）
Claude / Cursor / Codex ──stdin/stdout──► gemini-mcp-gateway --transport stdio
```

## 5 分钟快速上手

### 1. 准备配置文件

```powershell
git clone <YOUR_REPO_URL>
cd gemini-windows-mcp-gateway
copy .env.example .env
copy config.example.json config.json
```

编辑 `.env` 或 `config.json`，至少修改以下两项：
- `MCP_AUTH_TOKEN`：**必填**，至少 32 位随机字符，可用 `python -c "import secrets; print(secrets.token_urlsafe(32))"` 生成。HTTP 模式下未设置会拒绝启动。
- `MCP_WORKSPACE_ROOT`：设置你的本地工作区目录（默认 `./workspace`）。不要把 `.env`、`config.json` 放进工作区。

配置优先级：系统环境变量 > `.env` > `config.json` > 内置默认值。`.env` 中仍为 `<占位符>` 的行会被忽略。

### 2. 启动网关

**方式 A：Streamable HTTP 模式（用于 Gemini 网页版）**

```powershell
$env:PYTHONPATH = "src"
python -m gemini_mcp_gateway --transport http --config config.json
```

如需独立只读入口（完全禁用写入、编辑与命令行执行）：

```powershell
python -m gemini_mcp_gateway --transport http --config config.json --port 8766 --read-only
```

**方式 B：本地 stdio 模式（用于本地 MCP 客户端）**

```powershell
python -m gemini_mcp_gateway --transport stdio --config config.json
```

### 3. 选择公网接入方式

| 方案 | 适用场景 | 域名稳定性 | 配置文档 |
| :--- | :--- | :--- | :--- |
| **自有云服务器 + 谷歌 IP 白名单**（推荐） | 追求长期稳定、国内网络低波动、最小公网暴露面 | 固定域名 | [deploy/vps-relay/README.md](./deploy/vps-relay/README.md) |
| **Cloudflare Tunnel** | 无云服务器，已有自有域名或临时体验 | 固定域名 / 临时随机 | [deploy/cloudflare-tunnel/README.md](./deploy/cloudflare-tunnel/README.md) |
| **Tailscale Funnel** | 已使用 Tailscale，想一条命令开启 HTTPS | 固定 `*.ts.net` | [deploy/tailscale-funnel/README.md](./deploy/tailscale-funnel/README.md) |

## 在 Gemini 网页版中鉴权

网关支持两种等价的鉴权方式，任选其一：

1. 请求头 `Authorization: Bearer <MCP_AUTH_TOKEN>`，连接器地址填 `https://你的域名/mcp`。
2. 客户端无法自定义请求头时，把 token 放进路径：`https://你的域名/mcp/<MCP_AUTH_TOKEN>`。使用这种方式时请关闭反向代理的访问日志（仓库内 Nginx/Caddy 模板已默认关闭）。

> 说明：本项目尚未逐一验证 Gemini 网页版自定义连接器支持哪些鉴权字段（它可能只支持 OAuth 或不支持自定义请求头）。如果 Bearer 方式连不上，请改用第 2 种。网关不提供「免鉴权」模式。

## 模块与工具清单

| 模块 | 配置开关 | 默认状态 | 包含工具 |
| :--- | :--- | :--- | :--- |
| 工作区文件管理 | `modules.workspace_fs` | 开启 | `list_dir`、`read_file`、`write_file`（自动备份）、`edit_file`（自动备份）、`restore_file`（一键回滚） |
| 命令行执行 | `modules.shell_exec` | **关闭** | `run_powershell`（支持超时上限与高危命令拦截） |
| 后台长任务管理 | `modules.background_jobs` | **关闭** | `start_background_job`、`list_jobs`、`get_job_status`、`read_job_log`、`stop_background_job` |
| 桌面界面控制（AX/GUI） | `modules.desktop_automation` | **关闭** | `desktop_ax`、`desktop_gui`（见 [docs/desktop-automation.md](./docs/desktop-automation.md)） |

专业软件脚本联动（Photoshop / Krita / Illustrator / OBS / ComfyUI）请参考 [docs/creative-apps-extension.md](./docs/creative-apps-extension.md)，通用工作区指令规范模板请参考 [AGENTS.example.md](./AGENTS.example.md)。

## 安全模型（请务必阅读）

- **鉴权是唯一真正的访问控制。** 谷歌 IP 白名单、隐藏路径等只是纵深防御。token 泄露等于对方拿到了下面列出的全部能力。
- **开启 `shell_exec` 或 `background_jobs` = 交出整个 Windows 账户。** 这两个模块可以执行任意 PowerShell，工作区沙箱、敏感文件黑名单都不约束它们。高危命令拦截只是基于正则的「防手滑」，无法阻止有意绕过或被提示词注入的模型。只在你愿意完全交给 AI 控制的账户上开启，推荐使用专用的非管理员 Windows 账户。
- **只开 `workspace_fs` 时**，访问范围限定在工作区内：路径会解析符号链接与 junction，穿越到工作区外会被拒绝；`.ssh`、`.git`、`.env*`、私钥、证书、`.git-credentials`、`.npmrc`、`.netrc`、`*secret*` 等默认拒绝访问（可在 `workspace.blocked_path_patterns` 调整）。
- **提示词注入风险**：Gemini 读到的网页、文件内容可能诱导它调用工具。建议对写入和命令执行保持人工确认，或使用 `--read-only` 入口。
- **SSH 中转模式**：Windows 端请使用专用非管理员账户、仅公钥登录、只监听 Tailscale 地址，并开启 SFTP 子系统（大脚本经 SFTP 暂存到 `%USERPROFILE%\.mcpgw`）。中转机默认 `StrictHostKeyChecking=yes`，请先用 `ssh-keyscan` 生成并核对 `known_hosts`，再通过 `MCP_SSH_KNOWN_HOSTS_PATH` 指定。
- 发现安全问题请按 [SECURITY.md](./SECURITY.md) 私下报告。

## 打包 Windows 单文件可执行程序

本仓库内置本地打包脚本与 GitHub Actions 自动构建流水线：

```powershell
# 本地打包（需安装 pyinstaller）
pip install -r requirements-dev.txt
.\scripts\build_exe.ps1
```

推送版本标签（如 `v1.1.0`）时，GitHub Actions 将自动运行单元测试、敏感信息扫描，构建 Windows 单文件 `gemini-mcp-gateway.exe`（附 SHA256 校验文件）并发布到 GitHub Release。exe 未做代码签名，Windows SmartScreen 可能提示风险，请核对 SHA256。

## 测试与敏感信息防泄露自检

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
python scripts/scan_secrets.py .
```

真实 Windows OpenSSH 集成测试（可选，需要一台可 SSH 登录的 Windows 机器和一个空目录）：

```bash
MCP_IT_SSH_HOST=<host> MCP_IT_SSH_USER=<user> MCP_IT_WORKSPACE='<WINDOWS_EMPTY_SCRATCH_DIR>' \
MCP_IT_SSH_KEY_PATH=~/.ssh/id_ed25519 MCP_IT_SSH_KNOWN_HOSTS=./known_hosts \
PYTHONPATH=src python -m unittest tests.test_ssh_integration -v
```

## 开源协议

本项目基于 [MIT License](./LICENSE) 开源。
