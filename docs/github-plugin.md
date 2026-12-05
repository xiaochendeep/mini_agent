# GitHub 与代码仓库插件

入口：设置 → 插件与能力 → GitHub 与代码仓库 → 配置。
顶部代码仓库快捷入口和 @github 登录入口也跳转到这里。

- MCP：开启「连接 GitHub MCP」，填写 Personal Access Token，保存后在插件卡片查看状态；「重连 / 刷新」可重新连接。
- 默认使用 GitHub 官方 Streamable HTTP 服务 `https://api.githubcopilot.com/mcp/`。
- Token 可填写 `${GITHUB_MCP_TOKEN}`，由服务端环境变量提供。直接填写时沿用现有配置存储，API 返回脱敏值，保留 `********` 不会覆盖原密钥。
- 默认只暴露只读工具；关闭只读后，写入仍受全局审批策略约束。工具前缀为 `github_mcp__`，禁用插件后不再装配这些工具。
- 「仓库下载授权」保留原 Device Flow / PAT、本地仓库列表及导入操作。MCP Token 和下载授权各自独立，不把已有下载凭证自动发往自定义 MCP 地址。
- MCP 操作远端仓库；下载/导入用于本地多仓库工作区。容器部署时，本地导入路径须位于服务端容器可访问的目录内。
- 既有 `github_auth.json`、仓库索引、会话、PVC 和访问端口均不迁移。未配置 MCP 时原有本地功能继续可用。

官方连接说明：https://github.com/github/github-mcp-server#remote-github-mcp-server

验证：`tests/test_github_mcp.py` 使用测试 MCP 服务验证连接、调用、会话装配、只读过滤、网络禁用和密钥脱敏；不需要真实凭证。真实 GitHub 连接需用户配置有效 PAT 后验证。
