from __future__ import annotations

import json
from datetime import datetime, timedelta

from mini_agent import (
    DataAnalysisPlugin,
    ExcelPlugin,
    JsonFileSessionStore,
    LLMRequestRecord,
    LLMResponseRecord,
    PdfPlugin,
    PluginPermissions,
    PptPlugin,
    RunRecord,
    SessionRecord,
    StepRecord,
    ToolCall,
    ToolExecutionRecord,
    Usage,
    WordPlugin,
    compute_usage_analytics,
)


def test_usage_analytics_hourly_and_daily(tmp_path):
    store = JsonFileSessionStore(tmp_path / "sessions")
    now = datetime(2026, 11, 30, 15, 30, 0)

    sub_step = StepRecord(
        step_index=1,
        started_at=(now - timedelta(hours=1)).isoformat(),
        ended_at=(now - timedelta(hours=1)).isoformat(),
        llm_request=LLMRequestRecord(
            model="deepseek-chat",
            message_count=2,
            total_history_messages=2,
            trimmed_message_count=0,
        ),
        llm_response=LLMResponseRecord(
            model="deepseek-chat",
            usage=Usage(input_tokens=100, cache_read_tokens=50, uncached_input_tokens=50, output_tokens=40, total_tokens=140),
        ),
    )

    main_step = StepRecord(
        step_index=1,
        started_at=now.isoformat(),
        ended_at=now.isoformat(),
        llm_request=LLMRequestRecord(
            model="gpt-4o",
            message_count=3,
            total_history_messages=3,
            trimmed_message_count=0,
        ),
        llm_response=LLMResponseRecord(
            model="gpt-4o",
            usage=Usage(input_tokens=300, cache_read_tokens=200, uncached_input_tokens=100, output_tokens=60, total_tokens=360),
        ),
        tool_executions=[
            ToolExecutionRecord(
                tool_call_id="c1",
                tool_name="run_subagent",
                subagent_trace=RunRecord(
                    run_id="sub_1",
                    session_id="s1",
                    role="subagent",
                    depth=1,
                    input="sub",
                    steps=[sub_step],
                ),
            )
        ],
    )

    sess = SessionRecord(
        session_id="s1",
        model="gpt-4o",
        runs=[RunRecord(run_id="r1", session_id="s1", input="hi", steps=[main_step])],
    )
    store.save(sess)

    hourly = compute_usage_analytics(store, granularity="hour", window=24, hourly_limit=300, now=now)
    assert hourly["totals"]["total_steps"] == 2
    assert hourly["totals"]["main_tokens"] == 360
    assert hourly["totals"]["subagent_tokens"] == 140
    assert hourly["totals"]["cache_hit_rate"] == 62.5
    assert hourly["budget"]["current_hour_tokens"] == 360
    assert hourly["budget"]["hourly_exceeded"] is True

    daily = compute_usage_analytics(store, granularity="day", window=7, daily_limit=1000, now=now)
    assert len(daily["buckets"]) == 7
    assert daily["budget"]["current_day_tokens"] == 500
    assert daily["budget"]["daily_exceeded"] is False


async def test_office_and_data_analysis_plugins(tmp_path):
    perms = PluginPermissions(
        file_access="workspace_rw",
        workspace_root=tmp_path,
        exports_dir=tmp_path / "exports",
        repos_dir=tmp_path / "repos",
    )

    # Create sample CSV
    csv_path = tmp_path / "sales.csv"
    csv_path.write_text("region,amount\nEast,100\nWest,250\nEast,150\n", encoding="utf-8")

    # Data Analysis
    da_tools = {t.name: t for t in DataAnalysisPlugin().get_tools(perms)}
    stats = await da_tools["analyze_table"].invoke({"path": "sales.csv", "group_by": "region", "agg_column": "amount"})
    assert stats["row_count"] == 3
    assert stats["column_stats"]["amount"]["sum"] == 500.0
    chart = await da_tools["generate_chart_svg"].invoke(
        {"filename": "sales_chart", "title": "Sales", "labels": ["East", "West"], "values": [250, 250]}
    )
    assert (tmp_path / "exports" / "sales_chart.svg").exists()
    assert chart["download_url"].endswith("/sales_chart.svg")

    # Excel
    xl_tools = {t.name: t for t in ExcelPlugin().get_tools(perms)}
    xl_out = await xl_tools["write_excel"].invoke(
        {"filename": "report", "sheets": {"Data": [["Region", "Amount"], ["East", 250]]}}
    )
    assert (tmp_path / "exports" / "report.xlsx").exists()
    xl_read = await xl_tools["read_excel"].invoke({"path": xl_out["filename"]})
    assert xl_read["sheets"]["Data"][1] == ["East", 250]

    # Word
    wd_tools = {t.name: t for t in WordPlugin().get_tools(perms)}
    wd_out = await wd_tools["create_word"].invoke(
        {"filename": "summary", "title": "Report", "sections": [{"heading": "Intro", "body": "Hello", "bullets": ["Item 1"]}]}
    )
    assert (tmp_path / "exports" / "summary.docx").exists()
    wd_read = await wd_tools["read_word"].invoke({"path": wd_out["filename"]})
    assert "Report" in wd_read["paragraphs"]

    # PPT
    ppt_tools = {t.name: t for t in PptPlugin().get_tools(perms)}
    ppt_out = await ppt_tools["create_ppt"].invoke(
        {"filename": "deck", "title": "Deck", "slides": [{"title": "Slide 1", "bullets": ["Point A"]}]}
    )
    assert (tmp_path / "exports" / "deck.pptx").exists()
    ppt_read = await ppt_tools["read_ppt"].invoke({"path": ppt_out["filename"]})
    assert ppt_read["slide_count"] == 2

    # PDF
    pdf_tools = {t.name: t for t in PdfPlugin().get_tools(perms)}
    pdf_out = await pdf_tools["create_pdf"].invoke(
        {"filename": "brief", "title": "PDF Title", "paragraphs": ["Line one", "Line two"]}
    )
    assert (tmp_path / "exports" / "brief.pdf").exists()
    pdf_read = await pdf_tools["read_pdf"].invoke({"path": pdf_out["filename"]})
    assert pdf_read["total_pages"] == 1
