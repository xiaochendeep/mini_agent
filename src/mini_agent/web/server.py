from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Literal

import uvicorn
from fastapi import Body, FastAPI, File, HTTPException, UploadFile
from fastapi.responses import JSONResponse, FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from ..agent import Agent, DEFAULT_SYSTEM_PROMPT
from ..analytics import compute_usage_analytics
from ..hooks import AgentHook, ApprovalBroker, ApprovalHook, ApprovalMode, ApprovalRequest
from ..llm.base import LLMProvider
from ..llm.responses import ResponsesProvider
from ..delivery import DeliveryStore, DeliveryHook
from ..execution.client import SessionWorkspace
from .delivery_routes import install_delivery_routes
from .execution_integration import wrap_tools, finish_workspace
from .session_controls import SessionControls, SessionApprovalHook
from ..llm.openai_compat import OpenAICompatibleProvider
from ..mcp.config import McpServerConfig, load_mcp_servers_file, mask_secrets, restore_masked
from ..mcp.hub import McpHub, format_exception
from ..memory.long_term import JsonLongTermMemory
from ..memory.manager import MemoryManager
from ..memory.short_term import ShortTermMemory
from ..models_catalog import CacheStrategy, list_builtin_profiles, resolve_model_profile
from ..personalization import PersonalizationConfig
from ..plugins.agent_profiles import AgentProfilePlugin
from ..plugins.base import AssembleRequest, PluginPermissions, safe_resolve_path
from ..plugins.data_analysis import DataAnalysisPlugin
from ..plugins.github_repos import GitHubAuthManager, GitHubWorkspacePlugin, RepoManager
from ..plugins.grafana import GrafanaPlugin
from ..plugins.manager import PluginManager
from ..plugins.mcp_plugin import McpPlugin
from ..plugins.multicloud import MultiCloudPlugin
from ..plugins.office import ExcelPlugin, PdfPlugin, PptPlugin, WordPlugin
from ..plugins.workspace import WorkspacePlugin
from ..session.store import JsonFileSessionStore
from ..types import (
    AgentContext,
    CompactionRecord,
    LLMResponseRecord,
    RunRecord,
    SessionRecord,
    ToolCall,
    ToolExecutionRecord,
    new_id,
    utc_now_iso,
)
from .demo_provider import SmartDemoLLMProvider, build_demo_tools

STATIC_DIR = Path(__file__).parent / "static"


from ..session.sqlite import SQLiteSessionStore, SessionConflict
from ..memory.sqlite import SQLiteLongTermMemory
from ..runtime import RunManager


class RuntimeConfig(BaseModel):
    provider_mode: Literal["mock", "openai_compat", "responses"] = "mock"
    base_url: str = Field(
        default_factory=lambda: os.environ.get("MINI_AGENT_BASE_URL", "https://api.openai.com/v1")
    )
    api_key: str = Field(default_factory=lambda: os.environ.get("MINI_AGENT_API_KEY", ""))
    model: str = Field(
        default_factory=lambda: os.environ.get("MINI_AGENT_MODEL", "gpt-4o-mini")
    )
    reasoning_effort: str = "low"
    max_output_tokens: int = 2048
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    max_steps: int = 8
    enable_subagent: bool = True
    max_depth: int = 1
    enable_memory_tools: bool = True
    persist_tool_steps: bool = True
    record_input_messages: bool = False
    high_watermark_messages: int = 40
    low_watermark_messages: int = 24

    # v2 General paths & permissions
    workspace_root: str = "."
    sessions_dir: str = Field(
        default_factory=lambda: os.environ.get("MINI_AGENT_SESSIONS_DIR", "./sessions")
    )
    memory_dir: str = Field(
        default_factory=lambda: os.environ.get("MINI_AGENT_MEMORY_DIR", "./memory")
    )
    repos_dir: str = "./repos"
    exports_dir: str = "./exports"
    file_access: Literal["readonly", "workspace_rw", "ask"] = "workspace_rw"
    allow_code_exec: bool = False
    allow_network: bool = True

    # v2 80% Auto Compaction & Model Cache overrides
    auto_compact: bool = True
    compact_threshold_ratio: float = 0.80
    compact_mode: Literal["summarize", "watermark_trim"] = "summarize"
    custom_context_window: int | None = Field(default=None, gt=0)
    custom_cache_strategy: CacheStrategy | None = None

    # v2 Suggestions, Personalization & Usage Budgets
    enable_suggestions: bool = True
    personalization: PersonalizationConfig = Field(default_factory=PersonalizationConfig)
    hourly_token_limit: int | None = None
    daily_token_limit: int | None = None

    # v2 Plugins & GitHub
    enabled_plugins: dict[str, bool] = Field(
        default_factory=lambda: {
            "github": True,
            "data_analysis": True,
            "excel": True,
            "word": True,
            "pdf": True,
            "ppt": True,
            "workspace": True,
            "mcp": True,
            "agent_profiles": True,
            "grafana": False,
            "multicloud": False,
        }
    )
    github_client_id: str = Field(
        default_factory=lambda: os.environ.get("MINI_AGENT_GITHUB_CLIENT_ID", "")
    )

    # v3 Plugin configs (MCP / Grafana / multi-cloud ...) & tool approval policy
    plugin_configs: dict[str, dict[str, Any]] = Field(default_factory=dict)
    approval_mode: ApprovalMode = "ask"
    approval_min_risk: Literal["write", "destructive"] = "write"
    approval_timeout_s: float = 120.0


class ChatStreamRequest(BaseModel):
    request_id: str | None = None
    message: str
    enable_subagent: bool | None = None
    enable_memory_tools: bool | None = None
    active_repos: list[str] | None = None


class CreateSessionRequest(BaseModel):
    title: str = "New Chat"


class CreateMemoryRequest(BaseModel):
    content: str
    category: str = "general"
    tags: list[str] = Field(default_factory=list)
    importance: int = Field(default=3, ge=1, le=5)


class DeviceStartRequest(BaseModel):
    client_id: str = ""
    scope: str = "repo read:user"


class DevicePollRequest(BaseModel):
    client_id: str = ""
    device_code: str


class PatTokenRequest(BaseModel):
    token: str


class PullRepoRequest(BaseModel):
    repo_ref: str
    branch: str | None = None


class RegisterLocalRepoRequest(BaseModel):
    path: str
    alias: str | None = None


class SessionReposRequest(BaseModel):
    active_repos: list[str]


class WorkspaceProjectItem(BaseModel):
    repo_id: str | None = None
    full_name: str | None = None
    branch: str | None = None
    source: Literal["github", "local"] = "github"


class WorkspaceProjectsRequest(BaseModel):
    projects: list[WorkspaceProjectItem]
    replace: bool = False


class PluginToggleRequest(BaseModel):
    enabled: bool


class McpServerUpsertRequest(BaseModel):
    name: str
    config: dict[str, Any]


class ApprovalDecisionRequest(BaseModel):
    approved: bool
    reason: str = ""


_SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


class SSEAgentHook(AgentHook):
    """Pushes structured agent execution events to an asyncio.Queue for SSE streaming."""

    def __init__(self, queue: asyncio.Queue[dict[str, Any] | None]) -> None:
        self.queue = queue

    async def _push(self, event_type: str, data: dict[str, Any]) -> None:
        await self.queue.put({"event": event_type, "data": data})

    async def on_run_start(self, ctx: AgentContext, run_record: RunRecord) -> None:
        await self._push(
            "run_start",
            {
                "ctx": ctx.model_dump(),
                "run_id": run_record.run_id,
                "session_id": run_record.session_id,
                "input": run_record.input,
            },
        )

    async def on_step_start(self, ctx: AgentContext, run_id: str, step_index: int) -> None:
        await self._push(
            "step_start",
            {"ctx": ctx.model_dump(), "run_id": run_id, "step_index": step_index},
        )

    async def on_llm_end(
        self,
        ctx: AgentContext,
        run_id: str,
        step_index: int,
        llm_response: LLMResponseRecord,
    ) -> None:
        await self._push(
            "llm_end",
            {
                "ctx": ctx.model_dump(),
                "run_id": run_id,
                "step_index": step_index,
                "llm_response": llm_response.model_dump(),
            },
        )

    async def on_tool_start(
        self,
        ctx: AgentContext,
        run_id: str,
        step_index: int,
        tool_call: ToolCall,
    ) -> None:
        await self._push(
            "tool_start",
            {
                "ctx": ctx.model_dump(),
                "run_id": run_id,
                "step_index": step_index,
                "tool_call": tool_call.model_dump(),
            },
        )

    async def on_tool_end(
        self,
        ctx: AgentContext,
        run_id: str,
        step_index: int,
        execution: ToolExecutionRecord,
    ) -> None:
        await self._push(
            "tool_end",
            {
                "ctx": ctx.model_dump(),
                "run_id": run_id,
                "step_index": step_index,
                "execution": execution.model_dump(),
            },
        )

    async def on_subagent_start(
        self,
        parent_ctx: AgentContext,
        child_ctx: AgentContext,
        task: str,
        tool_call_id: str,
    ) -> None:
        await self._push(
            "subagent_start",
            {
                "parent_ctx": parent_ctx.model_dump(),
                "child_ctx": child_ctx.model_dump(),
                "task": task,
                "tool_call_id": tool_call_id,
            },
        )

    async def on_subagent_end(
        self,
        parent_ctx: AgentContext,
        child_ctx: AgentContext,
        child_run_record: RunRecord,
        tool_call_id: str,
    ) -> None:
        await self._push(
            "subagent_end",
            {
                "parent_ctx": parent_ctx.model_dump(),
                "child_ctx": child_ctx.model_dump(),
                "tool_call_id": tool_call_id,
                "child_run_record": child_run_record.model_dump(),
            },
        )

    async def on_context_usage(self, ctx, run_id, step_index, request):
        if ctx.depth: return
        await self._push("context_usage", {"run_id":run_id,"step_index":step_index,"model":request.model,
            "context_window":request.context_window,"input_tokens":request.context_input_tokens,
            "ratio":request.context_input_tokens/max(1,request.context_window),
            "measurement":request.context_measurement,"capacity_source":request.capacity_source,
            "timestamp":utc_now_iso()})

    async def on_compaction(
        self,
        ctx: AgentContext,
        run_id: str,
        record: CompactionRecord,
    ) -> None:
        await self._push(
            "compaction",
            {
                "ctx": ctx.model_dump(),
                "run_id": run_id,
                "compaction": record.model_dump(),
            },
        )

    async def on_suggestions(
        self,
        ctx: AgentContext,
        run_id: str,
        suggestions: list[str],
    ) -> None:
        await self._push(
            "suggestions",
            {
                "ctx": ctx.model_dump(),
                "run_id": run_id,
                "suggestions": list(suggestions),
            },
        )

    async def on_error(self, ctx: AgentContext, run_id: str, error: Exception) -> None:
        await self._push(
            "error",
            {
                "ctx": ctx.model_dump(),
                "run_id": run_id,
                "error": f"{type(error).__name__}: {error}",
            },
        )

    async def on_run_end(self, ctx: AgentContext, run_record: RunRecord) -> None:
        await self._push(
            "run_end",
            {
                "ctx": ctx.model_dump(),
                "run_record": run_record.model_dump(),
            },
        )


def _build_provider(cfg: RuntimeConfig) -> LLMProvider:
    if cfg.provider_mode == "responses":
        return ResponsesProvider(cfg.model,cfg.base_url,cfg.api_key,max_output_tokens=cfg.max_output_tokens,reasoning_effort=cfg.reasoning_effort)
    if cfg.provider_mode == "openai_compat":
        if not cfg.api_key.strip():
            raise HTTPException(
                status_code=400,
                detail="API key is required when provider_mode is 'openai_compat'.",
            )
        return OpenAICompatibleProvider(
            model=cfg.model,
            api_key=cfg.api_key.strip(),
            base_url=cfg.base_url.strip() or "https://api.openai.com/v1",
            cache_strategy=cfg.custom_cache_strategy,
        )
    return SmartDemoLLMProvider()


def _safe_config_view(cfg: RuntimeConfig) -> dict[str, Any]:
    data = cfg.model_dump()
    if data.get("api_key"):
        key = data["api_key"]
        data["api_key_masked"] = f"{key[:4]}...{key[-4:]}" if len(key) > 8 else "****"
    else:
        data["api_key_masked"] = ""
    data["has_api_key"] = bool(data.get("api_key"))
    data["api_key"] = ""
    data["plugin_configs"] = mask_secrets(data.get("plugin_configs") or {})
    active_model = cfg.model if cfg.provider_mode != "mock" else "gemini-demo-mock"
    data["resolved_profile"] = resolve_model_profile(
        active_model,
        custom_context_window=cfg.custom_context_window,
        custom_cache_strategy=cfg.custom_cache_strategy,
    ).model_dump()
    return data


def _save_config_file(config_path: Path, cfg: RuntimeConfig) -> None:
    config_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = config_path.with_suffix(".json.tmp")
    tmp.write_text(cfg.model_dump_json(indent=2), encoding="utf-8")
    os.replace(tmp, config_path)


def create_app(
    sessions_dir: str | Path | None = None,
    memory_dir: str | Path | None = None,
    repos_dir: str | Path | None = None,
    exports_dir: str | Path | None = None,
    data_dir: str | Path | None = None,
    initial_config: RuntimeConfig | None = None,
) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(app_: FastAPI) -> AsyncIterator[None]:
        manager: PluginManager = app_.state.plugin_manager
        app_.state.runs.start()
        warmup = asyncio.create_task(manager.start_enabled())
        try:
            yield
        finally:
            if not warmup.done():
                warmup.cancel()
            await app_.state.runs.close()
            await asyncio.gather(warmup, return_exceptions=True)
            await manager.stop_all()

    app = FastAPI(title="mini_agent Web UI", version="0.3.0", lifespan=lifespan)

    base_data = Path(data_dir or os.environ.get("MINI_AGENT_DATA_DIR", "."))
    config_path = base_data / "config.json"

    if initial_config is not None:
        cfg = initial_config
    elif config_path.exists():
        try:
            cfg = RuntimeConfig.model_validate_json(config_path.read_text(encoding="utf-8"))
        except Exception:
            cfg = RuntimeConfig()
    else:
        cfg = RuntimeConfig()
        if cfg.api_key:
            cfg.provider_mode = "openai_compat"

    if sessions_dir is not None:
        cfg.sessions_dir = str(sessions_dir)
    if memory_dir is not None:
        cfg.memory_dir = str(memory_dir)
    if repos_dir is not None:
        cfg.repos_dir = str(repos_dir)
    if exports_dir is not None:
        cfg.exports_dir = str(exports_dir)
    if data_dir is not None and cfg.workspace_root == ".":
        cfg.workspace_root = str(base_data)

    app.state.config = cfg
    app.state.config_path = config_path
    app.state.github_auth = GitHubAuthManager(base_data / "github_auth.json")

    store_backend = SQLiteSessionStore(cfg.sessions_dir)
    memory_backend = SQLiteLongTermMemory(cfg.memory_dir)
    app.state.runs = RunManager(store_backend)
    controls = SessionControls(app,store_backend)
    controls.install()
    app.state.execution_url = os.environ.get("MINI_AGENT_EXECUTION_URL", "")
    app.state.execution_token = os.environ.get("MINI_AGENT_EXECUTION_TOKEN", "")
    delivery = DeliveryStore(base_data / "delivery.sqlite3")
    install_delivery_routes(app, store_backend, base_data, delivery)

    @app.exception_handler(SessionConflict)
    async def session_conflict(request, exc):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    def _get_store() -> SQLiteSessionStore:
        return store_backend

    def _get_long_term() -> SQLiteLongTermMemory:
        return memory_backend

    def _get_repo_manager() -> RepoManager:
        return RepoManager(Path(app.state.config.repos_dir))

    def _get_permissions() -> PluginPermissions:
        c: RuntimeConfig = app.state.config
        return PluginPermissions(
            file_access=c.file_access,
            allow_code_exec=c.allow_code_exec,
            allow_network=c.allow_network,
            workspace_root=Path(c.workspace_root),
            exports_dir=Path(c.exports_dir),
            repos_dir=Path(c.repos_dir),
        )

    manager = PluginManager(
        permissions_provider=_get_permissions,
        enabled_provider=lambda: app.state.config.enabled_plugins,
        config_provider=lambda pid: app.state.config.plugin_configs.get(pid, {}),
        data_dir=base_data,
        mcp_hub=McpHub(log_dir=base_data / "logs"),
    )
    for plugin in (
        GitHubWorkspacePlugin(repo_manager=_get_repo_manager(), auth_manager=app.state.github_auth),
        DataAnalysisPlugin(),
        ExcelPlugin(),
        WordPlugin(),
        PdfPlugin(),
        PptPlugin(),
        WorkspacePlugin(),
        McpPlugin(),
        GrafanaPlugin(),
        MultiCloudPlugin(),
        AgentProfilePlugin(),
    ):
        manager.register(plugin)
    manager.discover_entry_points()
    app.state.plugin_manager = manager
    def _audit_approval(req, event, data):
        if req.task_id:
            store_backend.append_event(req.task_id, event, {"approval_id": req.approval_id, "run_id": req.run_id, **data})

    app.state.approvals = ApprovalBroker(audit=_audit_approval)
    app.state.background_tasks = set()
    app.state.tool_write_lock = asyncio.Lock()
    app.state.tool_slots = asyncio.Semaphore(8)

    def _spawn(coro: Any) -> None:
        task = asyncio.create_task(coro)
        app.state.background_tasks.add(task)
        task.add_done_callback(app.state.background_tasks.discard)

    def _require_plugin(plugin_id: str):
        plugin = manager.get(plugin_id)
        if plugin is None:
            raise HTTPException(status_code=404, detail=f"Plugin '{plugin_id}' not found")
        return plugin

    def _save_plugin_config(plugin_id: str, raw: dict[str, Any]) -> None:
        c: RuntimeConfig = app.state.config
        c.plugin_configs[plugin_id] = raw
        _save_config_file(app.state.config_path, c)

    def _mcp_raw_config() -> dict[str, Any]:
        raw = dict(app.state.config.plugin_configs.get("mcp", {}))
        raw.setdefault("servers", {})
        return raw

    def _mcp_servers_file() -> Path:
        raw_path = _mcp_raw_config().get("servers_file") or os.environ.get("MINI_AGENT_MCP_CONFIG")
        return Path(raw_path).expanduser() if raw_path else base_data / "mcp_servers.json"

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(str(STATIC_DIR / "index.html"))

    @app.get("/api/config")
    async def get_config() -> dict[str, Any]:
        result=_safe_config_view(app.state.config)
        capacity=await controls.catalog.resolve(app.state.config)
        result['resolved_profile']['context_window']=capacity['context_window']
        result['resolved_profile']['capacity_source']=capacity['capacity_source']
        return result

    @app.post("/api/config")
    async def update_config(payload: dict[str, Any]) -> dict[str, Any]:
        current: RuntimeConfig = app.state.config
        for key in ("sessions_dir", "memory_dir"):
            if key in payload and payload[key] != getattr(current, key):
                raise HTTPException(409, "Storage path changes require a stopped-service migration")
        merged = current.model_dump()
        for key, value in payload.items():
            if key == "api_key" and (value is None or value == ""):
                continue
            if key == "plugin_configs":
                value = restore_masked(value, merged.get("plugin_configs"))
            if key in merged:
                merged[key] = value
        app.state.config = RuntimeConfig.model_validate(merged)
        _save_config_file(app.state.config_path, app.state.config)
        return _safe_config_view(app.state.config)

    @app.get("/api/models/catalog")
    async def models_catalog() -> list[dict[str, Any]]:
        return [p.model_dump() for p in list_builtin_profiles()]

    @app.get("/api/usage")
    async def get_usage(
        granularity: Literal["hour", "day"] = "hour",
        window: int | None = None,
    ) -> dict[str, Any]:
        c: RuntimeConfig = app.state.config
        return compute_usage_analytics(
            store=_get_store(),
            granularity=granularity,
            window=window,
            hourly_limit=c.hourly_token_limit,
            daily_limit=c.daily_token_limit,
        )

    @app.get("/api/plugins")
    async def list_plugins() -> list[dict[str, Any]]:
        return manager.describe_all()

    @app.post("/api/plugins/{plugin_id}/toggle")
    async def toggle_plugin(plugin_id: str, req: PluginToggleRequest) -> dict[str, Any]:
        _require_plugin(plugin_id)
        c: RuntimeConfig = app.state.config
        c.enabled_plugins[plugin_id] = req.enabled
        _save_config_file(app.state.config_path, c)
        if req.enabled:
            _spawn(manager.ensure_started(plugin_id))
        else:
            await manager.stop(plugin_id)
        return {"plugin_id": plugin_id, "enabled": req.enabled}

    @app.get("/api/plugins/{plugin_id}/config")
    async def get_plugin_config(plugin_id: str) -> dict[str, Any]:
        plugin = _require_plugin(plugin_id)
        if plugin.config_model is None:
            raise HTTPException(status_code=400, detail=f"Plugin '{plugin_id}' has no configuration")
        try:
            value = manager.validate_config(plugin).model_dump(mode="json")
        except ValidationError:
            value = app.state.config.plugin_configs.get(plugin_id, {})
        return {
            "plugin_id": plugin_id,
            "schema": manager.config_schema(plugin),
            "value": mask_secrets(value),
        }

    @app.put("/api/plugins/{plugin_id}/config")
    async def put_plugin_config(plugin_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        plugin = _require_plugin(plugin_id)
        if plugin.config_model is None:
            raise HTTPException(status_code=400, detail=f"Plugin '{plugin_id}' has no configuration")
        raw = restore_masked(payload, app.state.config.plugin_configs.get(plugin_id, {}))
        try:
            validated = manager.validate_config(plugin, raw)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=json.loads(exc.json()))
        _save_plugin_config(plugin_id, validated.model_dump(mode="json"))
        await manager.stop(plugin_id)
        if manager.is_enabled(plugin_id):
            _spawn(manager.ensure_started(plugin_id))
        return {"plugin_id": plugin_id, "value": mask_secrets(validated.model_dump(mode="json"))}

    @app.get("/api/plugins/{plugin_id}/health")
    async def plugin_health(plugin_id: str) -> dict[str, Any]:
        _require_plugin(plugin_id)
        return manager.health(plugin_id).model_dump()

    @app.post("/api/plugins/{plugin_id}/restart")
    async def restart_plugin(plugin_id: str) -> dict[str, Any]:
        _require_plugin(plugin_id)
        await manager.reconfigure(plugin_id)
        return manager.describe(plugin_id)

    # --- MCP server management (backed by the `mcp` plugin config) ---
    @app.get("/api/mcp/servers")
    async def list_mcp_servers() -> dict[str, Any]:
        raw = _mcp_raw_config()
        file_path = _mcp_servers_file()
        try:
            file_servers = {n: c.model_dump(mode="json") for n, c in load_mcp_servers_file(file_path).items()}
        except Exception as exc:
            file_servers = {"__error__": {"description": format_exception(exc)}}
        return {
            "servers": mask_secrets(raw["servers"]),
            "file": str(file_path),
            "file_servers": mask_secrets(file_servers),
            "status": {
                k.split(":", 1)[1]: v for k, v in manager.mcp_hub.status().items() if k.startswith("mcp:")
            },
        }

    @app.post("/api/mcp/servers")
    async def upsert_mcp_server(req: McpServerUpsertRequest) -> dict[str, Any]:
        if not _SERVER_NAME_RE.match(req.name):
            raise HTTPException(status_code=400, detail="Server name must match [A-Za-z0-9_-]{1,40}")
        raw = _mcp_raw_config()
        merged = restore_masked(req.config, raw["servers"].get(req.name))
        try:
            cfg = McpServerConfig.model_validate(merged)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=json.loads(exc.json()))
        if cfg.transport == "stdio" and not cfg.command:
            raise HTTPException(status_code=400, detail="stdio server requires 'command'")
        if cfg.transport != "stdio" and not cfg.url:
            raise HTTPException(status_code=400, detail=f"{cfg.transport} server requires 'url'")
        raw["servers"] = {**raw["servers"], req.name: cfg.model_dump(mode="json", exclude_defaults=True)}
        _save_plugin_config("mcp", raw)
        await manager.stop("mcp")
        if manager.is_enabled("mcp"):
            _spawn(manager.ensure_started("mcp"))
        return {"name": req.name, "config": mask_secrets(raw["servers"][req.name])}

    @app.delete("/api/mcp/servers/{name}")
    async def delete_mcp_server(name: str) -> dict[str, bool]:
        raw = _mcp_raw_config()
        if name not in raw["servers"]:
            raise HTTPException(status_code=404, detail="MCP server not found")
        raw["servers"] = {k: v for k, v in raw["servers"].items() if k != name}
        _save_plugin_config("mcp", raw)
        await manager.stop("mcp")
        return {"deleted": True}

    @app.post("/api/mcp/servers/{name}/test")
    async def test_mcp_server(name: str, payload: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
        raw = _mcp_raw_config()
        stored = raw["servers"].get(name)
        if payload:
            source = restore_masked(payload, stored)
        elif stored is not None:
            source = stored
        else:
            from_file = load_mcp_servers_file(_mcp_servers_file())
            if name not in from_file:
                raise HTTPException(status_code=404, detail="MCP server not found")
            source = from_file[name].model_dump()
        try:
            cfg = McpServerConfig.model_validate(source)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=json.loads(exc.json()))
        return await manager.mcp_hub.probe(cfg, key=f"mcp:{name}")

    # --- Tool approvals ---
    @app.get("/api/approvals")
    async def list_approvals() -> list[dict[str, Any]]:
        return [r.model_dump() for r in app.state.approvals.pending()]

    @app.post("/api/approvals/{approval_id}")
    async def decide_approval(approval_id: str, req: ApprovalDecisionRequest) -> dict[str, Any]:
        if not app.state.approvals.resolve(approval_id, req.approved, req.reason):
            raise HTTPException(status_code=404, detail="Approval request not found or already resolved")
        return {"approval_id": approval_id, "approved": req.approved}

    # --- GitHub Auth & Remote Repos ---
    @app.get("/api/github/status")
    async def github_status() -> dict[str, Any]:
        status = app.state.github_auth.status()
        if not status.get("client_id") and app.state.config.github_client_id:
            status["client_id"] = app.state.config.github_client_id
        return status

    @app.post("/api/github/device/start")
    async def github_device_start(req: DeviceStartRequest) -> dict[str, Any]:
        cid = req.client_id.strip() or app.state.config.github_client_id.strip()
        if cid and cid != app.state.config.github_client_id:
            app.state.config.github_client_id = cid
            _save_config_file(app.state.config_path, app.state.config)
        try:
            return await app.state.github_auth.start_device_flow(cid, scope=req.scope)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/github/device/poll")
    async def github_device_poll(req: DevicePollRequest) -> dict[str, Any]:
        cid = req.client_id.strip() or app.state.config.github_client_id.strip()
        try:
            return await app.state.github_auth.poll_device_flow(cid, req.device_code)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/github/token")
    async def github_set_token(req: PatTokenRequest) -> dict[str, Any]:
        try:
            return await app.state.github_auth.set_pat(req.token)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/github/logout")
    async def github_logout() -> dict[str, Any]:
        app.state.github_auth.logout()
        return app.state.github_auth.status()

    @app.get("/api/github/remote-repos")
    async def github_remote_repos(query: str = "") -> list[dict[str, Any]]:
        try:
            return await app.state.github_auth.list_remote_repos(query=query)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/github/repos/{owner}/{repo}/branches")
    async def github_repo_branches(owner: str, repo: str) -> dict[str, Any]:
        full_name = f"{owner}/{repo}"
        try:
            branches = await app.state.github_auth.list_repo_branches(full_name)
            return {"full_name": full_name, "branches": branches}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # --- Multi-Repo Workspace ---
    @app.get("/api/repos")
    async def list_local_repos() -> list[dict[str, Any]]:
        return [r.model_dump() for r in _get_repo_manager().list_repos()]

    @app.post("/api/repos/pull")
    async def pull_repo(req: PullRepoRequest) -> dict[str, Any]:
        try:
            entry = await _get_repo_manager().pull_github_repo(
                repo_ref=req.repo_ref,
                branch=req.branch,
                token=app.state.github_auth.access_token,
            )
            return entry.model_dump()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/repos/register-local")
    async def register_local_repo(req: RegisterLocalRepoRequest) -> dict[str, Any]:
        try:
            entry = _get_repo_manager().register_local_repo(req.path, alias=req.alias)
            return entry.model_dump()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.delete("/api/repos/{repo_id}")
    async def delete_local_repo(repo_id: str) -> dict[str, bool]:
        if not _get_repo_manager().delete_repo(repo_id):
            raise HTTPException(status_code=404, detail="Repository not found")
        return {"deleted": True}

    # --- Sessions ---
    @app.get("/api/sessions")
    async def list_sessions() -> list[dict[str, Any]]:
        sessions = _get_store().list_sessions()
        return [
            {
                "session_id": s.session_id,
                "title": s.title,
                "model": s.model,
                "updated_at": s.updated_at,
                "active_repos": s.active_repos,
                "active_repo_branches": s.active_repo_branches,
                "summary": s.summary.model_dump(),
            }
            for s in sessions
        ]

    @app.post("/api/sessions")
    async def create_session(req: CreateSessionRequest | None = None) -> dict[str, Any]:
        active_cfg: RuntimeConfig = app.state.config
        model_name = (
            active_cfg.model
            if active_cfg.provider_mode != "mock"
            else "gemini-demo-mock"
        )
        session = SessionRecord(
            session_id=new_id("sess"),
            title=(req.title if req and req.title else "New Chat"),
            model=model_name,
            system_prompt=active_cfg.system_prompt,
        )
        _get_store().save(session)
        return session.model_dump()

    @app.get("/api/sessions/{session_id}")
    async def get_session(session_id: str) -> dict[str, Any]:
        session = _get_store().load(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        return session.model_dump()

    def _ensure_session_idle(session_id):
        with _get_store().connect() as db:
            if db.execute("SELECT 1 FROM tasks WHERE session_id=? AND ended_at IS NULL", (session_id,)).fetchone():
                raise SessionConflict("Wait for or cancel this session's active tasks before changing its workspace")

    @app.post("/api/sessions/{session_id}/repos")
    async def set_session_repos(session_id: str, req: SessionReposRequest) -> dict[str, Any]:
        _ensure_session_idle(session_id)
        store = _get_store()
        session = store.load(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        session.active_repos = list(dict.fromkeys(req.active_repos))
        store.save(session)
        return {
            "session_id": session_id,
            "active_repos": session.active_repos,
            "active_repo_branches": session.active_repo_branches,
        }

    @app.post("/api/sessions/{session_id}/workspace-projects")
    async def mount_workspace_projects(session_id: str, req: WorkspaceProjectsRequest) -> dict[str, Any]:
        _ensure_session_idle(session_id)
        store = _get_store()
        session = store.load(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")

        repo_mgr = _get_repo_manager()
        mounted_ids: list[str] = [] if req.replace else list(session.active_repos)
        branches_map: dict[str, str] = {} if req.replace else dict(session.active_repo_branches)

        for item in req.projects:
            if item.source == "github" and item.full_name:
                expected_id = item.repo_id or item.full_name.replace("/", "__")
                existing = repo_mgr.get_repo(expected_id)
                needs_pull = (
                    existing is None
                    or (item.branch is not None and item.branch != existing.branch)
                )
                if needs_pull:
                    entry = await repo_mgr.pull_github_repo(
                        repo_ref=item.full_name,
                        branch=item.branch,
                        token=app.state.github_auth.access_token,
                    )
                else:
                    entry = existing
                rid = entry.repo_id
                if rid not in mounted_ids:
                    mounted_ids.append(rid)
                branches_map[rid] = entry.branch
            elif item.repo_id:
                existing = repo_mgr.get_repo(item.repo_id)
                if existing is not None:
                    if existing.source == "github" and item.branch and item.branch != existing.branch:
                        existing = await repo_mgr.pull_github_repo(
                            repo_ref=existing.full_name,
                            branch=item.branch,
                            token=app.state.github_auth.access_token,
                        )
                    if existing.repo_id not in mounted_ids:
                        mounted_ids.append(existing.repo_id)
                    branches_map[existing.repo_id] = existing.branch

        session.active_repos = list(dict.fromkeys(mounted_ids))
        session.active_repo_branches = {
            rid: branches_map[rid]
            for rid in session.active_repos
            if rid in branches_map
        }
        store.save(session)
        return {
            "session_id": session_id,
            "active_repos": session.active_repos,
            "active_repo_branches": session.active_repo_branches,
            "repos": [r.model_dump() for r in repo_mgr.list_repos()],
        }

    @app.delete("/api/sessions/{session_id}")
    async def delete_session(session_id: str) -> dict[str, bool]:
        if not _get_store().delete(session_id):
            raise HTTPException(status_code=404, detail="Session not found")
        return {"deleted": True}

    # --- File Uploads & Exports ---
    @app.post("/api/files/upload")
    async def upload_file(file: UploadFile = File(...)) -> dict[str, Any]:
        c: RuntimeConfig = app.state.config
        uploads_dir = Path(c.workspace_root) / "uploads"
        uploads_dir.mkdir(parents=True, exist_ok=True)
        safe_name = Path(file.filename or "upload.bin").name
        dest = safe_resolve_path(uploads_dir, safe_name)
        content = await file.read()
        dest.write_bytes(content)
        return {
            "filename": safe_name,
            "path": f"uploads/{safe_name}",
            "size_bytes": len(content),
        }

    @app.get("/api/files/exports/{filename}")
    async def download_export(filename: str) -> FileResponse:
        c: RuntimeConfig = app.state.config
        exports_dir = Path(c.exports_dir)
        target = safe_resolve_path(exports_dir, Path(filename).name)
        if not target.exists() or not target.is_file():
            raise HTTPException(status_code=404, detail="Export file not found")
        return FileResponse(str(target), filename=target.name)

    async def _run_chat(session_id, req, config, task_id, queue):
        active_cfg: RuntimeConfig = config
        store = _get_store()
        long_term = _get_long_term()
        provider = _build_provider(active_cfg)
        sse_hook = SSEAgentHook(queue)
        policy=json.loads(store.task(task_id)["payload"])["_permissions"]
        capacity=await controls.catalog.resolve(active_cfg)

        existing_sess = store.load(session_id)
        active_repos = (
            req.active_repos
            if req.active_repos is not None
            else (existing_sess.active_repos if existing_sess else None)
        )

        workspace = None
        permissions = PluginPermissions(file_access=policy['file_access'],allow_code_exec=policy['allow_code_exec'],
            allow_network=policy['allow_network'],workspace_root=Path(active_cfg.workspace_root),
            exports_dir=Path(active_cfg.exports_dir),repos_dir=Path(active_cfg.repos_dir))
        if app.state.execution_url:
            workspace = SessionWorkspace(base_data, session_id, app.state.execution_url, app.state.execution_token, delivery, task_id)
            repos = [r for r in RepoManager(Path(active_cfg.repos_dir)).list_repos() if r.repo_id in (active_repos or [])]
            uploads = [(p, p.parent.name + "_" + p.name) for p in (base_data / "attachments" / session_id).glob("*/*") if p.is_file()]
            await workspace.reconnect()
            workspace.seed(repos, uploads)
            permissions = permissions.model_copy(update={"workspace_root":workspace.root,"exports_dir":workspace.root / "exports"})
        if isinstance(provider, ResponsesProvider):
            async def delta(text):
                await queue.put({"event":"model_delta","data":{"run_id":task_id,"text":text}})
            provider.on_delta = delta

        # Assemble active tools (built-in demo tools + enabled plugins)
        tools = build_demo_tools()
        assembled = await manager.assemble(
            AssembleRequest(permissions=permissions, active_repos=active_repos),
            reserved_names={t.name for t in tools},
        )
        if workspace:
            local_names = {"list_workspace_repos","list_repo_tree","search_code","read_repo_file","write_repo_file","edit_repo_file"}
            assembled.tools = [t for t in assembled.tools if assembled.tool_owners.get(t.name) != "workspace" and t.name not in local_names]
            assembled.tools.extend(workspace.tools(permissions))
            for t in assembled.tools:
                if assembled.tool_owners.get(t.name) in {'word','excel','pdf','ppt','data_analysis'}:
                    t.effect_scope='session'
            assembled.tools = wrap_tools(assembled.tools, workspace, base_data)
        tools.extend(assembled.tools)

        async def _notify_approval(approval: ApprovalRequest) -> None:
            await queue.put({"event": "approval_required", "data": approval.model_dump()})

        approval_hook = SessionApprovalHook(
            policy=policy,
            broker=app.state.approvals,
            mode=active_cfg.approval_mode,
            min_risk=active_cfg.approval_min_risk,
            timeout=active_cfg.approval_timeout_s,
            notify=_notify_approval,
            session_id=session_id,
            task_id=task_id,
        )

        enable_subagent = (
            req.enable_subagent
            if req.enable_subagent is not None
            else active_cfg.enable_subagent
        )
        enable_memory_tools = (
            req.enable_memory_tools
            if req.enable_memory_tools is not None
            else active_cfg.enable_memory_tools
        )

        memory = MemoryManager(
            short_term=ShortTermMemory(
                high_watermark_messages=active_cfg.high_watermark_messages,
                low_watermark_messages=active_cfg.low_watermark_messages,
            ),
            long_term=long_term,
            persist_tool_steps=active_cfg.persist_tool_steps,
        )

        effective_system_prompt = active_cfg.system_prompt
        if active_repos and not workspace:
            repo_mgr = _get_repo_manager()
            mounted_lines = []
            for rid in active_repos:
                entry = repo_mgr.get_repo(rid)
                if entry is not None:
                    mounted_lines.append(
                        f"- {entry.repo_id} ({entry.full_name}, branch: {entry.branch})"
                    )
            if mounted_lines:
                effective_system_prompt = (
                    f"{effective_system_prompt}\n\n"
                    "[Unified Multi-Repo Workspace]\n"
                    "The following repositories are mounted together as a single unified project without isolation. "
                    "Use list_repo_tree, search_code, read_repo_file, write_repo_file, and edit_repo_file across all of them:\n"
                    + "\n".join(mounted_lines)
                )
        if workspace:
            effective_system_prompt += "\nUse list_dir/read_file/write_file/edit_file/execute_command for the SESSION working copy. Imported repositories live under repos/<repo_id>/, inputs under inputs/. Save deliverables under exports/. Shell text operations use emulation; Python, Node, tests and builds require the offline Kubernetes sandbox. Specify purpose=test/build for validation. No network or package downloads are available. Never claim a test succeeded without a successful real execution."
        plugin_prompt = assembled.system_prompt_suffix()
        if plugin_prompt:
            effective_system_prompt = f"{effective_system_prompt}\n\n{plugin_prompt}"

        agent = Agent(
            tool_write_lock=app.state.tool_write_lock,
            tool_slots=app.state.tool_slots,
            provider=provider,
            system_prompt=effective_system_prompt,
            tools=tools,
            memory=memory,
            session_store=store,
            session_id=session_id,
            max_steps=active_cfg.max_steps,
            enable_subagent=enable_subagent,
            max_depth=active_cfg.max_depth,
            enable_memory_tools=enable_memory_tools,
            record_input_messages=active_cfg.record_input_messages,
            auto_compact=active_cfg.auto_compact,
            compact_threshold_ratio=active_cfg.compact_threshold_ratio,
            compact_mode=active_cfg.compact_mode,
            context_window=capacity["context_window"],
            capacity_source=capacity["capacity_source"],
            cache_strategy=active_cfg.custom_cache_strategy,
            personalization=active_cfg.personalization,
            enable_suggestions=active_cfg.enable_suggestions,
            hooks=[sse_hook, approval_hook, DeliveryHook(delivery,session_id), *assembled.hooks],
            agent_profiles=assembled.agent_profiles,
        )

        if req.active_repos is not None:
            agent.session_record.active_repos = list(dict.fromkeys(req.active_repos))
            store.save(agent.session_record)


        try:
            result = await agent.run(req.message, run_id=task_id)
            if workspace:
                await finish_workspace(workspace,base_data,approval_hook,agent,result)
            return result
        except BaseException as exc:
            if agent.session_record.runs and agent.session_record.runs[-1].status == "completed":
                agent.session_record.runs[-1].status = "cancelled" if isinstance(exc, asyncio.CancelledError) else "error"
                store.save(agent.session_record)
            delivery.interrupt(session_id,task_id)
            raise

    def _submit_chat(session_id, req):
        if not req.message.strip():
            raise HTTPException(400, "Message cannot be empty")
        if _get_store().load(session_id) is None:
            raise HTTPException(404, "Session not found")
        config = app.state.config.model_copy(deep=True)
        async def factory(task_id, sink):
            return await _run_chat(session_id, req, config, task_id, sink)
        return app.state.runs.submit(session_id, req.request_id or new_id("req"), req.model_dump(exclude={"request_id"}), factory, policy_resolver=lambda db: controls.policy(session_id,config,db))

    @app.post("/api/sessions/{session_id}/runs", status_code=202)
    async def submit_run(session_id: str, req: ChatStreamRequest):
        return _submit_chat(session_id, req)

    @app.get("/api/sessions/{session_id}/runs")
    async def list_runs(session_id: str):
        with _get_store().connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM tasks WHERE session_id=? ORDER BY created_at", (session_id,)).fetchall()]

    @app.get("/api/runs/{run_id}")
    async def get_run(run_id: str):
        record = _get_store().task(run_id)
        if record is None:
            raise HTTPException(404, "Run not found")
        return record

    @app.post("/api/runs/{run_id}/cancel")
    async def cancel_run(run_id: str):
        await get_run(run_id)
        return app.state.runs.cancel(run_id)

    @app.get("/api/runs/{run_id}/events")
    async def run_events(run_id: str, after: int = 0):
        await get_run(run_id)
        return StreamingResponse(app.state.runs.stream(run_id, max(0, after)), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/sessions/{session_id}/chat/stream")
    async def chat_stream(session_id: str, req: ChatStreamRequest):
        record = _submit_chat(session_id, req)
        return StreamingResponse(app.state.runs.stream(record["id"]), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Run-ID": record["id"], "X-Accel-Buffering": "no"})

    @app.get("/api/memory/long-term")
    async def list_long_term(query: str = "") -> list[dict[str, Any]]:
        lt = _get_long_term()
        items = lt.search(query=query, limit=50) if query.strip() else lt.list_all()
        return [item.model_dump() for item in items]

    @app.post("/api/memory/long-term")
    async def add_long_term(req: CreateMemoryRequest) -> dict[str, Any]:
        if not req.content.strip():
            raise HTTPException(status_code=400, detail="Content cannot be empty")
        item = _get_long_term().add(
            content=req.content,
            category=req.category,
            tags=req.tags,
            importance=req.importance,
        )
        return item.model_dump()

    @app.delete("/api/memory/long-term/{item_id}")
    async def delete_long_term(item_id: str) -> dict[str, bool]:
        if not _get_long_term().delete(item_id):
            raise HTTPException(status_code=404, detail="Memory item not found")
        return {"deleted": True}

    return app


app = create_app()


def main() -> None:
    host = os.environ.get("MINI_AGENT_HOST", "127.0.0.1")
    port = int(os.environ.get("MINI_AGENT_PORT", "8765"))
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
