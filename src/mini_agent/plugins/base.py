from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from ..tools.base import Tool


class PluginPermissions(BaseModel):
    """Unified permission & directory boundary passed to all plugins."""

    file_access: Literal["readonly", "workspace_rw", "ask"] = "workspace_rw"
    allow_code_exec: bool = False
    allow_network: bool = True
    workspace_root: Path = Path(".")
    exports_dir: Path = Path("./exports")
    repos_dir: Path = Path("./repos")


def safe_resolve_path(base_dir: Path, user_path: str, allow_absolute_inside: bool = False) -> Path:
    """Resolve user_path strictly inside base_dir (prevents directory traversal)."""
    root = base_dir.resolve()
    raw = Path(user_path)
    if raw.is_absolute():
        candidate = raw.resolve()
    else:
        candidate = (root / raw).resolve()

    if candidate == root or root in candidate.parents:
        return candidate

    if allow_absolute_inside:
        return candidate

    raise ValueError(f"Access denied: path '{user_path}' is outside allowed root '{root}'.")


def safe_export_filename(filename: str, default_ext: str) -> str:
    """Sanitize a generated export filename."""
    clean = Path(filename.strip()).name
    if not clean:
        clean = f"output{default_ext}"
    if not clean.lower().endswith(default_ext.lower()):
        clean = f"{clean}{default_ext}"
    return clean


class Plugin(ABC):
    """Base interface for toggleable mini_agent capability plugins."""

    id: str
    name: str
    description: str
    category: str = "general"

    @abstractmethod
    def get_tools(self, permissions: PluginPermissions) -> list[Tool]:
        """Return tools exposed by this plugin under the active permission policy."""
