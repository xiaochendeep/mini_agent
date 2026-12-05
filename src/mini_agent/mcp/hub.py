from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
from pathlib import Path
from typing import IO, Any, Literal

from ..types import utc_now_iso
from .config import McpServerConfig

logger = logging.getLogger(__name__)

ConnectionStatus = Literal["idle", "connecting", "connected", "error", "closed"]


class McpUnavailableError(RuntimeError):
    pass


def _require_mcp() -> Any:
    try:
        import mcp
    except ImportError as exc:
        raise McpUnavailableError(
            "MCP support requires the official SDK: pip install \"mini-agent[mcp]\""
        ) from exc
    return mcp


def format_exception(exc: BaseException) -> str:
    """Flatten (possibly nested) exception groups into a readable one-liner."""
    if isinstance(exc, BaseExceptionGroup):
        return "; ".join(format_exception(e) for e in exc.exceptions)
    msg = str(exc)
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


class McpConnection:
    """A single long-lived MCP client session.

    The SDK's async context must be entered and exited in the same task, so a
    dedicated runner task owns the session for its whole lifetime while other
    tasks issue requests through it.
    """

    def __init__(
        self,
        name: str,
        config: McpServerConfig,
        target: Any | None = None,
        log_dir: Path | None = None,
    ) -> None:
        self.name = name
        self.config = config
        self.fingerprint = config.connection_fingerprint()
        self._target = target
        self._log_dir = log_dir
        self.status: ConnectionStatus = "idle"
        self.error: str | None = None
        self.tools: list[Any] = []
        self.server_name: str | None = None
        self.connected_at: str | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self._client: Any | None = None
        self._task: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()
        self._stop = asyncio.Event()

    # --- Transport construction --------------------------------------
    def _open_errlog(self) -> IO[str]:
        if self._log_dir is not None:
            self._log_dir.mkdir(parents=True, exist_ok=True)
            safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in self.name)
            return open(self._log_dir / f"mcp-{safe}.log", "a", encoding="utf-8")
        if sys.__stderr__ is not None:
            return sys.__stderr__
        return open(os.devnull, "w", encoding="utf-8")

    def _build_client(self, errlog: IO[str]) -> tuple[Any, Any | None]:
        if self._target is None and self.config.transport == "stdio" and os.environ.get("MINI_AGENT_BLOCK_STDIO_MCP") == "1":
            raise RuntimeError("stdio MCP requires a sandbox adapter; direct host execution is disabled")
        mcp = _require_mcp()
        if self._target is not None:
            return mcp.Client(self._target), None

        cfg = self.config.expanded()
        if cfg.transport == "stdio":
            if not cfg.command:
                raise ValueError("stdio MCP server requires 'command'")
            from mcp.client.stdio import stdio_client

            params = mcp.StdioServerParameters(
                command=cfg.command,
                args=list(cfg.args),
                env=dict(cfg.env) or None,
                cwd=cfg.cwd or None,
            )
            return mcp.Client(stdio_client(params, errlog=errlog)), None

        if not cfg.url:
            raise ValueError(f"{cfg.transport} MCP server requires 'url'")
        if cfg.transport == "sse":
            from mcp.client.sse import sse_client

            return mcp.Client(sse_client(cfg.url, headers=dict(cfg.headers) or None)), None

        if not cfg.headers:
            return mcp.Client(cfg.url), None
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client

        http_client = create_mcp_http_client(headers=dict(cfg.headers))
        return mcp.Client(streamable_http_client(cfg.url, http_client=http_client)), http_client

    # --- Lifecycle ----------------------------------------------------
    async def start(self) -> None:
        if self._task is not None:
            return
        self.loop = asyncio.get_running_loop()
        self.status = "connecting"
        self._task = asyncio.create_task(self._run(), name=f"mcp:{self.name}")
        try:
            await asyncio.wait_for(self._ready.wait(), timeout=self.config.connect_timeout)
        except TimeoutError:
            self.error = f"connect timed out after {self.config.connect_timeout:.0f}s"
            self.status = "error"
            await self.stop()
            self.status = "error"

    async def _run(self) -> None:
        errlog: IO[str] | None = None
        http_client: Any | None = None
        try:
            errlog = self._open_errlog()
            client, http_client = self._build_client(errlog)
            async with client:
                self._client = client
                self.tools = await self._list_all_tools(client)
                self.server_name = self._server_name(client)
                self.connected_at = utc_now_iso()
                self.status = "connected"
                self.error = None
                self._ready.set()
                await self._stop.wait()
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            self.error = format_exception(exc)
            self.status = "error"
            logger.warning("MCP server %s failed: %s", self.name, self.error)
        finally:
            self._client = None
            if self.status in ("connected", "connecting"):
                self.status = "closed"
            self._ready.set()
            if http_client is not None:
                with contextlib.suppress(Exception):
                    await http_client.aclose()
            if errlog is not None and errlog not in (sys.__stderr__, sys.stderr):
                with contextlib.suppress(Exception):
                    errlog.close()

    @staticmethod
    def _server_name(client: Any) -> str | None:
        with contextlib.suppress(Exception):
            info = client.server_info
            if info is not None:
                return info.name
        return None

    @staticmethod
    async def _list_all_tools(client: Any) -> list[Any]:
        tools: list[Any] = []
        cursor: str | None = None
        for _ in range(50):
            result = await client.list_tools(cursor=cursor)
            tools.extend(result.tools)
            cursor = result.next_cursor
            if not cursor:
                break
        return tools

    async def stop(self) -> None:
        task = self._task
        if task is None:
            return
        self._stop.set()
        if not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=10)
            except (TimeoutError, asyncio.CancelledError):
                task.cancel()
                with contextlib.suppress(BaseException):
                    await task
            except Exception:
                pass
        self._task = None
        if self.status != "error":
            self.status = "closed"

    @property
    def is_connected(self) -> bool:
        return self.status == "connected" and self._client is not None

    async def call_tool(self, tool_name: str, arguments: dict[str, Any], timeout: float | None = None) -> Any:
        if not self.is_connected:
            raise RuntimeError(f"MCP server '{self.name}' is not connected ({self.status}: {self.error or ''})")
        return await self._client.call_tool(tool_name, arguments, read_timeout_seconds=timeout)

    def info(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "error": self.error,
            "transport": self.config.transport,
            "server_name": self.server_name,
            "connected_at": self.connected_at,
            "tool_count": len(self.tools),
            "tools": [t.name for t in self.tools],
        }


class McpHub:
    """Pool of MCP connections shared by every MCP-backed plugin, keyed by `plugin:server`."""

    def __init__(self, log_dir: str | Path | None = None) -> None:
        self.log_dir = Path(log_dir) if log_dir else None
        self._conns: dict[str, McpConnection] = {}
        self._targets: dict[str, Any] = {}
        self._locks: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = {}

    def register_target(self, key: str, target: Any) -> None:
        """Bind a key to a pre-built transport or in-process server (embedding / tests)."""
        self._targets[key] = target

    def _lock(self, key: str) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        entry = self._locks.get(key)
        if entry is None or entry[0] is not loop:
            entry = (loop, asyncio.Lock())
            self._locks[key] = entry
        return entry[1]

    def get(self, key: str) -> McpConnection | None:
        return self._conns.get(key)

    async def ensure(self, key: str, config: McpServerConfig) -> McpConnection:
        """Return a live connection, (re)connecting when missing, failed, stale or reconfigured."""
        loop = asyncio.get_running_loop()
        async with self._lock(key):
            conn = self._conns.get(key)
            if conn is not None and (
                conn.fingerprint != config.connection_fingerprint()
                or conn.loop is not loop
                or not conn.is_connected
            ):
                if conn.loop is loop:
                    await conn.stop()
                conn = None
            if conn is None:
                conn = McpConnection(key, config, target=self._targets.get(key), log_dir=self.log_dir)
                self._conns[key] = conn
                await conn.start()
            else:
                conn.config = config
            return conn

    async def stop(self, key: str) -> None:
        conn = self._conns.pop(key, None)
        if conn is not None and conn.loop is asyncio.get_running_loop():
            await conn.stop()

    async def stop_prefix(self, prefix: str) -> None:
        for key in [k for k in self._conns if k.startswith(prefix)]:
            await self.stop(key)

    async def stop_all(self) -> None:
        for key in list(self._conns):
            await self.stop(key)

    async def probe(self, config: McpServerConfig, key: str = "probe") -> dict[str, Any]:
        """Open a throwaway connection to validate a config and list its tools."""
        conn = McpConnection(f"probe:{key}", config, target=self._targets.get(key), log_dir=self.log_dir)
        await conn.start()
        try:
            info = conn.info()
            info["tool_details"] = [
                {"name": t.name, "description": (t.description or "")[:200]} for t in conn.tools
            ]
            return info
        finally:
            await conn.stop()

    def status(self) -> dict[str, dict[str, Any]]:
        return {k: c.info() for k, c in self._conns.items()}
