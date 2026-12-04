# 会话与执行基础改造验收

日期：2026-12-05（Asia/Shanghai）。基于 main `a01f62f03594eb10b199f15a233813ec1961f31c` 的本地工作区改动，本文件记录推送与合并之前的本地验收快照。

## 合并前的部署快照

- Namespace：`mini-agent`。
- `lane-1`、`lane-2`、`lane-3`、`main`：全部 1/1 Ready。
- 镜像：`mini-agent:local-4c94b5b6847fa096`，四个 Deployment 使用同一份本地基础改造。
- 本机访问端口：8781、8782、8783、8784，Service NodePort 仍为 30081—30084。
- 四个 PVC 的 UID、绑定 PV 和 Service 端口均与备份前一致。
- main 容器安装的 51 个运行时源文件，与本地源文件逐个 SHA-256 比较一致。
- 最终镜像复用已验证应用镜像中的依赖层，通过 Dockerfile BASE_IMAGE 参数重新安装当前源代码；默认干净构建仍使用 python:3.13-slim。

## 数据保护

完整备份：`/Users/administrator/Documents/AI 2/mini-agent-foundation-backup-1796402842566`。

目录权限 0700；包含每条泳道的 `/data` tar、文件校验清单和部署/Service/PVC 资源记录。备份前后清单一致。

备份时，每个旧卷仅有 `memory/default.json` 一个普通文件，没有历史会话 JSON。升级后四份旧文件 SHA-256 均保持不变；四条泳道的会话与记忆数据库 `PRAGMA integrity_check` 都返回 ok。含真实会话字段、ID、历史记录的 JSON 迁移路径通过独立临时目录测试验证。

## 自动测试

- 完整测试套件：52 passed。
- 补充原文件取消保护、回退导出验证后，基础测试子集：14 passed；合计覆盖 54 个不同用例。
- JS 与 shell 语法检查、git diff --check 通过。
- 测试均使用隔离容器/临时目录；未调用付费模型。

## 实际部署验收

`node deploy/verify-foundations.mjs` 四条泳道全部通过：

1. 同 request_id 重复提交只创建一项任务。
2. 连续提交保留两轮历史。
3. 持久事件可以回放。
4. 写工具进入审批；取消后进入 cancelled，审批失效。
5. 会话不跨泳道泄露。
6. 重启 Deployment 后，会话与新增记忆仍在。

最终界面修正后，再次检查所有旧文件、数据库完整性、端口和 PVC 均通过。main 网页实测：提交 Word 测试任务、看到写入审批、刷新页面恢复任务、点击顶部“停止任务”、显示“已停止 / 任务已停止。”且审批卡片消失。修复了窄窗口下面板遮挡停止按钮，以及轮询反复重建按钮节点的问题。

所有 API 和网页验收创建的测试会话、测试记忆均已清理。原有文件未删除。

使用契约与无数据丢失回退方式见 [foundation-runtime.md](../docs/foundation-runtime.md)。下一次部署本地改动使用 `./deploy/local.sh all --working-tree`；默认远程模式要等远程分支已包含这些改动再使用。
