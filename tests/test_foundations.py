import asyncio
import json
import time
from pathlib import Path

import pytest

from mini_agent import Agent, ApprovalHook, LLMResponseRecord, MockLLMProvider, ToolCall, tool
from mini_agent.memory.long_term import JsonLongTermMemory
from mini_agent.memory.sqlite import SQLiteLongTermMemory
from mini_agent.runtime import RunManager
from mini_agent.session.sqlite import SQLiteSessionStore, SessionConflict
from mini_agent.session.store import JsonFileSessionStore
from mini_agent.types import RunRecord, SessionRecord
from mini_agent.web.server import create_app


def test_lossless_import_and_optimistic_updates(tmp_path):
    legacy = JsonFileSessionStore(tmp_path)
    original = SessionRecord(session_id="s", active_repos=["repo"], runs=[RunRecord(session_id="s", input="old", status="completed")])
    legacy.save(original)
    raw = (tmp_path / "s.json").read_bytes()
    store = SQLiteSessionStore(tmp_path)
    assert store.load("s").model_dump() == original.model_dump()
    a, b = store.load("s"), store.load("s")
    a.title = "updated"
    store.save(a)
    b.title = "stale"
    with pytest.raises(SessionConflict):
        store.save(b)
    assert SQLiteSessionStore(tmp_path).load("s").title == "updated"
    assert (tmp_path / "s.json").read_bytes() == raw
    store.delete("s")
    assert SQLiteSessionStore(tmp_path).load("s") is None  # no resurrection from legacy files


def test_invalid_import_is_atomic(tmp_path):
    JsonFileSessionStore(tmp_path).save(SessionRecord(session_id="good"))
    (tmp_path / "bad.json").write_text("not json")
    with pytest.raises(ValueError):
        SQLiteSessionStore(tmp_path)
    (tmp_path / "bad.json").unlink()
    assert len(SQLiteSessionStore(tmp_path).list_sessions()) == 1


def test_memory_instances_do_not_overwrite_and_keep_legacy(tmp_path):
    legacy = JsonLongTermMemory(tmp_path)
    previous = legacy.add("existing")
    raw = legacy.file_path.read_bytes()
    a, b = SQLiteLongTermMemory(tmp_path), SQLiteLongTermMemory(tmp_path)
    a.add("one")
    b.add("two")
    assert {x.content for x in a.list_all()} == {"existing", "one", "two"}
    assert any(x.id == previous.id for x in b.list_all())
    assert legacy.file_path.read_bytes() == raw


async def test_same_session_agents_reload_inside_lock(tmp_path):
    store = SQLiteSessionStore(tmp_path)
    entered = 0
    async def reply(messages, tools, params):
        nonlocal entered
        entered += 1
        assert entered == 1
        await asyncio.sleep(0.04)
        entered -= 1
        return LLMResponseRecord(content="ok")
    agents = [Agent(MockLLMProvider(handler=reply), session_store=store, session_id="same", enable_subagent=False) for _ in range(2)]
    await asyncio.gather(*(a.run(str(i)) for i, a in enumerate(agents)))
    record = store.load("same")
    assert len(record.runs) == 2
    assert len([m for m in record.messages if m.role == "user"]) == 2


async def test_cancel_during_model_persists_terminal_state(tmp_path):
    store = SQLiteSessionStore(tmp_path)
    started = asyncio.Event()
    async def reply(messages, tools, params):
        started.set()
        await asyncio.Event().wait()
    agent = Agent(MockLLMProvider(handler=reply), session_store=store, session_id="s")
    task = asyncio.create_task(agent.run("hello"))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    run = store.load("s").runs[0]
    assert run.status == "cancelled" and run.ended_at


async def test_subprocess_timeout_and_cancel_stop_future_writes(tmp_path):
    @tool(risk="write", timeout=0.2)
    def delayed(path: str):
        time.sleep(0.5)
        Path(path).write_text("too late")
    with pytest.raises(TimeoutError):
        await delayed.invoke({"path": str(tmp_path / "timeout")})
    await asyncio.sleep(0.6)
    assert not (tmp_path / "timeout").exists()

    @tool(risk="destructive", timeout=10)
    def tree(root: str):
        import subprocess
        import sys
        base = Path(root)
        subprocess.Popen([sys.executable, "-c", "import time,pathlib;time.sleep(0.6);pathlib.Path(" + repr(str(base / "child")) + ").write_text('bad')"])
        (base / "started").touch()
        time.sleep(5)
    task = asyncio.create_task(tree.invoke({"root": str(tmp_path)}))
    for _ in range(200):
        if (tmp_path / "started").exists():
            break
        await asyncio.sleep(0.02)
    assert (tmp_path / "started").exists()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.8)
    assert not (tmp_path / "child").exists()


async def test_cancel_atomic_file_replacement_preserves_original(tmp_path):
    original = tmp_path / "document.txt"
    original.write_text("existing data")
    @tool(risk="write", timeout=10)
    def replace_slowly(path: str):
        from mini_agent.tools.files import atomic_output
        target = Path(path)
        with atomic_output(target) as temporary:
            temporary.write_text("partial new data")
            target.with_suffix(".ready").touch()
            time.sleep(10)
    task = asyncio.create_task(replace_slowly.invoke({"path": str(original)}))
    for _ in range(200):
        if original.with_suffix(".ready").exists():
            break
        await asyncio.sleep(0.02)
    assert original.with_suffix(".ready").exists()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert original.read_text() == "existing data"


def test_rollback_export_preserves_new_data(tmp_path):
    import subprocess
    import sys
    sessions, memory, output = tmp_path / "sessions", tmp_path / "memory", tmp_path / "rollback"
    store = SQLiteSessionStore(sessions)
    store.save(SessionRecord(session_id="s", runs=[RunRecord(session_id="s", input="new", status="cancelled")]))
    mem = SQLiteLongTermMemory(memory).add("new memory")
    subprocess.run([sys.executable, "-m", "mini_agent.storage_export", "--sessions", str(sessions), "--memory", str(memory), "--output", str(output)], check=True)
    exported = JsonFileSessionStore(output / "sessions").load("s")
    assert exported.runs[0].status == "error"
    assert "cancelled" in exported.runs[0].error
    assert JsonLongTermMemory(output / "memory").list_all()[0].id == mem.id
    assert json.loads((output / "runtime-sessions.json").read_text())[0]["runs"][0]["status"] == "cancelled"


async def test_missing_risk_cannot_execute_even_in_auto_mode(tmp_path):
    @tool
    def unknown():
        (tmp_path / "bad").touch()
    agent = Agent(MockLLMProvider(responses=[LLMResponseRecord(tool_calls=[ToolCall(id="1", name="unknown")]), LLMResponseRecord(content="done")]), tools=[unknown], hooks=[ApprovalHook(mode="auto")], enable_subagent=False)
    result = await agent.run("go")
    assert result.run_record.steps[0].tool_executions[0].error_type == "ToolDenied"
    assert not (tmp_path / "bad").exists()
    with pytest.raises(PermissionError):
        await unknown.invoke({})


async def test_cancel_pending_approval_cleans_up_and_audits_intent(tmp_path):
    from mini_agent import ApprovalBroker
    broker = ApprovalBroker()
    entered = asyncio.Event()
    async def notify(req):
        entered.set()
    @tool(risk="write")
    def write(path: str):
        Path(path).touch()
    store = SQLiteSessionStore(tmp_path / "sessions")
    call = ToolCall(id="write1", name="write", raw_arguments=json.dumps({"path": str(tmp_path / "bad")}))
    agent = Agent(MockLLMProvider(responses=[LLMResponseRecord(tool_calls=[call])]), tools=[write], session_store=store, session_id="s", hooks=[ApprovalHook(broker=broker, notify=notify)], enable_subagent=False)
    task = asyncio.create_task(agent.run("write"))
    await entered.wait()
    approval_id = broker.pending()[0].approval_id
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert broker.pending() == []
    assert not broker.resolve(approval_id, True)
    run = store.load("s").runs[0]
    assert run.status == "cancelled"
    assert run.steps[0].llm_response.tool_calls[0].id == "write1"
    assert run.steps[0].tool_executions[0].error_type == "CancelledError"
    assert not (tmp_path / "bad").exists()


async def test_readonly_child_cannot_reintroduce_memory_write(tmp_path):
    from mini_agent import AgentProfile, MemoryManager
    seen = []
    def reply(messages, tools, params):
        names = {x["function"]["name"] for x in tools or []}
        if messages[0].content.startswith("READONLY CHILD"):
            seen.append(names)
            return LLMResponseRecord(content="child done")
        if any(m.role == "tool" for m in messages):
            return LLMResponseRecord(content="done")
        return LLMResponseRecord(tool_calls=[ToolCall(id="child", name="run_subagent", raw_arguments='{"task":"test","profile":"reader"}')])
    agent = Agent(MockLLMProvider(handler=reply), memory=MemoryManager(long_term=SQLiteLongTermMemory(tmp_path)), subagent_long_term_mode="readwrite", agent_profiles=[AgentProfile(name="reader", system_prompt="READONLY CHILD", allowed_tools=["search_memory"], read_only=True)])
    await agent.run("go")
    assert seen == [{"search_memory"}]


async def test_manager_queue_idempotency_immediate_cancel_and_replay(tmp_path):
    store = SQLiteSessionStore(tmp_path)
    store.save(SessionRecord(session_id="s"))
    manager = RunManager(store)
    started = asyncio.Event()
    async def factory(run_id, sink):
        started.set()
        await asyncio.Event().wait()
    try:
        first = manager.submit("s", "req1", {"message": "hi"}, factory)
        assert manager.submit("s", "req1", {"message": "hi"}, factory)["id"] == first["id"]
        with pytest.raises(SessionConflict):
            manager.submit("s", "req1", {"message": "different"}, factory)
        await started.wait()
        queued = manager.submit("s", "req2", {"message": "queued input"}, factory)
        manager.cancel(queued["id"])
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert store.task(queued["id"])["status"] == "cancelled"
        assert json.loads(store.task(queued["id"])["payload"])["message"] == "queued input"
        manager.cancel(first["id"])
        await asyncio.gather(*list(manager.tasks.values()), return_exceptions=True)
        text = "".join([event async for event in manager.stream(first["id"])])
        assert "task_queued" in text and "task_end" in text
    finally:
        await manager.close()


async def test_recovery_does_not_reexecute_and_single_owner(tmp_path):
    store = SQLiteSessionStore(tmp_path)
    store.save(SessionRecord(session_id="s", runs=[RunRecord(session_id="s", input="old")]))
    with store.connect() as db:
        db.execute("INSERT INTO tasks(id,session_id,request_id,fingerprint,payload,status,created_at) VALUES('old','s','req','hash','{}','running','now')")
    manager = RunManager(store)
    manager.start()
    try:
        assert store.task("old")["status"] == "interrupted"
        assert store.load("s").runs[0].status == "interrupted"
        with pytest.raises(RuntimeError, match="owner"):
            RunManager(store).start()
    finally:
        await manager.close()


async def test_http_admission_disconnect_and_reconnect(tmp_path, monkeypatch):
    import httpx
    import mini_agent.web.server as server
    started, finish = asyncio.Event(), asyncio.Event()
    async def reply(messages, tools, params):
        started.set()
        await finish.wait()
        return LLMResponseRecord(content="survived disconnect")
    monkeypatch.setattr(server, "_build_provider", lambda cfg: MockLLMProvider(handler=reply))
    app = create_app(data_dir=tmp_path, sessions_dir=tmp_path / "sessions", memory_dir=tmp_path / "memory")
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            sid = (await client.post("/api/sessions", json={})).json()["session_id"]
            record = (await client.post(f"/api/sessions/{sid}/runs", json={"message": "hi", "request_id": "once"})).json()
            await started.wait()
            stream = app.state.runs.stream(record["id"])
            first = await anext(stream)
            await stream.aclose()  # consumer disconnects without cancelling work
            assert "task_queued" in first
            assert not app.state.runs.tasks[record["id"]].done()
            assert (await client.delete(f"/api/sessions/{sid}")).status_code == 409
            finish.set()
            await app.state.runs.tasks[record["id"]]
            events = await client.get(f"/api/runs/{record['id']}/events")
            assert "survived disconnect" in events.text
            assert (await client.get(f"/api/runs/{record['id']}")).json()["status"] == "completed"
    finally:
        await app.state.runs.close()
        await app.state.plugin_manager.stop_all()
