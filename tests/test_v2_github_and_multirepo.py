from __future__ import annotations

import io
import zipfile

import httpx
import pytest

from mini_agent import (
    GitHubAuthManager,
    GitHubWorkspacePlugin,
    PluginPermissions,
    RepoManager,
)


def _make_zip_bytes(files: dict[str, str], root_prefix: str = "octocat-demo-abc1234") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for rel, content in files.items():
            zf.writestr(f"{root_prefix}/{rel}", content)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_github_device_flow_and_zipball_multirepo_search(tmp_path):
    poll_count = 0

    def gh_handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_count
        url = str(request.url)
        if url == "https://github.com/login/device/code":
            return httpx.Response(
                200,
                json={
                    "device_code": "dev_code_123",
                    "user_code": "ABCD-1234",
                    "verification_uri": "https://github.com/login/device",
                    "expires_in": 900,
                    "interval": 5,
                },
            )
        if url == "https://github.com/login/oauth/access_token":
            poll_count += 1
            if poll_count == 1:
                return httpx.Response(200, json={"error": "authorization_pending"})
            return httpx.Response(200, json={"access_token": "gho_mock_token", "scope": "repo read:user"})
        if url == "https://api.github.com/user":
            return httpx.Response(200, json={"login": "alice_dev", "avatar_url": "https://example.com/a.png"})
        if url.startswith("https://api.github.com/user/repos"):
            return httpx.Response(
                200,
                json=[{"full_name": "alice_dev/backend-api", "name": "backend-api", "private": True, "default_branch": "main"}],
            )
        if url == "https://api.github.com/repos/alice_dev/backend-api":
            return httpx.Response(200, json={"full_name": "alice_dev/backend-api", "default_branch": "main"})
        if url == "https://api.github.com/repos/alice_dev/backend-api/branches/main":
            return httpx.Response(200, json={"commit": {"sha": "deadbeef123456"}})
        if url.startswith("https://api.github.com/repos/alice_dev/backend-api/branches"):
            return httpx.Response(200, json=[{"name": "main"}, {"name": "feat/v2"}])
        if url == "https://api.github.com/repos/alice_dev/backend-api/zipball/main":
            return httpx.Response(
                200,
                content=_make_zip_bytes(
                    {
                        "app/auth.py": "def verify_login(token: str) -> bool:\n    return token.startswith('ok_')\n",
                        "README.md": "# Backend API\n",
                    }
                ),
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(gh_handler)
    auth = GitHubAuthManager(tmp_path / "github_auth.json", transport=transport)

    flow = await auth.start_device_flow(client_id="Iv1_test_client")
    assert flow["user_code"] == "ABCD-1234"

    p1 = await auth.poll_device_flow("Iv1_test_client", "dev_code_123")
    assert p1["status"] == "authorization_pending"

    p2 = await auth.poll_device_flow("Iv1_test_client", "dev_code_123")
    assert p2["status"] == "authorized"
    assert p2["username"] == "alice_dev"

    remote = await auth.list_remote_repos()
    assert len(remote) == 1 and remote[0]["private"] is True

    # Pull GitHub repo via pure-Python zipball fallback AND register a second local frontend repo
    repo_mgr = RepoManager(tmp_path / "repos", transport=transport)
    gh_entry = await repo_mgr.pull_github_repo("alice_dev/backend-api", token=auth.access_token, prefer_git=False)
    assert gh_entry.sync_engine == "github_zipball"
    assert gh_entry.commit_sha == "deadbeef12"

    fe_dir = tmp_path / "frontend_local"
    fe_dir.mkdir()
    (fe_dir / "login.ts").write_text("export async function callLogin() { return verify_login('ok_1'); }\n", encoding="utf-8")
    fe_entry = repo_mgr.register_local_repo(str(fe_dir), alias="frontend-web")

    # Mount BOTH repositories simultaneously -> zero-isolation cross-repo search & read!
    plugin = GitHubWorkspacePlugin(
        repo_manager=repo_mgr,
        auth_manager=auth,
        active_repo_ids=[gh_entry.repo_id, fe_entry.repo_id],
        transport=transport,
    )
    perms = PluginPermissions(workspace_root=tmp_path, exports_dir=tmp_path / "exports", repos_dir=tmp_path / "repos")
    tools = {t.name: t for t in plugin.get_tools(perms)}

    search_res = await tools["search_code"].invoke({"query": "verify_login"})
    matched_repos = {m["repo"] for m in search_res["matches"]}
    assert matched_repos == {gh_entry.repo_id, fe_entry.repo_id}

    file_res = await tools["read_repo_file"].invoke({"repo": gh_entry.repo_id, "path": "app/auth.py"})
    assert "def verify_login" in file_res["content"]

    branches = await auth.list_repo_branches("alice_dev/backend-api")
    assert branches == ["main", "feat/v2"]

    # Cross-repo write & edit tools
    edit_res = await tools["edit_repo_file"].invoke(
        {"repo": fe_entry.repo_id, "path": "login.ts", "target": "ok_1", "replacement": "ok_2"}
    )
    assert edit_res["replacements"] == 1
    assert "ok_2" in (fe_dir / "login.ts").read_text(encoding="utf-8")

    write_res = await tools["write_repo_file"].invoke(
        {"repo": gh_entry.repo_id, "path": "app/new_mod.py", "content": "X = 1\n"}
    )
    assert write_res["bytes_written"] == 6

    # Readonly permission strips write/edit tools
    ro_perms = PluginPermissions(
        file_access="readonly",
        workspace_root=tmp_path,
        exports_dir=tmp_path / "exports",
        repos_dir=tmp_path / "repos",
    )
    ro_tools = {t.name: t for t in plugin.get_tools(ro_perms)}
    assert "write_repo_file" not in ro_tools
    assert "edit_repo_file" not in ro_tools
