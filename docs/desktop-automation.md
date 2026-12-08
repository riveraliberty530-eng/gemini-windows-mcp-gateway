# 可选模块：桌面窗口控件检查（AX）与键鼠控制（GUI）

为保障开箱安全，桌面自动化模块在默认配置中处于**关闭状态**（`modules.desktop_automation: false`）。只有在你需要让 AI 观察窗口 UI 树、截屏或操作桌面软件界面时，才按需开启。

## 启用方式

1. 在 Windows 本机准备好支持标准输入输出 JSON 协议的桌面驱动命令行工具（例如基于 Windows UI Automation 的 `cua-driver` 或自定义桥接脚本）。
2. 在 `config.json` 或 `.env` 中显式启用：
   ```json
   {
     "modules": {
       "desktop_automation": true,
       "desktop_driver_command": "your-desktop-driver-cli"
     }
   }
   ```
3. 重启网关后，MCP 工具列表将额外暴露 `desktop_ax` 和 `desktop_gui`。

## 安全最佳实践

- 仅在已登录且有人值守的桌面会话中使用；锁屏状态下 UI 捕获与输入通常不可用。
- 在工作区指令模板 `AGENTS.md` 中明确约定：执行任何会移动鼠标、点击按钮或发送快捷键的操作前，必须先向用户确认目标窗口与动作。
- 避免在截屏窗口中展示密码管理器、私钥或敏感财务页面。
