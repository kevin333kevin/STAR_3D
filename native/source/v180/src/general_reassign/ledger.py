from __future__ import annotations

import time
import fcntl
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .common import append_jsonl, atomic_write, jsonable, write_json


class InvocationLedger:
    """Durable stage ledger; a frozen candidate gets one final attempt."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        with self._locked():
            if not self.path.exists():
                write_json(self.path, {"schema": "general_reassign_ledger_v1", "invocation_started_unix": time.time(), "stages": {}, "final_attempts": {}})

    @contextmanager
    def _locked(self):
        # Each operation opens its own descriptor: flock then serializes
        # distinct ledger objects in both threads and processes.
        with self.lock_path.open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def read(self) -> dict[str, Any]:
        import json
        return json.loads(self.path.read_text(encoding="utf-8"))

    def stage(self, name: str, **fields: Any) -> None:
        with self._locked():
            state = self.read()
            state.setdefault("stages", {})[name] = {"updated_unix": time.time(), **jsonable(fields)}
            write_json(self.path, state)

    def final_attempt(self, candidate_id: str) -> dict[str, Any] | None:
        return self.read().get("final_attempts", {}).get(candidate_id)

    def begin_final(self, candidate_id: str) -> dict[str, Any]:
        with self._locked():
            state = self.read()
            if candidate_id in state.setdefault("final_attempts", {}):
                raise RuntimeError(f"final attempt already exists for frozen candidate {candidate_id}")
            record = {"candidate_id": candidate_id, "started_unix": time.time(), "attempt": 1}
            state["final_attempts"][candidate_id] = record
            write_json(self.path, state)
            return record

    def finish_final(self, candidate_id: str, **fields: Any) -> dict[str, Any]:
        with self._locked():
            state = self.read()
            if candidate_id not in state.setdefault("final_attempts", {}):
                raise RuntimeError(f"cannot finish unstarted final attempt {candidate_id}")
            state["final_attempts"][candidate_id].update({"finished_unix": time.time(), **jsonable(fields)})
            write_json(self.path, state)
            return state["final_attempts"][candidate_id]

    def event(self, event: dict[str, Any]) -> None:
        with self._locked():
            append_jsonl(self.path.with_suffix(".events.jsonl"), {"time": time.time(), **event})
