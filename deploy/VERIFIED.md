# 当前结构：2026-12-05 单 Namespace

四条泳道已迁入 `mini-agent` Namespace：Deployment/Service 为 `lane-1`、`lane-2`、`lane-3`、`main`；PVC 为对应的 `data-<分支>`。复用原来的四个 PV，原有文件 SHA-256 全部一致，镜像版本和 8781–8784 端口保持不变。

迁移备份：`/Users/administrator/Documents/AI 2/mini-agent-migration-backup-1796400695647`。原 PV 回收策略保持 Retain。

迁移后 `node deploy/verify.mjs` 四个环境全部通过：网页、插件 API、跨泳道数据隔离、重启后会话与记忆持久化。新的部署模板已通过服务端 dry-run 并实际应用。

以下为首次安装的历史记录，Namespace 布局已由上述迁移取代。

# 本地验收记录

2026-12-04，已在本机 Apple Silicon Mac 上实际完成部署。

- Colima profile: `mini-agent`，4 CPU / 8 GiB RAM / 50 GiB 数据磁盘（另有 20 GiB 系统磁盘）。
- Docker context: `colima-mini-agent`。
- Kind cluster / kubectl context: `mini-agent` / `kind-mini-agent`。
- Kubernetes: `v1.37.0`，节点 Ready，系统 Pod 均 Running。
- `lane-1`: `9ce2ce6a433d665c480620a106b2501ceb4575bc`。
- `lane-2` / `lane-3` / `main`: `a01f62f03594eb10b199f15a233813ec1961f31c`。
- 四个应用均 1/1 Running，四个独立 PVC 均 Bound。
- `127.0.0.1:8781` 至 `127.0.0.1:8784`：网页和插件 API 均通过。
- `node deploy/verify.mjs`：四个环境均通过会话/记忆隔离及重启持久化验证，测试记录已清理。
- 当前为 Demo Mock 模式；未做真实模型 API 调用验收。

部署文件保存在本地分支 `codex/local-k8s-lanes` 的工作区，未向 GitHub 推送或合并。
未配置自动拉取、GitHub Actions runner、登录自动启动或公网暴露。

安装时发现旧 Docker Desktop 已不存在：备份了 `~/.docker/config.json` 后移除了不可用的 `desktop` 凭据助手配置，并将失效的 buildx 软链接改为 Homebrew buildx。
