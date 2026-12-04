from __future__ import annotations

import ast
import asyncio
import json
import operator
from datetime import datetime
from typing import Any

from ..llm.base import LLMParams, LLMProvider
from ..tools.base import Tool, tool
from ..types import LLMResponseRecord, Message, ToolCall, Usage, new_id

_ALLOWED_OPS: dict[type[ast.AST], Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
    ast.Mod: operator.mod,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def _safe_eval(node: ast.AST) -> float:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _ALLOWED_OPS:
        return _ALLOWED_OPS[type(node.op)](_safe_eval(node.left), _safe_eval(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _ALLOWED_OPS:
        return _ALLOWED_OPS[type(node.op)](_safe_eval(node.operand))
    raise ValueError("Unsupported arithmetic expression")


def build_demo_tools() -> list[Tool]:
    """Built-in safe local tools for the Web UI and demos."""

    @tool(
        name="calculate",
        description="Safely evaluate a basic arithmetic expression (e.g. '(123 + 456) * 2').", risk="read")
    def calculate(expression: str) -> dict[str, object]:
        tree = ast.parse(expression, mode="eval")
        value = _safe_eval(tree.body)
        return {"expression": expression, "result": int(value) if value.is_integer() else round(value, 6)}

    @tool(
        name="get_current_time",
        description="Return the current local date and time.", risk="read")
    def get_current_time() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    @tool(
        name="search_local_notes",
        description="Search built-in architecture notes on mini_agent, memory tiers, and sub-agents.", risk="read")
    def search_local_notes(topic: str) -> dict[str, object]:
        notes = {
            "memory": "mini_agent uses WorkingMemory (per-run), ShortTermMemory (80% auto-compaction + atomic blocks + high/low watermark), and JsonLongTermMemory (cross-session).",
            "subagent": "Sub-agents are instances of the exact same Agent class with AgentContext(role='subagent', depth>=1), isolated working/short-term memory, and nested subagent_trace JSON.",
            "usage": "Every step normalizes input_tokens, cache_read_tokens, cache_write_tokens, uncached_input_tokens, output_tokens, reasoning_tokens, and output_text_tokens.",
        }
        t_low = topic.lower()
        matched = {k: v for k, v in notes.items() if k in t_low or t_low in v.lower()}
        if not matched:
            matched = notes
        return {"topic": topic, "notes": matched}

    return [calculate, get_current_time, search_local_notes]


class SmartDemoLLMProvider(LLMProvider):
    """Offline interactive demo provider showcasing tools, 3-tier memory, multi-repo code, office exports, and parallel sub-agents."""

    def __init__(self, model: str = "gemini-demo-mock", step_delay: float = 0.2) -> None:
        self.model = model
        self.step_delay = step_delay

    async def generate(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
        params: LLMParams | None = None,
    ) -> LLMResponseRecord:
        if self.step_delay > 0:
            await asyncio.sleep(self.step_delay)

        # Handle automatic context compaction summarization requests cleanly
        if messages and messages[0].role == "system" and "<context_summary>" in messages[0].content:
            return LLMResponseRecord(
                response_id=new_id("resp"),
                model=self.model,
                content="已压缩早先对话：保留了用户核心目标、已挂载的代码仓库结论与待续步骤。",
                finish_reason="stop",
                latency_ms=120.0,
                usage=Usage(input_tokens=160, output_tokens=32, total_tokens=192),
            )

        tool_names = {(t.get("function") or {}).get("name", "") for t in (tools or [])}
        is_subagent = any("delegated subtask" in m.content for m in messages if m.role == "system")

        last_user_idx = -1
        for i, m in enumerate(messages):
            if m.role == "user":
                last_user_idx = i
        user_msg = messages[last_user_idx].content if last_user_idx >= 0 else ""
        tail_messages = messages[last_user_idx + 1 :] if last_user_idx >= 0 else []
        tool_results = [m for m in tail_messages if m.role == "tool"]

        approx_prompt = sum(max(12, len(m.content) // 2) for m in messages) + 180
        has_history = last_user_idx > 1 or len(tail_messages) > 0
        cache_read = int(approx_prompt * (0.72 if has_history else 0.0))
        cache_write = int(approx_prompt * 0.45) if not has_history else 0
        uncached = max(0, approx_prompt - cache_read - cache_write)

        def _usage(out_tokens: int, reasoning_tokens: int = 0) -> Usage:
            return Usage(
                input_tokens=approx_prompt,
                cache_read_tokens=cache_read,
                cache_write_tokens=cache_write,
                uncached_input_tokens=uncached,
                output_tokens=out_tokens,
                reasoning_tokens=reasoning_tokens,
                output_text_tokens=max(0, out_tokens - reasoning_tokens),
                total_tokens=approx_prompt + out_tokens,
                raw_usage={
                    "prompt_tokens": approx_prompt,
                    "completion_tokens": out_tokens,
                    "total_tokens": approx_prompt + out_tokens,
                    "prompt_tokens_details": {"cached_tokens": cache_read, "cache_write_tokens": cache_write},
                    "completion_tokens_details": {"reasoning_tokens": reasoning_tokens},
                },
            )

        if is_subagent:
            if not tool_results:
                if "算" in user_msg or "calc" in user_msg.lower() or "25" in user_msg:
                    args = {"expression": "(128 * 25) + 640"}
                    return LLMResponseRecord(
                        response_id=new_id("resp"),
                        model=self.model,
                        reasoning_content="子 Agent 正在执行数值计算子任务，准备调用 calculate 工具。",
                        finish_reason="tool_calls",
                        latency_ms=190.0,
                        usage=_usage(58, reasoning_tokens=22),
                        tool_calls=[
                            ToolCall(
                                id=new_id("call"),
                                name="calculate",
                                raw_arguments=json.dumps(args, ensure_ascii=False),
                                parsed_arguments=args,
                            )
                        ],
                    )
                topic = "memory" if ("记忆" in user_msg or "memory" in user_msg.lower()) else "subagent"
                args = {"topic": topic}
                return LLMResponseRecord(
                    response_id=new_id("resp"),
                    model=self.model,
                    reasoning_content=f"子 Agent 正在检索与 '{topic}' 相关的架构笔记。",
                    finish_reason="tool_calls",
                    latency_ms=185.0,
                    usage=_usage(54, reasoning_tokens=20),
                    tool_calls=[
                        ToolCall(
                            id=new_id("call"),
                            name="search_local_notes",
                            raw_arguments=json.dumps(args, ensure_ascii=False),
                            parsed_arguments=args,
                        )
                    ],
                )
            summary = f"子 Agent 调研完成：\n{tool_results[-1].content}"
            return LLMResponseRecord(
                response_id=new_id("resp"),
                model=self.model,
                content=summary,
                reasoning_content="已获取工具返回结果，整理成精简摘要回传给主 Agent。",
                finish_reason="stop",
                latency_ms=210.0,
                usage=_usage(96, reasoning_tokens=28),
            )

        u_lower = user_msg.lower()
        wants_word = "create_word" in tool_names and ("word" in u_lower or "docx" in u_lower)
        wants_excel = "write_excel" in tool_names and ("excel" in u_lower or "xlsx" in u_lower)
        wants_ppt = "create_ppt" in tool_names and ("ppt" in u_lower or "pptx" in u_lower or "幻灯片" in u_lower)
        wants_pdf = "create_pdf" in tool_names and ("pdf" in u_lower)
        wants_chart = "generate_chart_svg" in tool_names and ("图表" in u_lower or "chart" in u_lower or "svg" in u_lower)
        wants_repo = "search_code" in tool_names and any(
            k in u_lower for k in ("仓库", "代码", "repo", "github", "search_code", "联合看")
        )
        wants_subagent = (
            "run_subagent" in tool_names
            and any(k in u_lower for k in ("subagent", "子agent", "对比", "调研", "并行", "research", "compare"))
        )
        wants_save_mem = "save_memory" in tool_names and any(k in u_lower for k in ("记住", "偏好", "remember", "save"))
        wants_search_mem = "search_memory" in tool_names and any(k in u_lower for k in ("记得", "回忆", "查记忆", "recall", "memory"))
        wants_calc = "calculate" in tool_names and any(k in u_lower for k in ("算", "计算", "calculate", "+", "*"))

        if not tool_results:
            if wants_word:
                args = {
                    "filename": "mini_agent_report.docx",
                    "title": "Mini Agent 项目汇总报告",
                    "sections": [
                        {"heading": "核心能力", "body": "支持三层记忆、80% 自动上下文压缩与同构通用子 Agent。", "bullets": ["Working / Short-Term / Long-Term", "多仓库联合无隔离看代码"]},
                        {"heading": "下一步建议", "body": "可连接 OpenAI-Compatible 模型与 GitHub OAuth 开展真实项目研发。"},
                    ],
                }
                return self._tool_resp("create_word", args, "调用 Word 插件生成 .docx 报告。", _usage(92, 24))

            if wants_excel:
                args = {
                    "filename": "mini_agent_metrics.xlsx",
                    "sheets": {
                        "UsageSummary": [
                            ["模块", "输入Tokens", "缓存命中", "输出Tokens"],
                            ["Main Agent", 1200, 860, 280],
                            ["Sub-Agent", 640, 320, 190],
                        ]
                    },
                }
                return self._tool_resp("write_excel", args, "调用 Excel 插件生成统计表格。", _usage(88, 22))

            if wants_ppt:
                args = {
                    "filename": "mini_agent_overview.pptx",
                    "title": "Mini Agent 架构概览",
                    "slides": [
                        {"title": "核心设计理念", "bullets": ["轻量 Python SDK + 细粒度 JSON Trace", "同构通用子 Agent 并发协作"]},
                        {"title": "记忆与多仓库插件", "bullets": ["80% 上下文自动摘要压缩", "GitHub Device Flow + 多仓联合检索"]},
                    ],
                }
                return self._tool_resp("create_ppt", args, "调用 PPT 插件生成演示文稿。", _usage(94, 24))

            if wants_pdf:
                args = {
                    "filename": "mini_agent_brief.pdf",
                    "title": "Mini Agent Summary",
                    "paragraphs": [
                        "Mini Agent integrates 3-tier memory, 80% automatic context compaction, and isomorphic sub-agents.",
                        "All steps, cache read/write tokens, and tool timings are saved atomically to JSON.",
                    ],
                }
                return self._tool_resp("create_pdf", args, "调用 PDF 插件生成报告。", _usage(84, 20))

            if wants_chart:
                args = {
                    "filename": "token_chart.svg",
                    "title": "Token Breakdown",
                    "labels": ["Input", "CacheRead", "Output", "Reasoning"],
                    "values": [1392, 535, 611, 163],
                }
                return self._tool_resp("generate_chart_svg", args, "调用数据分析插件生成 SVG 图表。", _usage(82, 20))

            if wants_repo:
                args = {"query": "class Agent"}
                return self._tool_resp("search_code", args, "正在跨所有已挂载仓库联合搜索关键代码入口（无仓库隔离）。", _usage(78, 22))

            if wants_subagent:
                sub1 = {
                    "agent_name": "memory_researcher",
                    "task": "调研 mini_agent 三层记忆与 80% 上下文压缩设计要点",
                    "system_prompt": "你是专注架构分析的子 Agent，简明提炼核心机制。",
                    "allowed_tools": ["search_local_notes"],
                }
                sub2 = {
                    "agent_name": "cost_calculator",
                    "task": "结合 subagent 机制调研并计算 (128 * 25) + 640 的基准开销",
                    "system_prompt": "你是负责量化核算的子 Agent。",
                    "allowed_tools": ["calculate", "search_local_notes"],
                }
                return LLMResponseRecord(
                    response_id=new_id("resp"),
                    model=self.model,
                    reasoning_content="该任务适合拆分为两个独立子任务，并发派发给通用子 Agent 并行处理，避免污染主上下文。",
                    finish_reason="tool_calls",
                    latency_ms=250.0,
                    usage=_usage(110, reasoning_tokens=45),
                    tool_calls=[
                        ToolCall(
                            id=new_id("call"),
                            name="run_subagent",
                            raw_arguments=json.dumps(sub1, ensure_ascii=False),
                            parsed_arguments=sub1,
                        ),
                        ToolCall(
                            id=new_id("call"),
                            name="run_subagent",
                            raw_arguments=json.dumps(sub2, ensure_ascii=False),
                            parsed_arguments=sub2,
                        ),
                    ],
                )

            if wants_save_mem:
                args = {
                    "content": user_msg,
                    "category": "preference",
                    "tags": ["user_preference", "demo"],
                    "importance": 4,
                }
                return self._tool_resp("save_memory", args, "识别到用户希望跨会话记住该偏好，调用 save_memory 写入长期记忆。", _usage(68, 24))

            if wants_search_mem:
                args = {"query": user_msg, "limit": 5}
                return self._tool_resp("search_memory", args, "先检索长期记忆以确认历史保存的用户偏好和事实。", _usage(60, 20))

            if wants_calc:
                args = {"expression": "(1234 + 5678) * 3"}
                return self._tool_resp("calculate", args, "检测到数学计算需求，调用 calculate 工具确保结果精确。", _usage(56, 18))

            return LLMResponseRecord(
                response_id=new_id("resp"),
                model=self.model,
                reasoning_content="当前处于 Demo Mock 模式，无需调用外部 API 即可完成直接回复与细粒度统计演示。",
                content=(
                    f"已收到你的消息：**{user_msg}**\n\n"
                    "当前运行在 **Demo Mock 模式**（点击输入框右下角模型名称即可切换真实模型或打开设置中心）。\n\n"
                    "你可以试着让我：\n"
                    "- **并行子 Agent 调研**：输入「并行调研并对比记忆与子Agent设计」\n"
                    "- **跨多仓库联合看代码**：在顶部勾选多个仓库后问「搜索所有仓库里的 class Agent」\n"
                    "- **生成办公文档/图表**：输入「生成一份 Word / Excel / PPT / PDF / 图表 报告」"
                ),
                finish_reason="stop",
                latency_ms=220.0,
                usage=_usage(155, reasoning_tokens=34),
            )

        joined = "\n\n".join(
            f"- **{tr.name}** (`{tr.tool_call_id}`):\n  {tr.content}"
            for tr in tool_results
        )
        return LLMResponseRecord(
            response_id=new_id("resp"),
            model=self.model,
            reasoning_content="所有工具 / 子 Agent 结果均已返回，正在汇总生成最终答复。",
            content=(
                "已完成执行与汇总，结果如下：\n\n"
                f"{joined}\n\n"
                "> 提示：上方折叠卡片可查看每步推理、工具入参与子 Agent 轨迹；如果生成了文档/图表，下方可直接点击下载。"
            ),
            finish_reason="stop",
            latency_ms=240.0,
            usage=_usage(136, reasoning_tokens=30),
        )

    def _tool_resp(
        self,
        tool_name: str,
        args: dict[str, Any],
        reasoning: str,
        usage: Usage,
    ) -> LLMResponseRecord:
        return LLMResponseRecord(
            response_id=new_id("resp"),
            model=self.model,
            reasoning_content=reasoning,
            finish_reason="tool_calls",
            latency_ms=190.0,
            usage=usage,
            tool_calls=[
                ToolCall(
                    id=new_id("call"),
                    name=tool_name,
                    raw_arguments=json.dumps(args, ensure_ascii=False),
                    parsed_arguments=args,
                )
            ],
        )
