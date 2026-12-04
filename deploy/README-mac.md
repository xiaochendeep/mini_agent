# Mac 本地 Kubernetes 泳道

使用独立的 Colima profile `mini-agent`（4 CPU / 8 GiB 内存 / 50 GiB 虚拟磁盘）承载 Kind 集群 `mini-agent`。
Docker context 为 `colima-mini-agent`，Kubernetes context 为 `kind-mini-agent`。

| Git 远程分支 / Deployment / Service | Namespace | 本机入口 |
| --- | --- | --- |
| lane-1 | mini-agent | http://127.0.0.1:8781 |
| lane-2 | mini-agent | http://127.0.0.1:8782 |
| lane-3 | mini-agent | http://127.0.0.1:8783 |
| main | mini-agent | http://127.0.0.1:8784 |

四个分支共用 `mini-agent` Namespace，Deployment 与 Service 分别命名为 `lane-1`、`lane-2`、`lane-3`、`main`。Service 通过 `app=mini-agent` 和 `lane=<分支>` 精确选择 Pod。

每个环境使用独立 PVC（`data-lane-1`、`data-lane-2`、`data-lane-3`、`data-main`）；容器工作目录为 `/data`，配置、会话、记忆、仓库和导出文件留在各自的卷中。
已关闭 Kubernetes 服务环境变量注入，避免 `mini-agent` Service 自动生成的 `MINI_AGENT_PORT=tcp://...` 覆盖应用端口。
这是同一个本地集群中的开发环境隔离，并非独立物理集群或不可信代码沙箱；本机 main 环境也不等同于公网生产服务。
入口只映射到本机回环地址。

## 安装与部署

```bash
brew install git colima docker docker-buildx kubectl kind
mkdir -p ~/.docker/cli-plugins
# 仅当该路径不存在或是已失效的旧 Docker Desktop 链接时执行
ln -sfn /opt/homebrew/opt/docker-buildx/bin/docker-buildx ~/.docker/cli-plugins/docker-buildx
cd '/Users/administrator/Documents/AI 2/mini_agent'
./deploy/local.sh all
```

脚本读取最新 `origin/<分支>`，按完整 Git commit SHA 构建镜像并载入 Kind，不会合并分支。
部署使用本地 `deploy/app.yaml`，因此无需先把本次 Mac 部署脚本合并进业务分支。

单独更新一个泳道：

```bash
./deploy/local.sh lane-1
```

本地尚未推送的会话/执行基础改造，使用当前工作区代码部署：

```bash
./deploy/local.sh lane-1 --working-tree
./deploy/local.sh all --working-tree
```

当前工作区模式把同一份本地代码部署到所选泳道，使用内容摘要镜像标签，并保留各自数据和端口。基础改造合并到远程分支前，不要用默认远程模式覆盖新实例。SQLite 迁移、任务 API、同步工具新契约和无数据丢失回退步骤见 [foundation-runtime.md](../docs/foundation-runtime.md)。

在 GitHub 将需要的改动合并到 main 之后：

```bash
./deploy/local.sh main
```

这是手动触发更新，目前没有安装 GitHub runner 或定时拉取服务。
默认支持 Demo Mock 模式。真实模型通过各入口中的设置分别配置；不要把 API Key 提交到 Git。

验收命令（需要 Node.js；会依次短暂重启四个应用，并创建、清理测试记录）：

```bash
node deploy/verify.mjs
```

覆盖网页、插件 API、跨泳道会话/记忆隔离，以及应用重启后的会话/记忆持久化。

## 日常操作

```bash
# 查看状态与部署版本
kubectl --context kind-mini-agent get pods,pvc,svc -A
kubectl --context kind-mini-agent -n mini-agent get deployment main -o yaml
# 查看 main 日志
kubectl --context kind-mini-agent -n mini-agent logs deployment/main --tail=100
# 停止以释放资源（保留磁盘和数据）
colima --profile mini-agent stop
# 再启动（保留现有部署，不更新代码）
colima --profile mini-agent start
```

不要通过删除 Kind 集群或 Colima 虚拟机来停止服务：删除可能丢失各泳道的本地数据。
Mac 关机或休眠时服务不可用；未设置登录自动启动。

2026-12-05 已从四个 Namespace 迁移为一个 Namespace，复用原 PV，迁移前数据有独立备份。四个原 PV 的回收策略保留为 Retain：删除 PVC 不会自动删除卷数据。
