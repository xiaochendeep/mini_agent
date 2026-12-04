# 会话与执行基础改造

## 存储与迁移

Web 服务现在使用 `sessions/sessions.sqlite3` 保存会话快照、任务接收记录与事件，使用 `memory/memory.sqlite3` 保存长期记忆。每条泳道使用原来的独立 PVC。原 JSON 文件保留，首次启动时在事务中一次性导入；损坏的数据会导致启动失败，不会被忽略。导入标记防止删除会话后从旧 JSON 复活。

会话采用 revision 检查，拒绝过期快照覆盖；运行从重新加载会话之前持有文件锁，同一会话串行执行。Web 每个数据目录只有一个运行管理者，第二个进程启动失败。保持一条泳道一个副本，不要增加 Uvicorn workers 或共享此卷运行第二套服务。

任务接收记录含输入、request_id 和指纹。相同会话相同 request_id 的相同请求复用原任务；不同内容返回 409。排队输入也持久化。进程重启后未结束任务标记 interrupted，不自动重放，避免重复写文件或调用外部服务。用户可查看原任务后重新提交。

## 接口

- `POST /api/sessions/{session_id}/runs`：202，提交 `{message, request_id}`，返回任务 `id`。
- `GET /api/sessions/{session_id}/runs`：该会话的持久任务列表。
- `GET /api/runs/{id}`：状态、结束时间和错误。
- `GET /api/runs/{id}/events?after=<seq>`：SSE，事件包含 `id: <seq>`，断线后按序补取。终态读完后关闭流。
- `POST /api/runs/{id}/cancel`：明确请求取消；以最终 cancelled 状态为准。
- 原 `POST /api/sessions/{id}/chat/stream` 保留，支持 request_id，响应头包含 X-Run-ID。关闭连接只停止订阅，不取消任务。

网页显示任务状态和停止按钮，刷新后查询现存任务及待审批操作。持久事件不保证每个 token 落盘，当前模型接口仍是非 token 流式接口。

## 工具契约

所有工具显式填写 `risk="read" | "write" | "destructive"`；缺失或非法风险不能调用，也不发送给模型。未知 MCP 工具名不能凭 `get/list` 前缀获得只读权限；读取级别来自显式 MCP 提示或管理员配置。配置的 MCP 服务和本地插件仍属于可信代码。

审批绑定 task、run、call 和当次参数；授权过程中参数发生变化会拒绝执行。审批取消或超时后不能再次确认。Web 的审批请求、决定、关闭记录保存在任务事件中。重启不恢复旧审批。原有 auto/ask/deny 设置保留，auto 是显式允许工具执行的模式。

主 Agent 与子 Agent 共享写入锁和工具并发上限。子 Agent 初始化后再次收紧工具集合，不能重新加入被父级/配置排除的记忆工具。每个模型返回中的工具按序处理，优先保证写入顺序。

同步工具通过 cloudpickle 传递到独立 Python 子进程，超时/取消会终止其 POSIX 进程组并等待回收。工具必须通过返回值、文件或数据库传递结果；修改宿主 Python 全局变量不再有效。需要宿主对象状态的插件应实现可取消的 async 工具。云端/MCP 操作已经提交的副作用无法撤回，取消记录明确标注结果可能未知。

本地文件编辑和 Office 导出先写临时文件再替换，避免终止工具时截断已有目标文件。被强制杀死的进程可能留下点号开头的临时文件。Shell 进程组回收不是恶意代码沙箱：主动 daemonize 的代码及远程执行不能获得相同保证。工作目录约束也不是系统权限隔离。

## 部署与回退

端口仍为 8781/8782/8783/8784；namespace、Service、PVC 均保留。

本地改动未推送 GitHub 时使用：

```bash
./deploy/local.sh lane-1 --working-tree
./deploy/local.sh all --working-tree
```

`--working-tree` 明确把当前本地代码部署到选择的泳道，镜像用源码内容摘要命名。默认 remote 模式仍部署远程分支；合并这些改动前不要用 remote 模式覆盖新运行时，否则旧程序只读取旧 JSON。

回退不能仅切换旧镜像，否则看不到切换后的新数据。先停止服务、备份完整 PVC，再用新版本执行导出（输出必须是新目录）：

```bash
python -m mini_agent.storage_export --sessions /data/sessions --memory /data/memory --output /data/rollback-export
```

导出目录中的 sessions、memory 可提供给旧程序；新增终态映射为 error，原始状态和记录另外保存在 runtime-sessions.json。当前配置若使用自定义路径，按实际路径传参。原 PVC 和新数据库始终保留，不覆盖它们进行回退。

## 验证范围

测试覆盖原有功能及事务导入、损坏数据拒绝、重复请求、同会话并发、过期快照、排队取消、模型取消、审批取消、子进程树回收、断线订阅、重启恢复、子 Agent 权限收紧。真实模型输出质量、预算硬限制、完整上下文重构和多租户鉴权不在这批改动中。
