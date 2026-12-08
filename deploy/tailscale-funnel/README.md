# Tailscale Funnel 接入指南（无云服务器一键 HTTPS 方案）

如果你已在 Windows 上安装 Tailscale 并开启了 MagicDNS 与 HTTPS 证书，可以用一条命令将本地网关暴露为固定 HTTPS 地址。

## 快速步骤

1. 在 Tailscale 管理后台启用 **MagicDNS**、**HTTPS Certificates** 以及当前节点的 **Funnel** 权限。
2. 启动本地网关（务必设置高强度 `MCP_AUTH_TOKEN`）：
   ```powershell
   python -m gemini_mcp_gateway --transport http --config config.json
   ```
3. 开启 Tailscale Funnel 映射到本机端口：
   ```powershell
   tailscale funnel 8765
   ```
4. 使用 Tailscale 分配的固定 HTTPS 地址（形如 `https://<your-node>.<your-tailnet>.ts.net/mcp`）接入 Gemini 网页版自定义连接器。

## 安全提醒

- Tailscale Funnel 会将端口暴露至公网。网关在未设置至少 32 位 `MCP_AUTH_TOKEN` 时会拒绝启动；如无必要，不要开启 `shell_exec` / `background_jobs`。
- 在部分网络环境下，Tailscale Funnel 跨区中继可能存在波动；如需国内网络高稳定性，优先推荐 `deploy/vps-relay/` 方案。
