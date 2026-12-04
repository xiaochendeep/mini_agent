# mini_agent 当前架构

核对日期：2026-12-05。代码基线：main `a01f62f`，叠加会话存储、任务生命周期、权限与取消改造。详细契约见 [foundation-runtime.md](foundation-runtime.md)。

## 1. 代码模块架构

当前是自研 Python Agent SDK + FastAPI Web UI 的模块化单体。每条泳道运行完整应用。

```mermaid
flowchart TB
    UI["浏览器界面<br/>HTML / CSS / 原生 JavaScript"]
    API["FastAPI + Uvicorn<br/>REST API / SSE 事件"]
    R["RunManager<br/>持久任务接收 / 去重 / 排队 / 取消"]
    DB[("SQLite<br/>会话 / 任务 / 事件 / 长期记忆")]
    SDK["Python SDK / 示例脚本"]
    PM["PluginManager<br/>装配工具、Hook、提示词、Agent Profile"]
    A["Agent 执行内核<br/>构造上下文 → 调模型 → 执行工具 → 循环"]
    LLM["LLMProvider<br/>Demo / Mock 或 OpenAI-Compatible"]
    EXT["外部模型 API"]
    T["ToolRegistry + Tool<br/>Schema / 参数校验 / 工具执行"]
    H["Hooks<br/>审批、事件、运行观测"]
    SUB["子 Agent<br/>同一个 Agent 类，独立上下文"]
    M["MemoryManager<br/>工作记忆 / 短期历史 / 长期记忆"]
    FILE["本地持久化文件 /data<br/>会话轨迹、配置、长期记忆、仓库、导出"]
    PL["内置插件<br/>GitHub、工作区、数据分析、Office"]
    MCP["MCP 插件 / Grafana / 多云<br/>McpHub + 工具适配器"]
    REMOTE["MCP Server<br/>stdio / SSE / Streamable HTTP"]

    UI -->|请求| API
    API -->|SSE 事件| UI
    API --> PM
    API --> R
    R -->|每个任务创建| A
    R <--> DB
    SDK --> A
    PM -->|工具 / Hook / 提示词 / Profile| A
    PM --> PL
    PM --> MCP
    A <--> LLM
    LLM --> EXT
    A <--> M
    A --> H
    H -->|持久事件| DB
    DB -->|回放与订阅| API
    A --> T
    T --> PL
    T --> MCP
    MCP <--> REMOTE
    A -->|run_subagent| SUB
    SUB -->|结果与嵌套轨迹| A
    A -->|SQLiteSessionStore| DB
    M -->|SQLiteLongTermMemory| DB
    PL --> FILE
    API -->|配置和文件管理| FILE
```

- Web 页面由 FastAPI 提供静态文件，无独立前端容器。
- RunManager 持有任务生命周期；浏览器断开只停止订阅。同一会话串行执行，Agent 在运行锁内重新加载最新历史。PluginManager 和审批 Broker 属于应用级对象。
- PluginManager 的输出不只有工具，还包括 Hook、提示词片段和子 Agent Profile；通过 Python entry points 支持外部插件。
- OpenAICompatibleProvider 使用 HTTPX 请求 /chat/completions。当前实现取得完整模型响应后发送 Hook 事件；Web SSE 是执行事件流，不能等同于模型 token 流式输出。
- 子 Agent 在同一 Python 进程中递归使用 Agent 类，不会创建 Kubernetes Pod。工作与短期上下文独立，工具可受限，长期记忆由 none / readonly / readwrite 配置控制。
- Web 会话、任务、事件与长期记忆使用 SQLite；长期记忆保留关键词检索，未使用向量数据库。旧 JSON 事务导入后保留。SDK 仍可显式选择旧 JsonFileSessionStore。
- 同步工具在可终止的独立进程组中运行；主子 Agent 共享写入锁和工具并发限制。同步工具不能依赖修改宿主进程内存。
- Grafana、多云和通用 MCP 是代码中的集成能力，实际调用需要对应配置、凭据及可用 MCP Server；架构图不代表这些外部服务都已部署。

## 2. 一次聊天的执行流程

```mermaid
sequenceDiagram
    participant U as 浏览器
    participant W as FastAPI
    participant R as RunManager
    participant P as PluginManager
    participant A as Agent
    participant M as MemoryManager
    participant L as LLMProvider
    participant T as 工具 / 子Agent
    participant D as SessionStore
    U->>W: POST /api/sessions/{id}/chat/stream
    W->>R: 持久接收任务 / request_id 去重
    R->>P: 轮到执行时按配置与权限装配插件
    P-->>R: tools / hooks / prompt / profiles
    R->>A: 创建 Agent，锁内恢复会话，run(message)
    A->>M: 工作记忆写入输入、召回长期记忆
    loop 最多 max_steps 次
        A->>M: 必要时压缩历史，构建上下文
        A->>L: generate(messages, tool schemas)
        L-->>A: 回复 / tool_calls / usage
        A-->>W: Hook 事件
        W-->>U: SSE 事件
        alt 有工具调用
            A->>A: Hook 权限检查与可选人工审批
            A->>D: 先记录模型输出和工具意图
            A->>T: 按序执行；同步工具进入子进程
            T-->>A: 工具结果 / 子Agent轨迹
            A->>M: 工具结果写入工作记忆
        else 无工具调用
            A->>A: 记录最终回复，结束循环
        end
        A->>D: 持久化步骤、用量与执行轨迹
    end
    A->>M: 本轮消息提交到短期历史
    A->>D: 保存最终会话
    W-->>U: session_updated
```

工具必须声明风险，通过 Hook 守卫后执行；拒绝、异常和取消都有结果记录。任务状态和事件持久化，重启将未完成任务标为 interrupted，不自动重放。上图展示正常主流程。历史压缩可按策略调用模型生成摘要。

## 3. 当前部署架构

```mermaid
flowchart TB
    B["本机浏览器"]
    S["deploy/local.sh<br/>远程分支 / 本地工作区 → 构建镜像 → kind load → apply"]
    subgraph MAC["Mac · Colima mini-agent · Kind 集群"]
        subgraph NS["Namespace: mini-agent"]
            S1["Service lane-1<br/>NodePort 30081"] --> D1["Deployment lane-1<br/>1 Pod：完整应用"] --> V1[("PVC data-lane-1")]
            S2["Service lane-2<br/>NodePort 30082"] --> D2["Deployment lane-2<br/>1 Pod：完整应用"] --> V2[("PVC data-lane-2")]
            S3["Service lane-3<br/>NodePort 30083"] --> D3["Deployment lane-3<br/>1 Pod：完整应用"] --> V3[("PVC data-lane-3")]
            S4["Service main<br/>NodePort 30084"] --> D4["Deployment main<br/>1 Pod：完整应用"] --> V4[("PVC data-main")]
        end
        P["Namespace: portainer<br/>Portainer + 独立 PVC"]
        K["Kubernetes API"]
        P -->|管理集群资源| K
        K -.-> NS
    end
    B -->|127.0.0.1:8781| S1
    B -->|127.0.0.1:8782| S2
    B -->|127.0.0.1:8783| S3
    B -->|127.0.0.1:8784| S4
    B -->|HTTPS 9443 / 本地端口转发| P
    S --> K
```

四个 Deployment 当前均为 1/1 Ready。每条泳道用独立 Service 的 app + lane selector 路由，并将自己的 PVC 挂载到 /data。Portainer 是集群管理面板，不参与聊天请求链路。分支更新由本机脚本手动触发，未配置自动 CI/CD 发布。

## 4. 代码导航

| 位置 | 职责 |
|---|---|
| src/mini_agent/web/static/app.js | UI 状态、REST 请求、SSE 解析、审批交互 |
| src/mini_agent/web/server.py | 应用启动、依赖装配、路由及插件注册 |
| src/mini_agent/web/server.py | 聊天与任务入口、创建 Agent、事件订阅 |
| src/mini_agent/agent.py | Agent 多步执行循环 |
| src/mini_agent/agent.py | 子 Agent 上下文、权限、模型与记忆配置 |
| src/mini_agent/tools/ | 工具抽象、注册表、参数校验、记忆与子 Agent 工具 |
| src/mini_agent/plugins/manager.py | 按请求装配启用插件 |
| src/mini_agent/plugins/ | GitHub、工作区、数据分析、Office、MCP、Grafana、多云、Agent Profile |
| src/mini_agent/mcp/ | MCP 生命周期、传输配置及工具适配 |
| src/mini_agent/memory/ | 三层记忆、历史裁剪与压缩 |
| src/mini_agent/llm/ | 模型接口、Mock 与 OpenAI-Compatible 实现 |
| src/mini_agent/hooks.py | 生命周期事件、审批 Broker 与 Hook |
| src/mini_agent/models_catalog.py | 模型上下文窗口和缓存策略 |
| src/mini_agent/personalization.py | 用户偏好和个性化提示词 |
| src/mini_agent/analytics.py | 从会话记录统计用量 |
| src/mini_agent/session/sqlite.py | 会话事务、revision 校验、运行锁、任务与事件存储 |
| src/mini_agent/runtime.py | 持久任务接收、排队、取消、恢复、SSE 回放 |
| src/mini_agent/tools/process.py | 同步工具子进程与进程组回收 |
| src/mini_agent/storage_export.py | 保留新数据的旧版格式导出 |
| deploy/local.sh / deploy/app.yaml | 分支镜像部署、Service 和 PVC |

架构依据为改造后的本地源码；真实模型与外部 MCP 服务仍需用户单独配置。
