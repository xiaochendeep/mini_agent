from __future__ import annotations

from types import SimpleNamespace

from pydantic import BaseModel

from mini_agent import AgentHook, AgentProfile, AssembleRequest, Plugin, PluginContext, PluginManager, PluginPermissions, tool
from mini_agent.plugins import manager as manager_module


@tool(risk="read")
def ping() -> str:
    """Ping."""
    return "pong"


class LegacyPlugin(Plugin):
    """Old-style plugin implementing only get_tools."""

    id = "legacy"
    name = "Legacy"
    description = "v1 plugin"

    def get_tools(self, permissions):
        return [ping]


class ClashPlugin(Plugin):
    id = "clash"
    name = "Clash"
    description = "exposes a tool whose name collides"

    def get_tools(self, permissions):
        return [ping]


class CounterConfig(BaseModel):
    greeting: str = "hi"


class LifecyclePlugin(Plugin):
    id = "lifecycle"
    name = "Lifecycle"
    description = "tracks setup/teardown"
    config_model = CounterConfig

    def __init__(self):
        self.setups = 0
        self.teardowns = 0
        self.greeting = None
        self.hook = AgentHook()

    async def setup(self, ctx: PluginContext) -> None:
        self.setups += 1
        self.greeting = ctx.config.greeting

    async def teardown(self) -> None:
        self.teardowns += 1

    def get_tools(self, permissions):
        return []

    def get_hooks(self):
        return [self.hook]

    def system_prompt_fragment(self):
        return f"[Lifecycle] {self.greeting}"

    def agent_profiles(self):
        return [AgentProfile(name="helper", system_prompt="help")]


class BrokenPlugin(Plugin):
    id = "broken"
    name = "Broken"
    description = "fails on setup"

    async def setup(self, ctx):
        raise RuntimeError("cannot connect")

    def get_tools(self, permissions):
        return [ping]


class OptInPlugin(Plugin):
    id = "optin"
    name = "Opt-in"
    description = "disabled unless explicitly enabled"
    enabled_by_default = False

    def get_tools(self, permissions):
        return []


class RequestScopedPlugin(Plugin):
    id = "scoped"
    name = "Scoped"
    description = "binds active repos per request"

    def __init__(self, repos=None):
        self.repos = repos

    def for_request(self, request):
        return RequestScopedPlugin(repos=request.active_repos)

    def get_tools(self, permissions):
        repos = self.repos

        @tool(name="which_repos", risk="read")
        def which_repos() -> list:
            return repos or []

        return [which_repos]


def _manager(tmp_path, enabled=None, configs=None):
    enabled = enabled if enabled is not None else {}
    configs = configs if configs is not None else {}
    return PluginManager(
        permissions_provider=lambda: PluginPermissions(workspace_root=tmp_path),
        enabled_provider=lambda: enabled,
        config_provider=lambda pid: configs.get(pid, {}),
        data_dir=tmp_path,
    )


async def test_assemble_collects_tools_hooks_prompts_and_profiles(tmp_path):
    lifecycle = LifecyclePlugin()
    mgr = _manager(tmp_path, configs={"lifecycle": {"greeting": "hello"}})
    for p in (LegacyPlugin(), ClashPlugin(), lifecycle, BrokenPlugin(), OptInPlugin()):
        mgr.register(p)

    out = await mgr.assemble(AssembleRequest(permissions=PluginPermissions(workspace_root=tmp_path)))

    names = [t.name for t in out.tools]
    assert names == ["ping", "clash__ping"]
    assert out.tool_owners == {"ping": "legacy", "clash__ping": "clash"}
    assert out.hooks == [lifecycle.hook]
    assert out.system_prompt_suffix() == "[Lifecycle] hello"
    assert [p.name for p in out.agent_profiles] == ["helper"]

    assert mgr.health("broken").status == "error"
    assert "cannot connect" in mgr.health("broken").message
    assert mgr.health("optin").status == "stopped"
    assert not mgr.is_enabled("optin")

    # Started plugins are reused across requests rather than set up again.
    await mgr.assemble(AssembleRequest())
    assert lifecycle.setups == 1


async def test_reserved_names_and_reconfigure(tmp_path):
    enabled = {"lifecycle": True}
    configs = {"lifecycle": {"greeting": "v1"}}
    lifecycle = LifecyclePlugin()
    mgr = _manager(tmp_path, enabled=enabled, configs=configs)
    mgr.register(LegacyPlugin())
    mgr.register(lifecycle)

    out = await mgr.assemble(AssembleRequest(), reserved_names={"ping"})
    assert [t.name for t in out.tools] == ["legacy__ping"]

    configs["lifecycle"] = {"greeting": "v2"}
    await mgr.reconfigure("lifecycle")
    assert (lifecycle.setups, lifecycle.teardowns) == (2, 1)
    assert lifecycle.greeting == "v2"

    enabled["lifecycle"] = False
    await mgr.reconfigure("lifecycle")
    assert lifecycle.teardowns == 2
    out = await mgr.assemble(AssembleRequest())
    assert out.prompt_fragments == []

    await mgr.stop_all()


async def test_invalid_config_is_reported_not_raised(tmp_path):
    mgr = _manager(tmp_path, configs={"lifecycle": {"greeting": {"not": "a string"}}})
    mgr.register(LifecyclePlugin())
    out = await mgr.assemble(AssembleRequest())
    assert out.hooks == []
    assert mgr.health("lifecycle").message.startswith("Invalid config")


async def test_for_request_binds_per_conversation_state(tmp_path):
    mgr = _manager(tmp_path)
    mgr.register(RequestScopedPlugin())
    out = await mgr.assemble(AssembleRequest(active_repos=["a", "b"]))
    assert await out.tools[0].invoke({}) == ["a", "b"]
    described = mgr.describe("scoped")
    assert described["tools"] == ["which_repos"]
    assert described["tool_risks"] == {"which_repos": "read"}


def test_entry_point_discovery(tmp_path, monkeypatch):
    fake_eps = [
        SimpleNamespace(name="legacy", load=lambda: LegacyPlugin),
        SimpleNamespace(name="bad", load=lambda: object),
    ]
    monkeypatch.setattr(manager_module, "entry_points", lambda group: fake_eps)
    mgr = _manager(tmp_path)
    assert mgr.discover_entry_points() == ["legacy"]
    assert mgr.get("legacy") is not None
    # Re-discovery does not duplicate already registered ids.
    assert mgr.discover_entry_points() == []
