from __future__ import annotations

import sys

import pytest

from mini_agent import PluginPermissions, WorkspacePlugin


def _tools(tmp_path, **perm_overrides):
    perms = PluginPermissions(workspace_root=tmp_path, **perm_overrides)
    return {t.name: t for t in WorkspacePlugin().get_tools(perms)}


async def test_read_search_and_edit_inside_workspace(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("def main():\n    return 'hello'\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "dep.py").write_text("def main(): pass\n", encoding="utf-8")
    tools = _tools(tmp_path)

    listing = await tools["list_dir"].invoke({})
    assert {e["name"] for e in listing["entries"]} == {"src", "node_modules"}

    content = await tools["read_file"].invoke({"path": "src/app.py", "start_line": 2})
    assert content["content"] == "2|    return 'hello'"

    found = await tools["glob_files"].invoke({"pattern": "**/*.py"})
    assert found["matches"] == ["src/app.py"]

    hits = await tools["grep"].invoke({"pattern": r"def \w+"})
    assert [h["file"] for h in hits["matches"]] == ["src/app.py"]

    await tools["edit_file"].invoke({"path": "src/app.py", "old_text": "'hello'", "new_text": "'world'"})
    assert "'world'" in (tmp_path / "src" / "app.py").read_text(encoding="utf-8")

    await tools["write_file"].invoke({"path": "notes/todo.md", "content": "- ship"})
    assert (tmp_path / "notes" / "todo.md").read_text(encoding="utf-8") == "- ship"

    assert tools["write_file"].risk == "write"
    assert tools["read_file"].risk == "read"


async def test_path_traversal_and_ambiguous_edit_are_rejected(tmp_path):
    (tmp_path / "a.txt").write_text("x x", encoding="utf-8")
    tools = _tools(tmp_path)
    with pytest.raises(ValueError, match="outside allowed root"):
        await tools["read_file"].invoke({"path": "../secret.txt"})
    with pytest.raises(ValueError, match="occurs 2 times"):
        await tools["edit_file"].invoke({"path": "a.txt", "old_text": "x", "new_text": "y"})


def test_permissions_gate_write_and_shell_tools(tmp_path):
    readonly = _tools(tmp_path, file_access="readonly")
    assert set(readonly) == {"list_dir", "read_file", "glob_files", "grep"}
    assert "run_shell" not in _tools(tmp_path)
    assert _tools(tmp_path, allow_code_exec=True)["run_shell"].risk == "destructive"


async def test_run_shell_executes_in_workspace(tmp_path):
    tools = _tools(tmp_path, allow_code_exec=True)
    out = await tools["run_shell"].invoke({"command": f'"{sys.executable}" -c "print(40 + 2)"'})
    assert out["exit_code"] == 0
    assert out["stdout"].strip() == "42"
    with pytest.raises(ValueError):
        await tools["run_shell"].invoke({"command": "echo hi", "cwd": ".."})
