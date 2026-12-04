from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from mini_agent import AssembleRequest, McpHub, McpServerConfig, PluginManager, PluginPermissions, ToolCall
from mini_agent.mcp import infer_risk, mask_secrets, parse_mcp_servers, restore_masked
from mini_agent.mcp.config import MASK
from mini_agent.plugins import GrafanaPlugin, McpPlugin, MultiCloudPlugin
from mini_agent.tools.registry import ToolRegistry

FAKE_SERVER = str(Path(__file__).parent / "fixtures" / "fake_mcp_server.py")


def _ann(**kw):
    return SimpleNamespace(read_only_hint=kw.get("ro"), destructive_hint=kw.get("destructive"))


def test_infer_risk_prefers_annotations_then_name_heuristic():
    assert infer_risk(SimpleNamespace(name="tag_it", annotations=_ann(ro=True))) == "read"
    assert infer_risk(SimpleNamespace(name="list_x", annotations=_ann(destructive=True))) == "destructive"
    assert infer_risk(SimpleNamespace(name="get_x", annotations=_ann(destructive=False))) == "write"
    assert infer_risk(SimpleNamespace(name="DescribeInstances", annotations=None)) == "write"
    assert infer_risk(SimpleNamespace(name="terminate_instances", annotations=None)) == "destructive"
    assert infer_risk(SimpleNamespace(name="ecs_delete_disk", annotations=None)) == "destructive"
    assert infer_risk(SimpleNamespace(name="create_bucket", annotations=None)) == "write"
    assert infer_risk(SimpleNamespace(name="create_bucket", annotations=None), {"create_bucket": "read"}) == "read"


def test_parse_cursor_format_env_expansion_and_masking():
    servers = parse_mcp_servers(
        {
            "mcpServers": {
                "fs": {"command": "npx", "args": ["-y", "server-fs", "${HOME_DIR}"]},
                "remote": {"type": "http", "url": "https://mcp.example.com/mcp", "headers": {"Authorization": "${TOKEN}"}},
                "legacy": {"url": "https://x/sse", "type": "sse"},
            }
        }
    )
    assert servers["fs"].transport == "stdio"
    assert servers["remote"].transport == "streamable_http"
    assert servers["legacy"].transport == "sse"

    expanded = servers["remote"].expanded({"TOKEN": "Bearer abc"})
    assert expanded.headers["Authorization"] == "Bearer abc"
    assert servers["fs"].expanded({"HOME_DIR": "/data"}).args[-1] == "/data"

    raw = {"env": {"API_KEY": "plain-secret", "GITHUB_TOKEN": "${GH}", "REGION": "cn"}}
    masked = mask_secrets(raw)
    assert masked == {"env": {"API_KEY": MASK, "GITHUB_TOKEN": "${GH}", "REGION": "cn"}}
    assert restore_masked(masked, raw) == raw


def test_allow_deny_lists():
    cfg = McpServerConfig(command="x", tool_allowlist=["list_*", "get_*"], tool_denylist=["get_secret"])
    assert cfg.allows_tool("list_a")
    assert not cfg.allows_tool("get_secret")
    assert not cfg.allows_tool("delete_a")


@pytest.fixture
def mcp_servers_config():
    return {
        "servers": {
            "fake": {"command": sys.executable, "args": [FAKE_SERVER], "description": "fake ops"},
            "fake_ro": {"command": sys.executable, "args": [FAKE_SERVER], "readonly": True},
        }
    }


async def test_mcp_plugin_connects_stdio_server_and_wraps_tools(tmp_path, mcp_servers_config):
    mgr = PluginManager(
        permissions_provider=lambda: PluginPermissions(workspace_root=tmp_path),
        config_provider=lambda pid: mcp_servers_config if pid == "mcp" else {},
        data_dir=tmp_path,
        mcp_hub=McpHub(log_dir=tmp_path / "logs"),
    )
    mgr.register(McpPlugin())
    try:
        out = await mgr.assemble(AssembleRequest(permissions=PluginPermissions(workspace_root=tmp_path)))
        tools = {t.name: t for t in out.tools}
        assert {n for n in tools if n.startswith("mcp__fake__")} == {
            "mcp__fake__list_instances",
            "mcp__fake__delete_instance",
            "mcp__fake__tag_instance",
            "mcp__fake__fail_always",
        }
        assert {n for n in tools if n.startswith("mcp__fake_ro__")} == {"mcp__fake_ro__list_instances"}
        assert tools["mcp__fake__delete_instance"].risk == "destructive"
        assert tools["mcp__fake__tag_instance"].risk == "write"
        assert "mcp__fake__" in out.system_prompt_suffix()

        schema = tools["mcp__fake__tag_instance"].to_openai_schema()["function"]["parameters"]
        assert set(schema["required"]) == {"instance_id", "tag"}

        listed = json.loads(await tools["mcp__fake__list_instances"].invoke({"region": "us-east-1"}))
        assert listed["region"] == "us-east-1"

        registry = ToolRegistry(list(tools.values()))
        failed = await registry.execute(
            ToolCall(id="c1", name="mcp__fake__fail_always", raw_arguments="{}", parsed_arguments={})
        )
        assert failed.is_error and failed.error_type == "McpToolError"
        missing = await registry.execute(
            ToolCall(id="c2", name="mcp__fake__tag_instance", raw_arguments="{}", parsed_arguments={})
        )
        assert missing.is_error and "instance_id" in missing.output

        health = mgr.health("mcp")
        assert health.status == "ok"
        assert health.details["servers"]["fake"]["tool_count"] == 4
    finally:
        await mgr.stop_all()


async def test_hub_reconnects_after_stop_and_reports_bad_command(tmp_path):
    hub = McpHub(log_dir=tmp_path / "logs")
    cfg = McpServerConfig(command=sys.executable, args=[FAKE_SERVER])
    conn = await hub.ensure("t:fake", cfg)
    assert conn.is_connected
    await conn.stop()
    again = await hub.ensure("t:fake", cfg)
    assert again is not conn and again.is_connected

    bad = await hub.ensure("t:bad", McpServerConfig(command="definitely-not-a-real-binary-xyz", connect_timeout=15))
    assert bad.status == "error" and bad.error
    probe = await hub.probe(cfg)
    assert probe["tool_count"] == 4
    await hub.stop_all()


async def test_hub_supports_in_process_targets(tmp_path):
    sys.path.insert(0, str(Path(FAKE_SERVER).parent))
    try:
        from fake_mcp_server import srv
    finally:
        sys.path.pop(0)
    hub = McpHub()
    hub.register_target("embed:ops", srv)
    conn = await hub.ensure("embed:ops", McpServerConfig())
    assert [t.name for t in conn.tools][:2] == ["list_instances", "delete_instance"]
    await hub.stop_all()


def test_grafana_preset_is_read_only_by_default():
    plugin = GrafanaPlugin()
    cfg = plugin.server_configs()["grafana"]
    assert cfg.command == "mcp-grafana"
    assert cfg.args == ["--transport", "stdio", "--disable-write"]
    assert cfg.env["GRAFANA_SERVICE_ACCOUNT_TOKEN"] == "${GRAFANA_SERVICE_ACCOUNT_TOKEN}"
    assert cfg.readonly and cfg.allows_tool("query_prometheus") and not cfg.allows_tool("update_dashboard")

    plugin.config = plugin.config.model_copy(update={"launch": "docker", "allow_write": True})
    docker_cfg = plugin.server_configs()["grafana"]
    assert docker_cfg.command == "docker" and "--disable-write" not in docker_cfg.args
    assert docker_cfg.tool_allowlist is None and not docker_cfg.readonly

    plugin.config = plugin.config.model_copy(update={"launch": "remote", "remote_url": None})
    assert plugin.server_configs() == {}
    assert "grafana" in plugin.health().details["skipped"]


def test_multicloud_presets_use_env_refs_and_readonly_flags(monkeypatch):
    monkeypatch.setenv("AWS_PROFILE", "readonly")
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    monkeypatch.setenv("TENCENTCLOUD_SECRET_ID", "sid")
    plugin = MultiCloudPlugin()
    clouds = plugin.config.clouds
    clouds["aws"] = clouds["aws"].model_copy(update={"enabled": True, "region": "ap-southeast-1"})
    clouds["tencent"] = clouds["tencent"].model_copy(update={"enabled": True, "services": ["cvm", "tat"]})
    clouds["huawei"] = clouds["huawei"].model_copy(update={"enabled": True})

    servers = plugin.server_configs()
    assert set(servers) == {"aws", "tencent_cvm", "tencent_tat"}
    aws = servers["aws"]
    assert aws.env["AWS_PROFILE"] == "${AWS_PROFILE}"
    assert "AWS_ACCESS_KEY_ID" not in aws.env
    assert aws.env["AWS_REGION"] == "ap-southeast-1"
    assert aws.env["READ_OPERATIONS_ONLY"] == "true"
    assert aws.readonly
    assert servers["tencent_cvm"].args == ["mcp-server-cvm"]
    assert servers["tencent_cvm"].env["TENCENTCLOUD_SECRET_ID"] == "${TENCENTCLOUD_SECRET_ID}"
    assert "huawei" in plugin._skipped

    clouds["huawei"] = clouds["huawei"].model_copy(
        update={"command": "uv", "args": ["run", "mcp-huaweicloud-rfs"], "readonly": True}
    )
    huawei = plugin.server_configs()["huawei"]
    assert huawei.command == "uv" and huawei.env["HUAWEICLOUD_MCP_READ_ONLY"] == "true"
