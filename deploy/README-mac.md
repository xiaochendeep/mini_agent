# Mac 本地 Kubernetes 泳道

使用独立的 Colima profile `mini-agent`（4 CPU / 8 GiB 内存 / 50 GiB 虚拟磁盘）承载 Kind 集群 `mini-agent`。
Docker context 为 `colima-mini-agent`，Kubernetes context 为 `kind-mini-agent`。

| Git 远程分支 / Deployment / Service | Namespace | 本机入口 |
| --- | --- | --- |
| codex | mini-agent | http://127.0.0.1:8781 |
| antigravity | mini-agent | http://127.0.0.1:8782 |
| hermes | mini-agent | http://127.0.0.1:8783 |
| main | mini-agent | http://127.0.0.1:8784 |
| deepseekharness | mini-agent | http://127.0.0.1:8785 |
| cursor | mini-agent | http://127.0.0.1:8786 |

六个应用分支共用 `mini-agent` Namespace，Deployment 与 Service 使用同名。另保留 `merge` 作为集成分支，不部署应用，总共七个常驻 Git 分支。Service 通过 `app=mini-agent` 和 `lane=<分支>` 精确选择 Pod。

每个环境使用独立 PVC（前三条为保留原数据而复用 `data-lane-1`、`data-lane-2`、`data-lane-3`；其余为 `data-main`、`data-deepseekharness`、`data-cursor`）；容器工作目录为 `/data`，配置、会话、记忆、仓库和导出文件留在各自的卷中。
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
./deploy/local.sh codex
```

本地尚未推送的会话/执行基础改造，使用当前工作区代码部署：

```bash
./deploy/local.sh codex --working-tree
./deploy/local.sh all --working-tree
```

当前工作区模式把同一份本地代码部署到所选泳道，使用内容摘要镜像标签，并保留各自数据和端口。基础改造合并到远程分支前，不要用默认远程模式覆盖新实例。SQLite 迁移、任务 API、同步工具新契约和无数据丢失回退步骤见 [foundation-runtime.md](../docs/foundation-runtime.md)。

在 GitHub 将需要的改动合并到 main 之后：

```bash
./deploy/local.sh main
```

这是手动触发更新，目前没有安装 GitHub runner 或定时拉取服务。
默认支持 Demo Mock 模式。真实模型通过各入口中的设置分别配置；不要把 API Key 提交到 Git。

验收命令（需要 Node.js；会依次短暂重启六个应用，并创建、清理测试记录）：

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

## 五工具泳道拓扑

详见 [TOPOLOGY.md](TOPOLOGY.md)。五个开发分支通过 merge 集成后进入 main；各应用独立数据卷，共享一个执行 manager 和总计 2 空闲 + 最多 2 占用的沙箱池（不是每条泳道各四个）。

现有 Kind 节点保持不变：8781–8784 使用原 NodePort 映射；8785/8786 由 macOS LaunchAgent 管理 kubectl port-forward，仅绑定 127.0.0.1，断开后自动重试。安装命令 `node deploy/extra-forwards.mjs`。它们随用户登录启动，服务需 Colima/Kind 已运行；新建集群的 kind.yaml 已包含六个映射，无需安装这两个转发。不可为了增加端口删除现有集群。

一次性迁移脚本 `node deploy/five-lanes.mjs` 须在完成数据备份后使用：复用旧卷、重命名 Deployment/Service、新增两卷、补齐执行身份、保留 main。旧 Git 分支头通过 archive 标签保留，codex/... 本地功能分支移至 archive/codex-* 以解除 Git 引用前缀冲突。不要用该迁移脚本作为日常部署命令；日常用 local.sh。
