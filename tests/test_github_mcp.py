from __future__ import annotations

import pytest
from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from fastapi.testclient import TestClient

from mini_agent import AssembleRequest, PluginPermissions
from mini_agent.mcp.hub import McpHub
from mini_agent.plugins.base import PluginContext
from mini_agent.plugins.github_repos import GitHubPluginConfig, GitHubWorkspacePlugin, RepoManager
from mini_agent.web.server import create_app


async def test_github_mcp_lifecycle_request_binding_and_permissions(tmp_path):
    server = MCPServer("github-test")

    @server.tool(annotations=ToolAnnotations(read_only_hint=True))
    def read_repo() -> str:
        return "repo contents"

    @server.tool(annotations=ToolAnnotations(destructive_hint=False))
    def create_issue() -> str:
        return "created"

    hub = McpHub()
    hub.register_target("github:github", server)
    plugin = GitHubWorkspacePlugin(RepoManager(tmp_path / "repos"))
    config = GitHubPluginConfig(mcp_enabled=True, mcp_token="test-only")
    ctx = PluginContext(PluginPermissions(), config=config, mcp_hub=hub)
    try:
        await plugin.setup(ctx)
        assert plugin.health().status == "ok"
        bound = plugin.for_request(AssembleRequest(active_repos=[]))
        tools = {t.name: t for t in bound.get_tools(PluginPermissions())}
        assert "github_mcp__read_repo" in tools
        assert "github_mcp__create_issue" not in tools
        assert await tools["github_mcp__read_repo"].invoke({}) == "repo contents"
        assert await tools["list_workspace_repos"].invoke({}) == []
        assert not any(t.name.startswith("github_mcp__") for t in bound.get_tools(PluginPermissions(allow_network=False)))
        await plugin.teardown()
        assert not plugin.connected_servers()
        config.mcp_readonly = False
        await plugin.setup(ctx)
        tools = {t.name: t for t in plugin.get_tools(PluginPermissions())}
        assert tools["github_mcp__create_issue"].risk == "write"
    finally:
        await plugin.teardown()


async def test_github_missing_credentials_and_network_disabled(tmp_path, monkeypatch):
    plugin = GitHubWorkspacePlugin(RepoManager(tmp_path / "repos"))
    monkeypatch.delenv("MISSING_GITHUB_TOKEN", raising=False)
    config = GitHubPluginConfig(mcp_enabled=True, mcp_token="${MISSING_GITHUB_TOKEN}")
    await plugin.setup(PluginContext(PluginPermissions(), config=config))
    assert plugin.health().status == "degraded"
    assert not plugin._servers
    config.mcp_token = "test-only"
    await plugin.setup(PluginContext(PluginPermissions(allow_network=False), config=config))
    assert not plugin._servers
    assert "网络" in plugin._skipped["github"]
    await plugin.teardown()


def test_github_config_masking_and_legacy_routes(tmp_path):
    app = create_app(data_dir=tmp_path, sessions_dir=tmp_path / "sessions", memory_dir=tmp_path / "memory", repos_dir=tmp_path / "repos", exports_dir=tmp_path / "exports")
    with TestClient(app) as client:
        original = client.get("/api/github/status").json()
        cfg = client.get("/api/plugins/github/config").json()["value"]
        assert cfg["mcp_readonly"] is True and cfg["mcp_enabled"] is False
        cfg["mcp_token"] = "test-only-secret"
        saved = client.put("/api/plugins/github/config", json=cfg).json()["value"]
        assert saved["mcp_token"] == "********"
        client.put("/api/plugins/github/config", json=saved).raise_for_status()
        assert app.state.config.plugin_configs["github"]["mcp_token"] == "test-only-secret"
        assert client.get("/api/github/status").json() == original
        assert client.get("/api/repos").status_code == 200
