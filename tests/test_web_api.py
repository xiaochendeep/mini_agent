from __future__ import annotations

from fastapi.testclient import TestClient

from mini_agent.web.server import create_app


def test_web_ui_api_and_sse_streaming(tmp_path):
    app = create_app(
        sessions_dir=tmp_path / "sessions",
        memory_dir=tmp_path / "memory",
        repos_dir=tmp_path / "repos",
        exports_dir=tmp_path / "exports",
        data_dir=tmp_path,
    )
    client = TestClient(app)

    # Static UI
    home = client.get("/")
    assert home.status_code == 200
    assert "Mini Agent" in home.text

    # Config get/post (including v2 personalization & 80% compaction)
    cfg = client.get("/api/config").json()
    assert cfg["provider_mode"] == "mock"
    assert cfg["auto_compact"] is True
    assert cfg["compact_threshold_ratio"] == 0.8
    assert cfg["resolved_profile"]["context_window"] == 128000

    updated_cfg = client.post(
        "/api/config",
        json={
            "max_steps": 6,
            "personalization": {"base_style": "concise", "emoji": "none"},
        },
    ).json()
    assert updated_cfg["max_steps"] == 6
    assert updated_cfg["personalization"]["base_style"] == "concise"

    # Model catalog & Plugins
    assert len(client.get("/api/models/catalog").json()) >= 5
    plugins = client.get("/api/plugins").json()
    assert {p["id"] for p in plugins} >= {"github", "data_analysis", "excel", "word", "pdf", "ppt"}
    assert client.post("/api/plugins/ppt/toggle", json={"enabled": False}).json()["enabled"] is False
    assert client.post("/api/plugins/ppt/toggle", json={"enabled": True}).json()["enabled"] is True

    # Register two local repositories & mount as unified big project
    sample_repo = tmp_path / "sample_repo"
    sample_repo.mkdir()
    (sample_repo / "main.py").write_text("class Agent:\n    pass\n", encoding="utf-8")
    reg_repo = client.post("/api/repos/register-local", json={"path": str(sample_repo), "alias": "sample"}).json()
    assert reg_repo["repo_id"] == "sample"

    sample_repo_2 = tmp_path / "sample_repo_2"
    sample_repo_2.mkdir()
    (sample_repo_2 / "api.ts").write_text("export const v = 1;\n", encoding="utf-8")
    reg_repo_2 = client.post("/api/repos/register-local", json={"path": str(sample_repo_2), "alias": "frontend"}).json()
    assert reg_repo_2["repo_id"] == "frontend"

    # Session CRUD & workspace-projects endpoint
    created = client.post("/api/sessions", json={"title": "Test Session"}).json()
    sid = created["session_id"]
    assert len(client.get("/api/sessions").json()) == 1
    ws_res = client.post(
        f"/api/sessions/{sid}/workspace-projects",
        json={
            "projects": [
                {"repo_id": "sample", "source": "local"},
                {"repo_id": "frontend", "source": "local"},
            ]
        },
    ).json()
    assert ws_res["active_repos"] == ["sample", "frontend"]
    assert ws_res["active_repo_branches"]["sample"] == "local"

    # SSE chat stream triggering parallel sub-agents & follow-up suggestions
    with client.stream(
        "POST",
        f"/api/sessions/{sid}/chat/stream",
        json={"message": "并行调研并对比记忆与子Agent", "enable_subagent": True},
    ) as resp:
        assert resp.status_code == 200
        body = "".join(resp.iter_text())

    assert "event: run_start" in body
    assert "event: subagent_start" in body
    assert "event: subagent_end" in body
    assert "event: suggestions" in body
    assert "event: session_updated" in body

    # This fixture explicitly authorizes writes; approval/deny behavior has separate tests.
    client.post("/api/config", json={"approval_mode": "auto"})
    # Trigger Word document export via SmartDemoLLMProvider & download it
    with client.stream(
        "POST",
        f"/api/sessions/{sid}/chat/stream",
        json={"message": "生成一份 Word 总结报告"},
    ) as resp2:
        assert resp2.status_code == 200
        body2 = "".join(resp2.iter_text())
    assert "mini_agent_report.docx" in body2
    dl = client.get("/api/files/exports/mini_agent_report.docx")
    assert dl.status_code == 200
    assert len(dl.content) > 100

    # Usage analytics endpoint (hourly & daily)
    usage_h = client.get("/api/usage?granularity=hour&window=24").json()
    assert len(usage_h["buckets"]) == 24
    assert usage_h["totals"]["usage"]["total_tokens"] > 0
    usage_d = client.get("/api/usage?granularity=day&window=7").json()
    assert len(usage_d["buckets"]) == 7

    # File upload endpoint
    up = client.post(
        "/api/files/upload",
        files={"file": ("data.csv", b"a,b\n1,2\n", "text/csv")},
    )
    assert up.status_code == 200
    assert up.json()["filename"] == "data.csv"

    # Long-term memory CRUD
    mem_added = client.post(
        "/api/memory/long-term",
        json={"content": "Prefer concise answers", "category": "preference", "importance": 5},
    ).json()
    assert mem_added["id"].startswith("mem_")
    assert len(client.get("/api/memory/long-term").json()) == 1
    assert client.delete(f"/api/memory/long-term/{mem_added['id']}").json()["deleted"] is True
    assert client.delete(f"/api/sessions/{sid}").json()["deleted"] is True
