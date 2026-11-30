# mini_agent

轻量级、可扩展的 Python Agent SDK，内置 **三层记忆体系**、**同构通用型子 Agent**、**细粒度 JSON 轨迹记录** 与 **Google Gemini 风格 Web UI**。

## 核心特性

- **极简执行闭环**：`@tool` 装饰器自动生成 JSON Schema 与 Pydantic 参数校验；异步内核支持单轮并发调用多个工具，同时提供 `run_sync()` 同步入口。
- **细粒度 JSON 轨迹落盘**：每一步自动原子写入 `./sessions/<session_id>.json`，详细记录：
  - `Usage` 归一化：`input_tokens`、`cache_read_tokens`、`cache_write_tokens`、`uncached_input_tokens`、`output_tokens`、`reasoning_tokens`、`output_text_tokens` 及 `raw_usage`。
  - 严格区分 `self_usage / self_steps` 与 `total_usage / total_steps`（含子 Agent）。
  - 工具参数（`raw_arguments` / `parsed_arguments`）、耗时、`output_chars`、错误信息与 `memory_trace`。
- **三层记忆体系 (`MemoryManager`)**：
  - `WorkingMemory`（临时记忆）：单次 `run` 内的中间步骤、`scratchpad` 与本次召回缓存。
  - `ShortTermMemory`（短期记忆）：单 `session` 历史，按 `[assistant(tool_calls) + tool]` 原子块分组，采用**高低水位（High/Low Watermark）批量裁剪**保护 Prompt Cache 命中率。
  - `JsonLongTermMemory`（长期记忆）：跨会话 JSON 持久化，支持中文/英文关键词与标签检索，并提供 `search_memory` / `save_memory` 工具。
- **同构通用型子 Agent**：子 Agent 与主 Agent 共用同一 `Agent` 类，具备独立上下文隔离、并发执行、`max_depth` 防套娃保护，以及可内嵌于 `ToolExecutionRecord.subagent_trace` 的树形 JSON 轨迹。
- **Gemini 风格 Web UI**：Material Design 3 质感界面，内置 **Demo Mock 模式**（免 API Key 开箱体验）与 **OpenAI-Compatible 实时模型配置**、可折叠思考/工具/子 Agent 卡片、三层记忆面板与 Raw JSON 检查器。

## 快速开始

```bash
cd mini_agent
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev,ui]"
```

### 运行 Gemini 风格 Web UI

```bash
mini-agent-ui
# 或 python -m mini_agent.web.server
```

打开浏览器访问 `http://127.0.0.1:8765`。

### 运行示例脚本与单元测试

```bash
python examples/quickstart.py
python examples/subagent_demo.py
pytest -v
```
