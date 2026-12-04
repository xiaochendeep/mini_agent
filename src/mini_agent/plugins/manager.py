from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from ..hooks import AgentHook
from ..mcp.hub import McpHub
from ..tools.base import Tool, sanitize_tool_name
from ..tools.subagent_tool import AgentProfile
from .base import AssembleRequest, Plugin, PluginContext, PluginHealth, PluginPermissions

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "mini_agent.plugins"


@dataclass
class AssembledPlugins:
    tools: list[Tool] = field(default_factory=list)
    hooks: list[AgentHook] = field(default_factory=list)
    prompt_fragments: list[str] = field(default_factory=list)
    agent_profiles: list[AgentProfile] = field(default_factory=list)
    tool_owners: dict[str, str] = field(default_factory=dict)

    def system_prompt_suffix(self) -> str:
        return "\n\n".join(f for f in self.prompt_fragments if f)


@dataclass
class _PluginState:
    plugin: Plugin
    started: bool = False
    loop: asyncio.AbstractEventLoop | None = None
    error: str | None = None
    lock: asyncio.Lock | None = None
    lock_loop: asyncio.AbstractEventLoop | None = None


class PluginManager:
    """Owns plugin instances across requests: discovery, lifecycle and per-run assembly.

    Enabled flags and raw plugin configs live in the caller's persistent config;
    the manager reads them through the provided callables.
    """

    def __init__(
        self,
        permissions_provider: Callable[[], PluginPermissions],
        enabled_provider: Callable[[], dict[str, bool]] | None = None,
        config_provider: Callable[[str], dict[str, Any]] | None = None,
        data_dir: str | Path = ".",
        mcp_hub: McpHub | None = None,
    ) -> None:
        self._permissions_provider = permissions_provider
        self._enabled_provider = enabled_provider or (lambda: {})
        self._config_provider = config_provider or (lambda _pid: {})
        self.data_dir = Path(data_dir)
        self.mcp_hub = mcp_hub or McpHub()
        self._states: dict[str, _PluginState] = {}

    # --- Registration -------------------------------------------------
    def register(self, plugin: Plugin) -> None:
        if plugin.id in self._states:
            raise ValueError(f"Plugin '{plugin.id}' is already registered")
        self._states[plugin.id] = _PluginState(plugin=plugin)

    def discover_entry_points(self) -> list[str]:
        """Load third-party plugins published under the `mini_agent.plugins` entry-point group."""
        loaded: list[str] = []
        for ep in entry_points(group=ENTRY_POINT_GROUP):
            try:
                obj = ep.load()
                plugin = obj() if callable(obj) else obj
                if not isinstance(plugin, Plugin):
                    raise TypeError(f"entry point did not produce a Plugin (got {type(plugin).__name__})")
                if plugin.id in self._states:
                    continue
                self.register(plugin)
                loaded.append(plugin.id)
            except Exception as exc:
                logger.warning("Failed to load plugin entry point %s: %s", ep.name, exc)
        return loaded

    def get(self, plugin_id: str) -> Plugin | None:
        state = self._states.get(plugin_id)
        return state.plugin if state else None

    def plugins(self) -> list[Plugin]:
        return [s.plugin for s in self._states.values()]

    def is_enabled(self, plugin_id: str) -> bool:
        plugin = self.get(plugin_id)
        if plugin is None:
            return False
        return bool(self._enabled_provider().get(plugin_id, plugin.enabled_by_default))

    # --- Config -------------------------------------------------------
    def validate_config(self, plugin: Plugin, raw: dict[str, Any] | None = None) -> BaseModel | None:
        if plugin.config_model is None:
            return None
        data = raw if raw is not None else self._config_provider(plugin.id)
        return plugin.config_model.model_validate(data or {})

    def config_schema(self, plugin: Plugin) -> dict[str, Any] | None:
        if plugin.config_model is None:
            return None
        return plugin.config_model.model_json_schema()

    # --- Lifecycle ----------------------------------------------------
    def _lock_for(self, state: _PluginState) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if state.lock is None or state.lock_loop is not loop:
            state.lock = asyncio.Lock()
            state.lock_loop = loop
        return state.lock

    async def ensure_started(self, plugin_id: str) -> bool:
        state = self._states.get(plugin_id)
        if state is None:
            return False
        loop = asyncio.get_running_loop()
        async with self._lock_for(state):
            if state.started and state.loop is loop:
                return True
            if state.started:
                # Resources were bound to a previous event loop; rebuild them on this one.
                await self._safe_teardown(state)
            try:
                ctx = PluginContext(
                    permissions=self._permissions_provider(),
                    config=self.validate_config(state.plugin),
                    data_dir=self.data_dir,
                    mcp_hub=self.mcp_hub,
                )
                await state.plugin.setup(ctx)
                state.started = True
                state.loop = loop
                state.error = None
            except ValidationError as exc:
                state.error = f"Invalid config: {exc}"
            except Exception as exc:
                state.error = f"{type(exc).__name__}: {exc}"
                logger.warning("Plugin %s failed to start: %s", plugin_id, state.error)
            return state.started

    async def _safe_teardown(self, state: _PluginState) -> None:
        try:
            await state.plugin.teardown()
        except Exception as exc:
            logger.warning("Plugin %s teardown failed: %s", state.plugin.id, exc)
        state.started = False
        state.loop = None

    async def stop(self, plugin_id: str) -> None:
        state = self._states.get(plugin_id)
        if state is None or not state.started:
            return
        async with self._lock_for(state):
            if state.started:
                await self._safe_teardown(state)

    async def start_enabled(self) -> None:
        await asyncio.gather(
            *(self.ensure_started(pid) for pid in self._states if self.is_enabled(pid))
        )

    async def stop_all(self) -> None:
        await asyncio.gather(*(self.stop(pid) for pid in list(self._states)))
        await self.mcp_hub.stop_all()

    async def reconfigure(self, plugin_id: str) -> None:
        """Restart a plugin so it picks up new config or enable state."""
        await self.stop(plugin_id)
        state = self._states.get(plugin_id)
        if state is not None:
            state.error = None
        if self.is_enabled(plugin_id):
            await self.ensure_started(plugin_id)

    # --- Introspection ------------------------------------------------
    def health(self, plugin_id: str) -> PluginHealth:
        state = self._states.get(plugin_id)
        if state is None:
            return PluginHealth(status="error", message="Unknown plugin")
        if state.error:
            return PluginHealth(status="error", message=state.error)
        if not self.is_enabled(plugin_id):
            return PluginHealth(status="stopped", message="Disabled")
        if not state.started:
            return PluginHealth(status="stopped", message="Not started yet (starts on first use)")
        try:
            return state.plugin.health()
        except Exception as exc:
            return PluginHealth(status="error", message=f"{type(exc).__name__}: {exc}")

    def describe(self, plugin_id: str, request: AssembleRequest | None = None) -> dict[str, Any]:
        state = self._states[plugin_id]
        plugin = state.plugin
        req = request or AssembleRequest(permissions=self._permissions_provider())
        try:
            tools = plugin.for_request(req).get_tools(req.permissions)
        except Exception as exc:
            logger.warning("Plugin %s get_tools failed: %s", plugin_id, exc)
            tools = []
        return {
            "id": plugin.id,
            "name": plugin.name,
            "description": plugin.description,
            "category": plugin.category,
            "enabled": self.is_enabled(plugin_id),
            "tools": [t.name for t in tools],
            "tool_risks": {t.name: t.risk for t in tools},
            "has_config": plugin.config_model is not None,
            "health": self.health(plugin_id).model_dump(),
            "agent_profiles": [p.name for p in plugin.agent_profiles()],
        }

    def describe_all(self) -> list[dict[str, Any]]:
        return [self.describe(pid) for pid in self._states]

    # --- Assembly -----------------------------------------------------
    async def assemble(self, request: AssembleRequest, reserved_names: set[str] | None = None) -> AssembledPlugins:
        """Collect tools, hooks, prompt fragments and agent profiles from enabled plugins.

        On a tool-name clash the later tool is exposed as `{plugin_id}__{name}`.
        """
        out = AssembledPlugins()
        taken: set[str] = set(reserved_names or ())
        for pid, state in self._states.items():
            if not self.is_enabled(pid):
                continue
            if not await self.ensure_started(pid):
                continue
            try:
                bound = state.plugin.for_request(request)
                plugin_tools = bound.get_tools(request.permissions)
                hooks = bound.get_hooks()
                fragment = bound.system_prompt_fragment()
                profiles = bound.agent_profiles()
            except Exception as exc:
                logger.warning("Plugin %s failed during assembly: %s", pid, exc)
                state.error = f"{type(exc).__name__}: {exc}"
                continue

            for t in plugin_tools:
                name = t.name
                if name in taken:
                    name = sanitize_tool_name(f"{pid}__{t.name}")
                    if name in taken:
                        logger.warning("Dropping duplicate tool %s from plugin %s", t.name, pid)
                        continue
                    t = t.renamed(name)
                taken.add(name)
                out.tools.append(t)
                out.tool_owners[name] = pid
            out.hooks.extend(hooks)
            if fragment:
                out.prompt_fragments.append(fragment)
            out.agent_profiles.extend(profiles)
        return out
