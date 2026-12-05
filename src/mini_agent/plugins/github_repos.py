from __future__ import annotations

from ..tools.files import atomic_output, atomic_write_text

import asyncio
import io
import json
import os
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, Field

from ..tools.base import Tool, tool
from ..types import utc_now_iso
from .base import AssembleRequest, PluginContext, PluginHealth, PluginPermissions, safe_resolve_path
from .mcp_plugin import McpBackedPlugin
from ..mcp.config import McpServerConfig

DEFAULT_GITHUB_CLIENT_ID = os.environ.get("MINI_AGENT_GITHUB_CLIENT_ID", "").strip()
_IGNORED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    "dist",
    "build",
}


class RepoEntry(BaseModel):
    """Metadata for a local or GitHub-cloned repository inside RepoManager."""

    repo_id: str
    name: str
    full_name: str
    source: str = "github"  # "github" | "local"
    local_path: str
    branch: str = "main"
    commit_sha: str = ""
    sync_engine: str = "github_zipball"  # "git" | "github_zipball" | "local"
    updated_at: str = Field(default_factory=utc_now_iso)


class GitHubAuthManager:
    """Manages GitHub OAuth Device Flow & PAT credentials locally (isolated per user machine)."""

    def __init__(
        self,
        auth_file: Path,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.auth_file = Path(auth_file)
        self._transport = transport
        self._data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.auth_file.exists():
            return {}
        try:
            return json.loads(self.auth_file.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save(self) -> None:
        self.auth_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.auth_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.auth_file)

    @property
    def access_token(self) -> str:
        return str(self._data.get("access_token") or "")

    def status(self) -> dict[str, Any]:
        return {
            "logged_in": bool(self.access_token),
            "username": self._data.get("username") or "",
            "avatar_url": self._data.get("avatar_url") or "",
            "auth_method": self._data.get("auth_method") or "",
            "scope": self._data.get("scope") or "",
            "client_id": self._data.get("client_id") or DEFAULT_GITHUB_CLIENT_ID,
        }

    def logout(self) -> None:
        cid = self._data.get("client_id") or ""
        self._data = {"client_id": cid} if cid else {}
        self._save()

    async def start_device_flow(
        self,
        client_id: str,
        scope: str = "repo read:user",
    ) -> dict[str, Any]:
        cid = (client_id or DEFAULT_GITHUB_CLIENT_ID).strip()
        if not cid:
            raise ValueError(
                "GitHub OAuth Client ID is required for Device Flow. "
                "Create an OAuth App in GitHub Developer Settings with 'Enable Device Flow' checked."
            )
        self._data["client_id"] = cid
        self._save()

        async with httpx.AsyncClient(timeout=20.0, transport=self._transport) as client:
            resp = await client.post(
                "https://github.com/login/device/code",
                data={"client_id": cid, "scope": scope},
                headers={"Accept": "application/json"},
            )
            resp.raise_for_status()
            data = resp.json()
            if "error" in data:
                raise RuntimeError(data.get("error_description") or data["error"])
            return data

    async def poll_device_flow(self, client_id: str, device_code: str) -> dict[str, Any]:
        cid = (client_id or self._data.get("client_id") or DEFAULT_GITHUB_CLIENT_ID).strip()
        async with httpx.AsyncClient(timeout=20.0, transport=self._transport) as client:
            resp = await client.post(
                "https://github.com/login/oauth/access_token",
                data={
                    "client_id": cid,
                    "device_code": device_code,
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                },
                headers={"Accept": "application/json"},
            )
            resp.raise_for_status()
            data = resp.json()

            if "access_token" in data:
                token = data["access_token"]
                user = await self._fetch_user(client, token)
                self._data = {
                    "client_id": cid,
                    "access_token": token,
                    "scope": data.get("scope") or "",
                    "auth_method": "device_flow",
                    "username": user.get("login") or "",
                    "avatar_url": user.get("avatar_url") or "",
                }
                self._save()
                return {"status": "authorized", **self.status()}

            err = data.get("error") or "authorization_pending"
            return {"status": err, "error_description": data.get("error_description") or ""}

    async def set_pat(self, token: str) -> dict[str, Any]:
        clean = token.strip()
        if not clean:
            raise ValueError("Token cannot be empty")
        username = ""
        avatar_url = ""
        try:
            async with httpx.AsyncClient(timeout=15.0, transport=self._transport) as client:
                user = await self._fetch_user(client, clean)
                username = user.get("login") or ""
                avatar_url = user.get("avatar_url") or ""
        except Exception:
            username = "pat_user"

        self._data.update(
            {
                "access_token": clean,
                "auth_method": "pat",
                "username": username,
                "avatar_url": avatar_url,
            }
        )
        self._save()
        return self.status()

    async def _fetch_user(self, client: httpx.AsyncClient, token: str) -> dict[str, Any]:
        r = await client.get(
            "https://api.github.com/user",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
        )
        r.raise_for_status()
        return r.json()

    async def list_remote_repos(self, query: str = "", per_page: int = 40) -> list[dict[str, Any]]:
        if not self.access_token:
            return []
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/vnd.github+json",
        }
        async with httpx.AsyncClient(timeout=20.0, transport=self._transport) as client:
            if query.strip():
                username = self._data.get("username") or ""
                q = f"{query.strip()} user:{username}" if username else query.strip()
                r = await client.get(
                    "https://api.github.com/search/repositories",
                    params={"q": q, "per_page": per_page},
                    headers=headers,
                )
                r.raise_for_status()
                items = r.json().get("items") or []
            else:
                r = await client.get(
                    "https://api.github.com/user/repos",
                    params={"sort": "updated", "per_page": per_page},
                    headers=headers,
                )
                r.raise_for_status()
                items = r.json()
        return [
            {
                "full_name": repo.get("full_name"),
                "name": repo.get("name"),
                "private": bool(repo.get("private")),
                "default_branch": repo.get("default_branch") or "main",
                "description": repo.get("description") or "",
                "language": repo.get("language") or "",
                "updated_at": repo.get("updated_at") or "",
            }
            for repo in items
        ]

    async def list_repo_branches(self, full_name: str, per_page: int = 50) -> list[str]:
        """List branch names for a GitHub repository."""
        headers = {"Accept": "application/vnd.github+json"}
        if self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"
        async with httpx.AsyncClient(timeout=15.0, transport=self._transport) as client:
            resp = await client.get(
                f"https://api.github.com/repos/{full_name}/branches",
                params={"per_page": per_page},
                headers=headers,
            )
            resp.raise_for_status()
            return [str(b.get("name")) for b in resp.json() if b.get("name")]


def _parse_github_ref(repo_ref: str) -> tuple[str, str]:
    cleaned = repo_ref.strip().removesuffix(".git").rstrip("/")
    m = re.match(r"^https?://github\.com/([^/]+)/([^/]+)$", cleaned, re.IGNORECASE)
    if m:
        return m.group(1), m.group(2)
    m2 = re.match(r"^([^/\s]+)/([^/\s]+)$", cleaned)
    if m2:
        return m2.group(1), m2.group(2)
    raise ValueError(f"Invalid GitHub repository reference: {repo_ref!r}. Use 'owner/repo' or GitHub URL.")


class RepoManager:
    """Dual-engine (git or pure-Python GitHub zipball) multi-repository manager."""

    def __init__(
        self,
        repos_dir: Path,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.repos_dir = Path(repos_dir)
        self._transport = transport
        self.index_path = self.repos_dir / ".repos_index.json"

    def _load_index(self) -> dict[str, RepoEntry]:
        if not self.index_path.exists():
            return {}
        try:
            raw = json.loads(self.index_path.read_text(encoding="utf-8"))
            return {k: RepoEntry.model_validate(v) for k, v in raw.items()}
        except Exception:
            return {}

    def _save_index(self, index: dict[str, RepoEntry]) -> None:
        self.repos_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.index_path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps({k: v.model_dump() for k, v in index.items()}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(tmp, self.index_path)

    def list_repos(self) -> list[RepoEntry]:
        idx = self._load_index()
        return sorted(idx.values(), key=lambda r: r.updated_at, reverse=True)

    def get_repo(self, repo_id: str) -> RepoEntry | None:
        return self._load_index().get(repo_id)

    def delete_repo(self, repo_id: str) -> bool:
        idx = self._load_index()
        entry = idx.pop(repo_id, None)
        if entry is None:
            return False
        self._save_index(idx)
        target = Path(entry.local_path)
        if entry.source == "github" and target.exists() and self.repos_dir.resolve() in target.resolve().parents:
            shutil.rmtree(target, ignore_errors=True)
        return True

    def register_local_repo(self, local_path: str, alias: str | None = None) -> RepoEntry:
        path = Path(local_path).resolve()
        if not path.exists() or not path.is_dir():
            raise FileNotFoundError(f"Local directory does not exist: {local_path}")
        repo_id = re.sub(r"[^a-zA-Z0-9._-]", "_", alias or path.name) or "local_repo"
        entry = RepoEntry(
            repo_id=repo_id,
            name=alias or path.name,
            full_name=f"local/{alias or path.name}",
            source="local",
            local_path=str(path),
            branch="local",
            sync_engine="local",
            updated_at=utc_now_iso(),
        )
        idx = self._load_index()
        idx[repo_id] = entry
        self._save_index(idx)
        return entry

    async def pull_github_repo(
        self,
        repo_ref: str,
        branch: str | None = None,
        token: str = "",
        prefer_git: bool = True,
    ) -> RepoEntry:
        owner, repo = _parse_github_ref(repo_ref)
        full_name = f"{owner}/{repo}"
        repo_id = f"{owner}__{repo}"
        target_dir = (self.repos_dir / repo_id).resolve()
        self.repos_dir.mkdir(parents=True, exist_ok=True)

        git_bin = shutil.which("git") if prefer_git else None
        if git_bin and self._transport is None:
            return await asyncio.to_thread(
                self._pull_with_git,
                git_bin,
                owner,
                repo,
                repo_id,
                full_name,
                target_dir,
                branch,
                token,
            )

        return await self._pull_with_zipball(
            owner=owner,
            repo=repo,
            repo_id=repo_id,
            full_name=full_name,
            target_dir=target_dir,
            branch=branch,
            token=token,
        )

    def _pull_with_git(
        self,
        git_bin: str,
        owner: str,
        repo: str,
        repo_id: str,
        full_name: str,
        target_dir: Path,
        branch: str | None,
        token: str,
    ) -> RepoEntry:
        clone_url = (
            f"https://x-access-token:{token}@github.com/{full_name}.git"
            if token
            else f"https://github.com/{full_name}.git"
        )
        if (target_dir / ".git").exists():
            if branch:
                subprocess.run(
                    [git_bin, "-C", str(target_dir), "fetch", "--depth", "1", "origin", branch],
                    check=True,
                    capture_output=True,
                )
                subprocess.run(
                    [git_bin, "-C", str(target_dir), "checkout", "-B", branch, "FETCH_HEAD"],
                    check=True,
                    capture_output=True,
                )
            else:
                subprocess.run([git_bin, "-C", str(target_dir), "pull", "--ff-only"], check=True, capture_output=True)
        else:
            if target_dir.exists():
                shutil.rmtree(target_dir, ignore_errors=True)
            cmd = [git_bin, "clone", "--depth", "1"]
            if branch:
                cmd.extend(["--branch", branch])
            cmd.extend([clone_url, str(target_dir)])
            subprocess.run(cmd, check=True, capture_output=True)

        sha_out = subprocess.run(
            [git_bin, "-C", str(target_dir), "rev-parse", "--short", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        br_out = subprocess.run(
            [git_bin, "-C", str(target_dir), "rev-parse", "--abbrev-ref", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

        entry = RepoEntry(
            repo_id=repo_id,
            name=repo,
            full_name=full_name,
            source="github",
            local_path=str(target_dir),
            branch=branch or br_out or "main",
            commit_sha=sha_out,
            sync_engine="git",
            updated_at=utc_now_iso(),
        )
        idx = self._load_index()
        idx[repo_id] = entry
        self._save_index(idx)
        return entry

    async def _pull_with_zipball(
        self,
        owner: str,
        repo: str,
        repo_id: str,
        full_name: str,
        target_dir: Path,
        branch: str | None,
        token: str,
    ) -> RepoEntry:
        headers = {"Accept": "application/vnd.github+json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"

        async with httpx.AsyncClient(
            timeout=60.0,
            follow_redirects=True,
            transport=self._transport,
        ) as client:
            meta_resp = await client.get(
                f"https://api.github.com/repos/{full_name}",
                headers=headers,
            )
            meta_resp.raise_for_status()
            meta = meta_resp.json()
            use_branch = branch or meta.get("default_branch") or "main"

            commit_sha = ""
            try:
                br_resp = await client.get(
                    f"https://api.github.com/repos/{full_name}/branches/{use_branch}",
                    headers=headers,
                )
                if br_resp.status_code == 200:
                    commit_sha = (br_resp.json().get("commit") or {}).get("sha", "")[:10]
            except Exception:
                commit_sha = ""

            zip_resp = await client.get(
                f"https://api.github.com/repos/{full_name}/zipball/{use_branch}",
                headers=headers,
            )
            zip_resp.raise_for_status()
            zip_bytes = zip_resp.content

        if target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)
        target_dir.mkdir(parents=True, exist_ok=True)

        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                parts = Path(info.filename).parts
                # Strip single top-level wrapper folder added by GitHub zipball
                rel_parts = parts[1:] if len(parts) > 1 else parts
                if not rel_parts:
                    continue
                dest = safe_resolve_path(target_dir, "/".join(rel_parts))
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, dest.open("wb") as dst:
                    shutil.copyfileobj(src, dst)

        entry = RepoEntry(
            repo_id=repo_id,
            name=repo,
            full_name=full_name,
            source="github",
            local_path=str(target_dir),
            branch=use_branch,
            commit_sha=commit_sha,
            sync_engine="github_zipball",
            updated_at=utc_now_iso(),
        )
        idx = self._load_index()
        idx[repo_id] = entry
        self._save_index(idx)
        return entry


class GitHubPluginConfig(BaseModel):
    mcp_enabled: bool = Field(default=False, title="连接 GitHub MCP")
    mcp_url: str = Field(default="https://api.githubcopilot.com/mcp/", title="MCP 服务地址")
    mcp_token: str = Field(default="", title="MCP Personal Access Token", description="支持 ${GITHUB_MCP_TOKEN} 环境变量；独立于下方仓库下载授权。", json_schema_extra={"format": "password"})
    mcp_readonly: bool = Field(default=True, title="MCP 只读模式", description="关闭后，写入工具仍遵循全局审批策略。")


class GitHubWorkspacePlugin(McpBackedPlugin):
    """Cross-repository unified code reading + GitHub metadata tools without repository isolation."""

    id = "github"
    name = "GitHub 与代码仓库"
    description = "通过 MCP 访问 GitHub；统一管理仓库下载授权、本地导入和多仓库代码阅读。"
    category = "code"
    config_model = GitHubPluginConfig

    def __init__(
        self,
        repo_manager: RepoManager,
        auth_manager: GitHubAuthManager | None = None,
        active_repo_ids: list[str] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__()
        self.config = GitHubPluginConfig()
        self.repo_manager = repo_manager
        self.auth_manager = auth_manager
        self.active_repo_ids = list(active_repo_ids) if active_repo_ids is not None else None
        self._transport = transport

    def apply_config(self, ctx: PluginContext) -> None:
        self.config = ctx.config if isinstance(ctx.config, GitHubPluginConfig) else GitHubPluginConfig()
        self._skipped = {}
        self._network_allowed = ctx.permissions.allow_network

    def server_configs(self) -> dict[str, McpServerConfig]:
        if not self.config.mcp_enabled:
            return {}
        if not self._network_allowed:
            self._skipped["github"] = "全局网络权限已关闭"
            return {}
        cfg = McpServerConfig(
            url=self.config.mcp_url,
            headers={"Authorization": f"Bearer {self.config.mcp_token}",
                     **({"X-MCP-Readonly": "true"} if self.config.mcp_readonly else {})},
            readonly=self.config.mcp_readonly,
        )
        if not cfg.expanded().headers["Authorization"].removeprefix("Bearer ").strip():
            self._skipped["github"] = "请配置 MCP Token 或对应环境变量"
            return {}
        return {"github": cfg}

    def tool_prefix(self, server: str) -> str:
        return "github_mcp__"

    def health(self) -> PluginHealth:
        if not self.config.mcp_enabled:
            return PluginHealth(message="本地仓库可用 · MCP 未连接")
        return super().health()

    def for_request(self, request: AssembleRequest) -> GitHubWorkspacePlugin:
        bound = GitHubWorkspacePlugin(
            repo_manager=RepoManager(request.permissions.repos_dir, transport=self.repo_manager._transport),
            auth_manager=self.auth_manager,
            active_repo_ids=request.active_repos,
            transport=self._transport,
        )
        bound.config = self.config
        bound._hub = self._hub
        bound._servers = self._servers
        bound._skipped = self._skipped
        return bound

    def _selected_repos(self, filter_ids: list[str] | None = None) -> list[RepoEntry]:
        all_repos = self.repo_manager.list_repos()
        if filter_ids:
            wanted = set(filter_ids)
            return [r for r in all_repos if r.repo_id in wanted or r.name in wanted or r.full_name in wanted]
        if self.active_repo_ids is not None:
            if not self.active_repo_ids:
                return []
            active_set = set(self.active_repo_ids)
            return [r for r in all_repos if r.repo_id in active_set]
        return all_repos

    def get_tools(self, permissions: PluginPermissions) -> list[Tool]:
        # Sync repository tools run in cancellable subprocesses. Capture only
        # repository state, never the live MCP hub/event loop or its credentials.
        plugin = GitHubWorkspacePlugin(
            self.repo_manager, self.auth_manager, self.active_repo_ids, self._transport
        )

        @tool(
            name="list_workspace_repos",
            description="List all repositories currently mounted in the unified multi-repo workspace.", risk="read")
        def list_workspace_repos() -> list[dict[str, Any]]:
            return [r.model_dump() for r in plugin._selected_repos()]

        @tool(
            name="list_repo_tree",
            description="List files and folders across one or all mounted repositories.", risk="read")
        def list_repo_tree(
            repo: str | None = None,
            path: str = "",
            max_depth: int = 3,
        ) -> dict[str, Any]:
            targets = plugin._selected_repos([repo] if repo else None)
            out: dict[str, list[str]] = {}
            for entry in targets:
                root = Path(entry.local_path).resolve()
                start = safe_resolve_path(root, path) if path else root
                items: list[str] = []
                if start.exists() and start.is_dir():
                    for cur, dirs, files in os.walk(start):
                        dirs[:] = sorted(d for d in dirs if d not in _IGNORED_DIRS)
                        rel_dir = Path(cur).relative_to(root)
                        depth = 0 if str(rel_dir) == "." else len(rel_dir.parts)
                        if depth >= max_depth:
                            dirs[:] = []
                            continue
                        for fn in sorted(files):
                            rel_file = (rel_dir / fn).as_posix() if str(rel_dir) != "." else fn
                            items.append(rel_file)
                            if len(items) >= 200:
                                break
                        if len(items) >= 200:
                            break
                out[entry.repo_id] = items
            return out

        @tool(
            name="search_code",
            description="Search for a text or regex pattern across ALL currently mounted repositories simultaneously (no isolation).", risk="read")
        def search_code(
            query: str,
            repos: list[str] | None = None,
            file_ext: str | None = None,
            max_results: int = 40,
        ) -> dict[str, Any]:
            targets = plugin._selected_repos(repos)
            matches: list[dict[str, Any]] = []
            q_low = query.lower()
            ext_norm = file_ext.lower() if file_ext else None

            for entry in targets:
                root = Path(entry.local_path).resolve()
                if not root.exists():
                    continue
                for cur, dirs, files in os.walk(root):
                    dirs[:] = sorted(d for d in dirs if d not in _IGNORED_DIRS)
                    for fn in sorted(files):
                        if ext_norm and not fn.lower().endswith(ext_norm):
                            continue
                        fpath = Path(cur) / fn
                        try:
                            if fpath.stat().st_size > 512_000:
                                continue
                            text = fpath.read_text(encoding="utf-8", errors="ignore")
                        except Exception:
                            continue
                        for line_no, line in enumerate(text.splitlines(), start=1):
                            if q_low in line.lower():
                                matches.append(
                                    {
                                        "repo": entry.repo_id,
                                        "path": fpath.relative_to(root).as_posix(),
                                        "line": line_no,
                                        "text": line.strip()[:220],
                                    }
                                )
                                if len(matches) >= max_results:
                                    return {"query": query, "searched_repos": [r.repo_id for r in targets], "matches": matches}
            return {"query": query, "searched_repos": [r.repo_id for r in targets], "matches": matches}

        @tool(
            name="read_repo_file",
            description="Read a line range from a file inside any mounted repository.", risk="read")
        def read_repo_file(
            repo: str,
            path: str,
            start_line: int = 1,
            end_line: int = 200,
        ) -> dict[str, Any]:
            targets = plugin._selected_repos([repo])
            if not targets:
                raise ValueError(f"Repository '{repo}' is not mounted in active workspace.")
            entry = targets[0]
            root = Path(entry.local_path).resolve()
            fpath = safe_resolve_path(root, path)
            if not fpath.exists() or not fpath.is_file():
                raise FileNotFoundError(f"File '{path}' not found in repository '{entry.repo_id}'.")
            lines = fpath.read_text(encoding="utf-8", errors="ignore").splitlines()
            s = max(1, start_line)
            e = min(len(lines), max(s, end_line))
            numbered = [f"{i}: {lines[i - 1]}" for i in range(s, e + 1)]
            return {
                "repo": entry.repo_id,
                "path": path,
                "total_lines": len(lines),
                "content": "\n".join(numbered),
            }

        tools = [list_workspace_repos, list_repo_tree, search_code, read_repo_file]

        if permissions.file_access != "readonly":

            @tool(
                name="write_repo_file",
                description="Write or create a source file inside a mounted repository (supports cross-repo unified coding).", risk="write")
            def write_repo_file(
                repo: str,
                path: str,
                content: str,
            ) -> dict[str, Any]:
                targets = plugin._selected_repos([repo])
                if not targets:
                    raise ValueError(f"Repository '{repo}' is not mounted in active workspace.")
                entry = targets[0]
                root = Path(entry.local_path).resolve()
                fpath = safe_resolve_path(root, path)
                fpath.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_text(fpath, content)
                return {
                    "repo": entry.repo_id,
                    "path": path,
                    "bytes_written": len(content.encode("utf-8")),
                }

            @tool(
                name="edit_repo_file",
                description="Replace an exact target snippet inside a mounted repository file.", risk="write")
            def edit_repo_file(
                repo: str,
                path: str,
                target: str,
                replacement: str,
            ) -> dict[str, Any]:
                targets = plugin._selected_repos([repo])
                if not targets:
                    raise ValueError(f"Repository '{repo}' is not mounted in active workspace.")
                entry = targets[0]
                root = Path(entry.local_path).resolve()
                fpath = safe_resolve_path(root, path)
                if not fpath.exists() or not fpath.is_file():
                    raise FileNotFoundError(f"File '{path}' not found in repository '{entry.repo_id}'.")
                raw_text = fpath.read_text(encoding="utf-8")
                occurrences = raw_text.count(target)
                if occurrences == 0:
                    raise ValueError(f"Target snippet not found in '{entry.repo_id}/{path}'.")
                updated = raw_text.replace(target, replacement)
                atomic_write_text(fpath, updated)
                return {
                    "repo": entry.repo_id,
                    "path": path,
                    "replacements": occurrences,
                }

            tools.extend([write_repo_file, edit_repo_file])

        if permissions.allow_network:

            @tool(
                name="github_repo_info",
                description="Fetch live repository metadata (stars, default branch, description) from GitHub API.", risk="read")
            async def github_repo_info(full_name: str) -> dict[str, Any]:
                headers = {"Accept": "application/vnd.github+json"}
                if plugin.auth_manager and plugin.auth_manager.access_token:
                    headers["Authorization"] = f"Bearer {plugin.auth_manager.access_token}"
                async with httpx.AsyncClient(timeout=15.0, transport=plugin._transport) as client:
                    resp = await client.get(f"https://api.github.com/repos/{full_name}", headers=headers)
                    resp.raise_for_status()
                    d = resp.json()
                    return {
                        "full_name": d.get("full_name"),
                        "description": d.get("description"),
                        "default_branch": d.get("default_branch"),
                        "stars": d.get("stargazers_count"),
                        "language": d.get("language"),
                        "private": d.get("private"),
                    }

            tools.append(github_repo_info)

        return tools + super().get_tools(permissions)
