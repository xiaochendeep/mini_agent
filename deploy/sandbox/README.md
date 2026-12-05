# Offline execution and session delivery

The control application keeps model credentials, MCP HTTP connections, SQLite sessions and approvals. It never executes user shell commands. Its authenticated execution client addresses one manager using a per-lane Secret. The manager is a single replica (Recreate + filesystem owner lock), and only its ServiceAccount can create/delete/exec Pods in `mini-agent-sandbox`.

```mermaid
flowchart LR
  UI[会话：输出内容 / 来源] --> App[主服务：模型、任务、审批]
  App --> Gateway[Magpie Responses · Luna]
  App --> MCP[远程 MCP]
  App --> Manager[执行管理器 · 会话版本 / 租约]
  Manager --> Virtual[just-bash 受限 worker]
  Manager --> Pool[Kubernetes 沙箱：2 空闲 + 最多 2 占用]
  Manager --> Checkpoint[独立 10 GiB 检查点 PVC]
  App --> Promotion[成功后审批 / 基线比较 / 日志回写]
```

`execute_command(command, cwd='.', backend='auto', purpose='general')` and the compatibility `run_shell` operate on a session copy. File tools share this copy. The worker preflights command ASTs and uses just-bash 3.6.2 with an in-memory filesystem, disabled network and no Python/JS or host mounts. Unsupported commands return to the manager before execution; exit 127 discards partial virtual changes and retries the original command once in the real sandbox. Explicit test/build tasks always use the real sandbox. No model fabricates command results.

The real image provides Bash, Python, Node/npm and pytest. Dependencies must already be in the image: package downloads, IP sockets and HTTP previews are intentionally unavailable. Sandboxes have 1 CPU / 1 GiB RAM / 1 GiB workspace limits, non-root UID, read-only root, no capabilities, credentials, service account token, shared PVC or host mount. The checked-in network-policy controller enforces deny-all ingress/egress; the offline seccomp profile additionally blocks IP sockets and io_uring. Cluster-wide controller installation requires cluster-admin only during deployment; the application does not receive that permission.

A successful command saves its snapshot with compare-and-swap versioning. Failure/timeout restores the prior input checkpoint. Cancellation deletes the assigned Pod (including detached descendants). Idle assigned Pods expire after 600 seconds; used Pods never return to the free pool. Pending and terminating Pods count toward the four-Pod quota. Manager restarts delete prior assigned Pods and never replay a command. Image changes replace old prewarmed Pods. Empty directories are checkpointed; symlinks, special files, `.git`, credential directories, `.env*`, virtual environments and dependency caches are excluded. The first version transports at most **64 MiB / 10,000 entries per session checkpoint**, even though the running workspace has a 1 GiB limit; large workspaces return an explicit quota error. POSIX ownership and executable-mode changes are not transported. Existing destination file modes are retained on promotion.

The checkpoint PVC has a 10 GiB request and the manager enforces a 10 GiB serialized snapshot quota, without deleting historical sessions. The local-path provisioner itself is not a filesystem quota; monitor physical disk space. I/O failure or a full disk fails the operation instead of silently discarding user data.

Only fully completed tasks trigger project promotion. Write/delete approvals apply separately to promotion, and all destination baselines are compared before changes. Conflicts leave the copy intact. A durable journal contains before/after bytes; interrupted writes roll back only files still matching our writes, preserving external changes. A committed journal repairs the baseline after a crash. No Git commit or push is performed by promotion.

The delivery ledger records actual tool evidence and generated files, with session/run ownership. Manual sources are labeled unverified; historical files are imported without inventing sources. Uploads have unique IDs and existing download endpoints remain available. Hiding a reference does not delete its file.

## Deploy the tested revision

From the repository root, after merging into `main`:

```sh
node deploy/sandbox/local.mjs "$(git rev-parse HEAD)"
```

This builds all three images, provisions identities without rotating existing tokens, installs the seccomp profile in the existing Kind node, and deploys the manager **disabled**. It waits for two ready warm Pods, independently verifies seccomp and NetworkPolicy (with a reachable target positive control), then runs pool/recovery tests. Any verification failure disables real execution. Finally it changes only the main Deployment image/environment and its model settings; the four application PVCs, Services, ports 8781–8784 and Portainer remain untouched. Lane branches retain their existing deployed revisions until separately released.

Main test profile: `http://host.lima.internal:3425/v1`, `codex/gpt-6-luna`, Responses streaming, low reasoning, output limit 2048, max 6 steps, subagents off. Mock and Chat Completions remain supported. There is no automatic model fallback. Reasoning continuation items are stored along with tool calls/results; cancelling a task cancels the streaming HTTP request.

## Validation and recovery

```sh
node --test execution-worker/worker.test.mjs
# Run pytest in the project's Python test environment.
pytest -q
node deploy/sandbox/verify-isolation.mjs
kubectl --context kind-mini-agent -n mini-agent exec -i deployment/sandbox-manager -- python - < deploy/sandbox/verify-pool.py
```

`verify-isolation` uses a short-lived trusted probe without offline seccomp to test NetworkPolicy independently. Allow 3 seconds for network rules to converge. It deletes only its own probe. `verify-pool` creates unique test sessions, exercises fallback once, Python/Node, tests/builds, read-only enforcement, timeout, queueing, cancellation, recovery and cross-lane isolation, then removes only its own checkpoints.

To disable real execution without stopping chat/virtual operations:

```sh
kubectl --context kind-mini-agent -n mini-agent set env deployment/sandbox-manager SANDBOX_VERIFIED=false
```

For rollback, restore the prior application image/environment (without deleting PVCs). Keep the checkpoint PVC and application `workspaces`, `artifacts`, `attachments` and `delivery.sqlite3` for recovery. Do not rerun interrupted commands automatically. Back up application volumes before release; an old application can continue reading the original session SQLite data.
