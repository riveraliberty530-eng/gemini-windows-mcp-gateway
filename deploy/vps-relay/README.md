# 自有云服务器中转 + 谷歌官方 IP 白名单部署指南（高稳定推荐）

相比免费临时隧道（重启换域名导致 Gemini 网页版「始终允许」授权失效），本方案通过 **自有固定公网 VPS + Tailscale 私网加密组网 + Windows OpenSSH 公钥认证 + Nginx 谷歌官方 IP 白名单**，实现长期稳定、域名固定、公网攻击面极小的连接架构。

## 拓扑架构

```text
Gemini Web (Google Cloud)
   │  HTTPS POST /mcp (Token 鉴权，可选 Google 自有 IP 段白名单)
   ▼
Cloud VPS (Nginx / Caddy + gemini-mcp-gateway)
   │  Tailscale 加密私网 + OpenSSH 公钥认证 (禁止密码登录) + SFTP
   ▼
Local Windows Workstation (工作区文件 / PowerShell / 后台任务 / 可选桌面自动化)
```

## 部署步骤

### 1. 在 Windows 电脑启用 OpenSSH Server 与 Tailscale

1. 安装并启动 Windows 内置 OpenSSH Server，仅启用公钥认证并保留 SFTP 子系统（参考本目录 `windows-sshd_config.example`）。建议新建一个**非管理员**的专用 Windows 账户给网关使用。
2. 在 Windows 电脑与云服务器同时登录同一个 Tailscale 账号，使双方可通过私网地址互通。
3. 在云服务器上生成专用 SSH 密钥对（如 `ssh-keygen -t ed25519`），将公钥写入 Windows 的 `authorized_keys`，私钥仅保存在云服务器本机（权限 `chmod 600`）。
4. 固定 Windows 主机指纹（网关默认 `StrictHostKeyChecking=yes`）：
   ```bash
   ssh-keyscan -t ed25519 <WINDOWS_TAILSCALE_IP> > /opt/gemini-mcp-gateway/known_hosts
   ssh-keygen -lf /opt/gemini-mcp-gateway/known_hosts   # 与 Windows 上 ssh-keygen -lf $env:ProgramData\ssh\ssh_host_ed25519_key.pub 的结果核对
   ```

### 2. 在云服务器部署网关服务

```bash
git clone <YOUR_REPO_URL> /opt/gemini-mcp-gateway
cd /opt/gemini-mcp-gateway
cp .env.example .env
cp config.example.json config.json
```

在 `.env` 或 `config.json` 中配置：

- `MCP_EXECUTION_MODE=ssh`
- `MCP_SSH_HOST=<YOUR_WINDOWS_TAILSCALE_IP_OR_HOSTNAME>`
- `MCP_SSH_USER=<YOUR_WINDOWS_SSH_USER>`
- `MCP_SSH_KEY_PATH=/path/to/your/ssh_private_key`
- `MCP_SSH_KNOWN_HOSTS_PATH=/opt/gemini-mcp-gateway/known_hosts`
- `MCP_AUTH_TOKEN=`至少 32 位随机字符（`python3 -c "import secrets; print(secrets.token_urlsafe(32))"`）

安装 systemd 服务：

```bash
sudo cp deploy/vps-relay/gemini-mcp-gateway.service.example /etc/systemd/system/gemini-mcp-gateway.service
# 编辑占位符后启动
sudo systemctl daemon-reload
sudo systemctl enable --now gemini-mcp-gateway
```

### 3. 配置 Nginx 反向代理与谷歌官方 IP 白名单

```bash
# 生成谷歌自有 IP 白名单（goog.json 减去 cloud.json；可加入 crontab 每日更新）
# 注意：白名单只是纵深防御。若 Gemini 连接失败，可先去掉 nginx 模板中的 include/deny 两行排查。
sudo bash deploy/vps-relay/update-google-ips.sh /etc/nginx/snippets/google-ips.conf

# 复制并修改域名与证书路径
sudo cp deploy/vps-relay/nginx-mcp-gateway.conf.example /etc/nginx/sites-available/mcp-gateway.conf
sudo ln -s /etc/nginx/sites-available/mcp-gateway.conf /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

### 4. 在 Gemini 网页版添加自定义连接器

- 连接器地址：`https://mcp.example.com/mcp`，认证填 Bearer Token（`.env` 中的 `MCP_AUTH_TOKEN`）。
- 若连接器无法填写自定义请求头：地址改为 `https://mcp.example.com/mcp/<MCP_AUTH_TOKEN>`（模板已关闭访问日志，避免 token 落盘）。
