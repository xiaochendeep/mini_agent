"""Export an offline rollback copy; never overwrite active or original data."""
import argparse
import json
from pathlib import Path

from .session.sqlite import SQLiteSessionStore
from .memory.sqlite import SQLiteLongTermMemory


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sessions", required=True)
    parser.add_argument("--memory", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    sessions = SQLiteSessionStore(args.sessions)
    # Caller must stop the serving process. The lock also prevents accidental live export.
    import fcntl
    with (sessions.base_dir / ".runtime.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        output = Path(args.output)
        output.mkdir(parents=True, exist_ok=False)
        sessions.export_json(output / "sessions")
        # Keep the exact newer trace separately; older SDKs accept only four statuses.
        (output / "runtime-sessions.json").write_text(json.dumps([s.model_dump() for s in sessions.list_sessions()], ensure_ascii=False), encoding="utf-8")
        for path in (output / "sessions").glob("*.json"):
            raw = json.loads(path.read_text(encoding="utf-8"))
            def compatible(run):
                if run["status"] not in {"running", "completed", "max_steps", "error"}:
                    run["error"] = f"[{run['status']}] {run.get('error') or ''}"
                    run["status"] = "error"
                for step in run.get("steps", []):
                    for tool in step.get("tool_executions", []):
                        if tool.get("subagent_trace"):
                            compatible(tool["subagent_trace"])
            for run in raw["runs"]:
                compatible(run)
            path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        memory = SQLiteLongTermMemory(args.memory)
        (output / "memory").mkdir()
        (output / "memory" / "default.json").write_text(json.dumps({"namespace": "default", "items": [m.model_dump() for m in memory.list_all()]}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Exported rollback copy to {output}")


if __name__ == "__main__":
    main()
