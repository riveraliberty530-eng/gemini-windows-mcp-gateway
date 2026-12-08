# Cloudflare Tunnel 接入指南（无云服务器可选方案）

如果你没有自有云服务器，可以直接在 Windows 本机运行 `gemini-mcp-gateway`（`execution.mode = "local"`），并通过 `cloudflared` 暴露 HTTPS 入口。

## 方式 A：固定域名隧道（推荐，重启域名不变）

1. 安装 `cloudflared` 并登录 Cloudflare 账号：
   ```powershell
   cloudflared tunnel login
   cloudflared tunnel create gemini-mcp-gateway
   cloudflared tunnel route dns gemini-mcp-gateway mcp.example.com
   ```
2. 复制 `config.yml.example` 为 `config.yml`，填入你的 Tunnel ID、凭证路径和域名。
3. 启动本地网关与隧道：
   ```powershell
   python -m gemini_mcp_gateway --transport http --config config.json
   cloudflared tunnel --config deploy/cloudflare-tunnel/config.yml run
   ```
4. 在 Gemini 网页版连接器中填入 `https://mcp.example.com/mcp` 和你配置的 `MCP_AUTH_TOKEN`（无法填请求头时用 `https://mcp.example.com/mcp/<MCP_AUTH_TOKEN>`）。

## 方式 B：临时快速隧道（仅用于快速体验）

```powershell
cloudflared tunnel --url http://127.0.0.1:8765
```

> 提示：临时隧道每次重启都会更换随机 `trycloudflare.com` 域名，Gemini 网页版里勾选的权限会失效。长期使用建议使用「固定域名隧道」或「自有云服务器中转 + 谷歌 IP 白名单」方案。
