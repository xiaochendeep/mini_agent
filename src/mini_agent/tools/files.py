"""Keep an existing file intact until its replacement is complete."""
import contextlib
import os
from pathlib import Path
import tempfile


@contextlib.contextmanager
def atomic_output(target: Path):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{target.stem}-", suffix=target.suffix, dir=target.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        yield temporary
        if target.exists():
            os.chmod(temporary, target.stat().st_mode)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def atomic_write_text(target, content):
    with atomic_output(Path(target)) as temporary:
        temporary.write_text(content, encoding="utf-8")
