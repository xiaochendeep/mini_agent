from __future__ import annotations

from ..tools.files import atomic_output, atomic_write_text

import os
import re
import subprocess
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from ..tools.base import Tool, tool
from .base import Plugin, PluginContext, PluginPermissions, safe_resolve_path

DEFAULT_IGNORED_DIRS = [".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache", "dist", "build"]


class WorkspaceConfig(BaseModel):
    root: str | None = Field(default=None, description="Override workspace root; defaults to the global workspace_root.")
    max_read_chars: int = Field(default=100_000, ge=1_000)
    max_results: int = Field(default=200, ge=1)
    shell_timeout: float = Field(default=60.0, gt=0)
    max_shell_output_chars: int = Field(default=20_000, ge=1_000)
    ignored_dirs: list[str] = Field(default_factory=lambda: list(DEFAULT_IGNORED_DIRS))


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...[truncated {len(text) - limit} chars]"


class WorkspacePlugin(Plugin):
    """General-purpose local workspace tools sandboxed to the workspace root."""

    id = "workspace"
    name = "本地工作区"
    description = "在工作区目录内浏览、读取、搜索、编辑文件；开启代码执行权限后可运行受控 Shell 命令。"
    category = "code"
    config_model = WorkspaceConfig

    def __init__(self) -> None:
        self.config = WorkspaceConfig()

    async def setup(self, ctx: PluginContext) -> None:
        if isinstance(ctx.config, WorkspaceConfig):
            self.config = ctx.config

    def _root(self, permissions: PluginPermissions) -> Path:
        return Path(self.config.root).expanduser() if self.config.root else Path(permissions.workspace_root)

    def system_prompt_fragment(self) -> str | None:
        return (
            "[Local Workspace]\n"
            "Use list_dir / glob_files / grep to locate files before reading them with read_file. "
            "Paths are relative to the workspace root; prefer edit_file for small targeted changes."
        )

    def get_tools(self, permissions: PluginPermissions) -> list[Tool]:
        cfg = self.config
        root = self._root(permissions)
        ignored = set(cfg.ignored_dirs)

        def _resolve(path: str) -> Path:
            return safe_resolve_path(root, path or ".")

        def _rel(p: Path) -> str:
            return p.resolve().relative_to(root.resolve()).as_posix() or "."

        def _walk_files(base: Path):
            for dirpath, dirnames, filenames in os.walk(base):
                dirnames[:] = [d for d in dirnames if d not in ignored]
                for fn in filenames:
                    yield Path(dirpath) / fn

        @tool(name="list_dir", description="List files and sub-directories of a workspace directory.", risk="read")
        def list_dir(path: str = ".", show_hidden: bool = False) -> dict[str, Any]:
            target = _resolve(path)
            if not target.is_dir():
                raise NotADirectoryError(f"Not a directory: {path}")
            entries = []
            for child in sorted(target.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower())):
                if not show_hidden and child.name.startswith("."):
                    continue
                entries.append(
                    {
                        "name": child.name,
                        "type": "dir" if child.is_dir() else "file",
                        "size": child.stat().st_size if child.is_file() else None,
                    }
                )
                if len(entries) >= cfg.max_results:
                    break
            return {"path": _rel(target), "entries": entries}

        @tool(name="read_file", description="Read a text file from the workspace, optionally a 1-based line range.", risk="read")
        def read_file(path: str, start_line: int = 1, end_line: int | None = None) -> dict[str, Any]:
            target = _resolve(path)
            if not target.is_file():
                raise FileNotFoundError(f"File not found: {path}")
            lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
            start = max(1, start_line)
            end = min(len(lines), end_line) if end_line else len(lines)
            body = "\n".join(f"{i}|{lines[i - 1]}" for i in range(start, end + 1))
            return {
                "path": _rel(target),
                "total_lines": len(lines),
                "start_line": start,
                "end_line": end,
                "content": _truncate(body, cfg.max_read_chars),
            }

        @tool(name="glob_files", description="Find workspace files matching a glob pattern such as '**/*.py'.", risk="read")
        def glob_files(pattern: str, path: str = ".") -> dict[str, Any]:
            base = _resolve(path)
            matches: list[str] = []
            for p in base.glob(pattern):
                if any(part in ignored for part in p.relative_to(base).parts):
                    continue
                if p.is_file():
                    matches.append(_rel(p))
                    if len(matches) >= cfg.max_results:
                        break
            return {"pattern": pattern, "matches": matches, "truncated": len(matches) >= cfg.max_results}

        @tool(name="grep", description="Search workspace files for a regular expression; returns file:line matches.", risk="read")
        def grep(
            pattern: str,
            path: str = ".",
            file_glob: str | None = None,
            ignore_case: bool = False,
        ) -> dict[str, Any]:
            base = _resolve(path)
            regex = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
            files = [base] if base.is_file() else _walk_files(base)
            hits: list[dict[str, Any]] = []
            for fp in files:
                if file_glob and not fp.match(file_glob):
                    continue
                try:
                    with fp.open("r", encoding="utf-8") as fh:
                        for lineno, line in enumerate(fh, 1):
                            if regex.search(line):
                                hits.append({"file": _rel(fp), "line": lineno, "text": line.rstrip()[:300]})
                                if len(hits) >= cfg.max_results:
                                    return {"matches": hits, "truncated": True}
                except (UnicodeDecodeError, OSError):
                    continue
            return {"matches": hits, "truncated": False}

        tools: list[Tool] = [list_dir, read_file, glob_files, grep]

        if permissions.file_access != "readonly":

            @tool(name="write_file", description="Create or overwrite a text file in the workspace.", risk="write")
            def write_file(path: str, content: str) -> dict[str, Any]:
                target = _resolve(path)
                target.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_text(target, content)
                return {"path": _rel(target), "bytes": len(content.encode("utf-8"))}

            @tool(
                name="edit_file",
                description="Replace an exact snippet in a workspace file. old_text must be unique unless replace_all is true.",
                risk="write",
            )
            def edit_file(path: str, old_text: str, new_text: str, replace_all: bool = False) -> dict[str, Any]:
                target = _resolve(path)
                if not target.is_file():
                    raise FileNotFoundError(f"File not found: {path}")
                text = target.read_text(encoding="utf-8")
                count = text.count(old_text)
                if count == 0:
                    raise ValueError("old_text not found in file")
                if count > 1 and not replace_all:
                    raise ValueError(f"old_text occurs {count} times; add context or set replace_all=true")
                updated = text.replace(old_text, new_text) if replace_all else text.replace(old_text, new_text, 1)
                atomic_write_text(target, updated)
                return {"path": _rel(target), "replacements": count if replace_all else 1}

            tools.extend([write_file, edit_file])

        if permissions.allow_code_exec:

            @tool(
                name="run_shell",
                description="Run a shell command inside the workspace (cwd must stay inside the root). Output is truncated.",
                timeout=cfg.shell_timeout + 5,
                risk="destructive",
            )
            def run_shell(command: str, cwd: str = ".") -> dict[str, Any]:
                workdir = _resolve(cwd)
                try:
                    proc = subprocess.run(
                        command,
                        shell=True,
                        cwd=str(workdir),
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=cfg.shell_timeout,
                    )
                except subprocess.TimeoutExpired:
                    return {"exit_code": None, "error": f"timed out after {cfg.shell_timeout:.0f}s"}
                return {
                    "exit_code": proc.returncode,
                    "stdout": _truncate(proc.stdout, cfg.max_shell_output_chars),
                    "stderr": _truncate(proc.stderr, cfg.max_shell_output_chars),
                }

            tools.append(run_shell)

        return tools
