# mini_agent 五工具开发泳道

2026-12-05：五条开发分支 + merge + main，共七条常驻 Git 分支。merge 不部署；六个应用环境共用 mini-agent namespace，各自独立 Deployment、Service、PVC。

```mermaid
flowchart TB
  subgraph GIT[Git 分支与集成]
    CD[codex] --> MG[merge]
    AG[antigravity] --> MG
    HM[hermes] --> MG
    DH[deepseekharness] --> MG
    CU[cursor] --> MG
    MG --> MAIN[main]
  end
  subgraph APP["Kubernetes namespace: mini-agent"]
    D1["codex · 8781"] --- V1["PVC data-lane-1 · 保留"]
    D2["antigravity · 8782"] --- V2["PVC data-lane-2 · 保留"]
    D3["hermes · 8783"] --- V3["PVC data-lane-3 · 保留"]
    D4["deepseekharness · 8785"] --- V4["PVC data-deepseekharness"]
    D5["cursor · 8786"] --- V5["PVC data-cursor"]
    D6["main · 8784"] --- V6["PVC data-main · 保留"]
    D1 & D2 & D3 & D4 & D5 & D6 --> SM[sandbox-manager]
    SM --> JS[just-bash 仿真 Shell]
    SM --> CP["检查点 PVC · 10 GiB"]
  end
  CD -. 手动部署 .-> D1
  AG -. 手动部署 .-> D2
  HM -. 手动部署 .-> D3
  DH -. 手动部署 .-> D4
  CU -. 手动部署 .-> D5
  MAIN -. 手动部署 .-> D6
  subgraph SB["namespace: mini-agent-sandbox · 禁止网络"]
    W["2 个空闲预热 Pod"]
    R["最多 2 个会话占用 Pod"]
  end
  SM --> W
  SM --> R
  D6 --> MODEL[Magpie 网关 / Luna]
  D6 --> MCP[远程 MCP]
  PT["Portainer · 9443"] -. 管理 .-> APP
  PT -. 管理 .-> SB
```

| Git / Deployment / Service | 本机端口 | NodePort | PVC |
|---|---:|---:|---|
| codex | 8781 | 30081 | data-lane-1 |
| antigravity | 8782 | 30082 | data-lane-2 |
| hermes | 8783 | 30083 | data-lane-3 |
| main | 8784 | 30084 | data-main |
| deepseekharness | 8785 | 30085 | data-deepseekharness |
| cursor | 8786 | 30086 | data-cursor |

既有 Kind 的 8785/8786 使用本机 LaunchAgent → kubectl port-forward → Service。kind.yaml 的新增映射只用于未来新集群，不重建当前集群。所有入口只在本机监听。

每个应用有独立会话、配置、仓库和执行身份；图中的模型/MCP 连线以 main 示意，各环境按自身配置连接。迁移保留旧环境配置；新环境默认 Mock，可单独配置模型。共享沙箱池总上限四个 Pod，满额排队；合并代码不会合并数据库。名称代表开发工具的工作分支，不会自动安装或启动对应工具。

日常流程：开发工具使用对应 Git 分支与入口 → 提交 → 合并 merge → 验证 → 合并 main → 部署 main。推荐不同工具各用独立 git worktree，避免同一工作目录同时切换分支；此次不自动创建五个工作副本。
