# Portainer 本地面板

- 入口：https://127.0.0.1:9443
- 用户名：`admin`
- 密码文件：`/Users/administrator/.config/mini-agent/portainer/admin-password`（权限 600，目录 700）
- 环境：`mini-agent-k8s`，连接当前 Kind 集群，可管理三个 lane 与 main。
- Portainer CE 2.45.4，镜像固定为本次验证的 digest。
- 命名空间：`portainer`；独立 2 GiB PVC；官方要求的 cluster-admin ServiceAccount。
- 使用自签名 HTTPS 证书，浏览器首次访问会提示证书不受信任。

本地端口由 LaunchAgent `local.mini-agent.portainer-forward` 维护，仅监听 127.0.0.1；Pod 重启后自动重新连接。
此转发服务随用户登录运行，Colima 仍需运行；没有改动原有 Kind 节点端口映射。

```bash
# 查看状态
kubectl --context kind-mini-agent -n portainer get pods,pvc,svc
# 恢复集群运行
colima --profile mini-agent start
# 重启本地转发
launchctl kickstart -k gui/$(id -u)/local.mini-agent.portainer-forward
# 停止转发
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/local.mini-agent.portainer-forward.plist
```

`upstream.yaml` 是安装时从官方 https://downloads.portainer.io/ce-lts/portainer.yaml 获取的参考文件。
实际配置在 `portainer.yaml`：使用本地 standard 存储、ClusterIP、本地转发、资源限制及密码 Secret。
重新应用前须保留 Secret `portainer-admin-password` 与 PVC。密码 Secret 未写入仓库；账号创建后更改登录密码应通过 Portainer 用户设置完成，修改启动密码文件不会重置已有账号。

本次安装未增加 metrics-server，因此 CPU/内存实时指标依赖以后配置该组件。
