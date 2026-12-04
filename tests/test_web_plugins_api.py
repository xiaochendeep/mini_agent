from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

from mini_agent.mcp.config import MASK
from mini_agent.web.server import create_app

FAKE_SERVER = str(Path(__file__).parent / "fixtures" / "fake_mcp_server.py")


def _app(tmp_path):
    return create_app(
        sessions_dir=tmp_path / "sessions",
        memory_dir=tmp_path / "memory",
        repos_dir=tmp_path / "repos",
        exports_dir=tmp_path / "exports",
        data_dir=tmp_path,
    )


def test_plugin_catalog_config_and_approvals(tmp_path):
    with TestClient(_app(tmp_path)) as client:
        plugins = {p["id"]: p for p in client.get("/api/plugins").json()}
        assert {"workspace", "mcp", "grafana", "multicloud", "agent_profiles", "github"} <= set(plugins)
        assert plugins["grafana"]["enabled"] is False
        assert plugins["multicloud"]["enabled"] is False
        assert plugins["agent_profiles"]["agent_profiles"] == ["sre_agent", "cloud_ops_agent"]
        assert plugins["workspace"]["tool_risks"]["write_file"] == "write"
        assert plugins["grafana"]["health"]["status"] == "stopped"

        grafana_cfg = client.get("/api/plugins/grafana/config").json()
        assert grafana_cfg["schema"]["properties"]["launch"]["enum"] == ["binary", "docker", "remote"]
        assert grafana_cfg["value"]["allow_write"] is False

        bad = client.put("/api/plugins/grafana/config", json={"launch": "teleport"})
        assert bad.status_code == 422
        ok = client.put(
            "/api/plugins/grafana/config",
            json={"url": "https://grafana.example.com", "launch": "remote", "remote_url": "http://localhost:8000/mcp"},
        ).json()
        assert ok["value"]["url"] == "https://grafana.example.com"
        assert client.get("/api/config").json()["plugin_configs"]["grafana"]["launch"] == "remote"

        assert client.get("/api/plugins/github/config").status_code == 400
        assert client.get("/api/plugins/nope/health").status_code == 404

        assert client.get("/api/approvals").json() == []
        assert client.post("/api/approvals/appr_missing", json={"approved": True}).status_code == 404


def test_mcp_server_management_lifecycle(tmp_path):
    with TestClient(_app(tmp_path)) as client:
        assert client.post("/api/mcp/servers", json={"name": "bad name!", "config": {"command": "x"}}).status_code == 400
        assert client.post("/api/mcp/servers", json={"name": "remote", "config": {"type": "http"}}).status_code == 400

        server_cfg = {
            "command": sys.executable,
            "args": [FAKE_SERVER],
            "env": {"OPS_API_KEY": "super-secret", "OPS_TOKEN": "${OPS_TOKEN}"},
        }
        saved = client.post("/api/mcp/servers", json={"name": "fake", "config": server_cfg}).json()
        assert saved["config"]["env"] == {"OPS_API_KEY": MASK, "OPS_TOKEN": "${OPS_TOKEN}"}

        listing = client.get("/api/mcp/servers").json()
        assert listing["servers"]["fake"]["env"]["OPS_API_KEY"] == MASK
        assert listing["file"].endswith("mcp_servers.json")

        # Re-saving the masked value keeps the stored secret.
        client.post("/api/mcp/servers", json={"name": "fake", "config": listing["servers"]["fake"]})
        stored = client.app.state.config.plugin_configs["mcp"]["servers"]["fake"]
        assert stored["env"]["OPS_API_KEY"] == "super-secret"

        probe = client.post("/api/mcp/servers/fake/test").json()
        assert probe["status"] == "connected" and probe["tool_count"] == 4

        described = client.post("/api/plugins/mcp/restart").json()
        assert "mcp__fake__list_instances" in described["tools"]
        assert described["tool_risks"]["mcp__fake__delete_instance"] == "destructive"
        assert described["health"]["status"] == "ok"
        assert client.get("/api/mcp/servers").json()["status"]["fake"]["status"] == "connected"

        assert client.delete("/api/mcp/servers/fake").json()["deleted"] is True
        assert client.delete("/api/mcp/servers/fake").status_code == 404
        assert client.post("/api/mcp/servers/fake/test").status_code == 404
