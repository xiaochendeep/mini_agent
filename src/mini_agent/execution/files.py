"""Bounded regular-file snapshots. Never follow links or transport host credentials."""
from __future__ import annotations
import base64
import hashlib
import os
from pathlib import Path, PurePosixPath

MAX_BYTES = 64 * 1024 * 1024
MAX_FILES = 10000
EXCLUDED = {".git", "node_modules", ".venv", "__pycache__", ".ssh", ".aws", ".kube", ".config"}


def safe_name(name):
    p = PurePosixPath(name)
    if not name or p.is_absolute() or ".." in p.parts or "\\" in name or "\x00" in name:
        raise ValueError("Invalid workspace path")
    if any(x in EXCLUDED or x.startswith(".env") for x in p.parts):
        raise ValueError("Protected workspace path")
    return str(p)


def validate(files):
    if len(files) > MAX_FILES:
        raise ValueError("Workspace file count limit exceeded")
    size = 0
    for name, value in files.items():
        safe_name(name)
        if name.endswith('/') and value != '':raise ValueError('Invalid directory marker')
        size += len(base64.b64decode(value, validate=True))
        if size > MAX_BYTES:
            raise ValueError("Workspace snapshot exceeds 64 MiB transfer limit")
    return files


def snapshot(root: Path):
    result, size = {}, 0
    root.mkdir(parents=True, exist_ok=True)
    for current, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if d not in EXCLUDED and not d.startswith('.env') and not (Path(current)/d).is_symlink()]
        if not dirs and not names and Path(current) != root:
            result[Path(current).relative_to(root).as_posix()+'/']=''
        for name in names:
            p = Path(current)/name
            if p.is_symlink() or not p.is_file() or name.startswith('.env'):
                continue
            rel = p.relative_to(root).as_posix()
            safe_name(rel)
            size += p.stat().st_size
            if size > MAX_BYTES or len(result) >= MAX_FILES:
                raise ValueError("Workspace snapshot exceeds transfer quota")
            result[rel] = base64.b64encode(p.read_bytes()).decode()
    return result


def restore(root: Path, files):
    validate(files)
    root.mkdir(parents=True, exist_ok=True)
    # Clear links too: a previous command must not redirect writes outside root.
    import shutil
    for child in root.iterdir():
        if child.is_symlink() or not child.is_dir():
            child.unlink()
        else:
            shutil.rmtree(child)
    for name, raw in files.items():
        target = root / safe_name(name)
        if name.endswith('/'):
            target.mkdir(parents=True,exist_ok=True);continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(base64.b64decode(raw))


def fingerprint(files):
    import json
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
