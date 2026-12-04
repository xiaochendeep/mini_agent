"""Cancellation owns the whole local process group, including spawned shell children."""
import asyncio
import os
import signal
import sys

import cloudpickle


async def invoke_sync(func, *args, **kwargs):
    payload = cloudpickle.dumps((func, args, kwargs))
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "mini_agent.tools.worker",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, start_new_session=(os.name == "posix"),
        env={**os.environ, "PYTHONPATH": os.pathsep.join(os.path.abspath(p) for p in sys.path if p)},
    )
    communication = asyncio.create_task(proc.communicate(payload))
    try:
        stdout, stderr = await asyncio.shield(communication)
        if proc.returncode:
            raise RuntimeError(f"Tool worker exited ({proc.returncode}): {stderr.decode(errors='replace')[-2000:]}")
        ok, value = cloudpickle.loads(stdout)
        if not ok:
            raise value
        return value
    finally:
        # Also reap detached-from-shell (but not daemonized) descendants on normal completion.
        try:
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL)
            elif proc.returncode is None:
                proc.kill()
        except ProcessLookupError:
            pass
        await asyncio.shield(communication)
