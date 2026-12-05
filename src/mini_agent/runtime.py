"""Own task lifetimes independently of HTTP connections."""
from __future__ import annotations

import asyncio
import hashlib
import json

from .session.sqlite import SQLiteSessionStore, SessionConflict
from .types import new_id, utc_now_iso


class EventSink:
    def __init__(self, owner, task_id):
        self.owner, self.task_id = owner, task_id

    async def put(self, item):
        if item is None:
            return
        event, data = item["event"], item["data"]
        self.owner.store.append_event(self.task_id, event, data)
        if event == "approval_required":
            self.owner.store.task_status(self.task_id, "waiting_approval")
        elif event in {"tool_start", "tool_end", "step_start"}:
            self.owner.store.task_status(self.task_id, "running")


class RunManager:
    def __init__(self, store: SQLiteSessionStore):
        self.store = store
        self.tasks = {}
        self._owner = None
        self._closing = False
        self._locks = {}

    def start(self):
        if self._owner is not None:
            return
        import fcntl
        handle = (self.store.base_dir / ".runtime.lock").open("a")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            handle.close()
            raise RuntimeError("This data directory already has a runtime owner; use one server worker per lane")
        self._owner = handle
        try:
            self.store.recover()
        except BaseException:
            self._owner.close()
            self._owner = None
            raise

    def submit(self, session_id, request_id, payload, factory, policy_resolver=None):
        self.start()
        if self._closing:
            raise SessionConflict("Runtime is shutting down")
        fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT * FROM tasks WHERE session_id=? AND request_id=?", (session_id, request_id)).fetchone()
            if old:
                if old["fingerprint"] != fingerprint:
                    raise SessionConflict("request_id was already used with different content")
                return dict(old)
            if not db.execute("SELECT 1 FROM sessions WHERE id=?", (session_id,)).fetchone():
                raise KeyError(session_id)
            count = db.execute("SELECT COUNT(*) FROM tasks WHERE ended_at IS NULL").fetchone()[0]
            if count >= 64:
                raise SessionConflict("Task queue is full")
            if policy_resolver:
                payload = {**payload, "_permissions": policy_resolver(db)}
            task_id = new_id("run")
            db.execute("INSERT INTO tasks(id,session_id,request_id,fingerprint,payload,status,created_at) VALUES(?,?,?,?,?,?,?)",
                       (task_id, session_id, request_id, fingerprint, json.dumps(payload, ensure_ascii=False), "queued", utc_now_iso()))
        self.store.append_event(task_id, "task_queued", {"run_id": task_id, "session_id": session_id})
        task = asyncio.create_task(self._execute(task_id, session_id, factory))
        self.tasks[task_id] = task
        task.add_done_callback(lambda finished: self._done(task_id, finished))
        return self.store.task(task_id)

    def _done(self, task_id, task):
        self.tasks.pop(task_id, None)
        record = self.store.task(task_id)
        if record and record["ended_at"] is None:
            # cancel() can run before the coroutine has entered its try/finally.
            status = "cancelled" if task.cancelled() else "error"
            error = None if task.cancelled() else str(task.exception())
            self.store.append_event(task_id, "task_end", {"run_id": task_id, "status": status, "error": error})
            self.store.task_status(task_id, status, terminal=True, error=error)

    async def _execute(self, task_id, session_id, factory):
        sink = EventSink(self, task_id)
        status, error = "error", None
        try:
            lock = self._locks.setdefault(session_id, asyncio.Lock())
            async with lock:
                self.store.task_status(task_id, "running")
                result = await factory(task_id, sink)
                status = result.status
                await sink.put({"event": "session_updated", "data": {"session": result.session_record.model_dump()}})
        except asyncio.CancelledError:
            status = "cancelled"
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            await sink.put({"event": "error", "data": {"error": error}})
        finally:
            session = self.store.load(session_id)
            if session is not None and status == "cancelled":
                await sink.put({"event": "session_updated", "data": {"session": session.model_dump()}})
            await sink.put({"event": "task_end", "data": {"run_id": task_id, "status": status, "error": error}})
            self.store.task_status(task_id, status, terminal=True, error=error)

    def cancel(self, task_id):
        record = self.store.task(task_id)
        if record is None:
            raise KeyError(task_id)
        task = self.tasks.get(task_id)
        if task and record["status"] != "cancelling":
            self.store.task_status(task_id, "cancelling")
            task.cancel()
        return self.store.task(task_id)

    async def stream(self, task_id, after=0):
        while True:
            batch = self.store.events(task_id, after)
            for event in batch:
                after = event["seq"]
                yield f'id: {after}\nevent: {event["event"]}\ndata: {json.dumps(event["data"], ensure_ascii=False)}\n\n'
            if batch:
                continue
            task = self.store.task(task_id)
            if task is None or task["ended_at"] is not None:
                break
            await asyncio.sleep(0.1)

    async def close(self):
        self._closing = True
        for task_id in list(self.tasks):
            self.cancel(task_id)
        await asyncio.gather(*list(self.tasks.values()), return_exceptions=True)
        if self._owner is not None:
            self._owner.close()
            self._owner = None
