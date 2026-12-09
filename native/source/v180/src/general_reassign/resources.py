from __future__ import annotations

import fcntl
import json
import os
import platform
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .common import atomic_write


def available_memory_gib() -> float:
    try:
        text = Path("/proc/meminfo").read_text()
        value = next(float(x.split()[1]) for x in text.splitlines() if x.startswith("MemAvailable:"))
        return value / (1024 * 1024)
    except Exception:
        return 0.0


def auto_workers(memory_gib: int = 64, headroom_gib: int = 64, requested: str | int = "auto") -> int:
    if requested != "auto":
        return max(1, int(requested))
    cpu = os.cpu_count() or 1
    available = available_memory_gib()
    if available <= 0:
        return max(1, min(cpu, 2))
    return max(1, min(cpu, int(max(1, (available - headroom_gib) // memory_gib))))


class ResourceManager:
    """One atomic reservation file shared by all heavy stages in a batch."""

    def __init__(self, root: Path, *, memory_gib: int = 64, headroom_gib: int = 64):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock_path = self.root / "reservations.lock"
        self.state_path = self.root / "reservations.json"
        self.policy_path = self.root / "memory_policy.json"
        self.memory_gib = memory_gib
        self.headroom_gib = headroom_gib
        if not self.state_path.exists():
            atomic_write(self.state_path, json.dumps({"reservations": []}, indent=2) + "\n")

    @contextmanager
    def reserve(self, owner: str, *, memory_gib: int | None = None, workers: int = 1) -> Iterator[dict]:
        need = int(memory_gib or self.memory_gib) * max(1, workers)
        queued_at = time.time()
        record = None
        while record is None:
            with self.lock_path.open("a+") as lock:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                state = json.loads(self.state_path.read_text())
                # A development scheduler can update estimates for existing
                # controllers without changing their records or release keys.
                estimates = {}
                if self.policy_path.exists():
                    estimates = json.loads(self.policy_path.read_text()).get("per_worker_gib_by_pid", {})
                used = sum(min(int(x["memory_gib"]),
                    int(estimates.get(str(x["pid"]), x["memory_gib"])) * max(1, int(x.get("workers", 1))))
                    for x in state.get("reservations", []))
                capacity = max(1, int((available_memory_gib() or 10**9) - self.headroom_gib))
                if self.policy_path.exists():
                    capacity = min(capacity, int(json.loads(self.policy_path.read_text()).get("max_reserved_gib", capacity)))
                if used + need <= capacity:
                    record = {
                        "owner": owner,
                        "memory_gib": need,
                        "workers": workers,
                        "pid": os.getpid(),
                        "host": platform.node(),
                        "queued_unix": queued_at,
                        "started_unix": time.time(),
                        "queue_wait_s": time.time() - queued_at,
                    }
                    state.setdefault("reservations", []).append(record)
                    atomic_write(self.state_path, json.dumps(state, indent=2, sort_keys=True) + "\n")
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            if record is None:
                # Release the lock before sleeping so a running native worker
                # can finish and free its reservation. This is the common
                # scheduler's queueing path for explicit worker counts that
                # exceed the currently available memory.
                time.sleep(1.0)
        try:
            yield record
        finally:
            with self.lock_path.open("a+") as lock:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                state = json.loads(self.state_path.read_text())
                state["reservations"] = [x for x in state.get("reservations", []) if x != record]
                atomic_write(self.state_path, json.dumps(state, indent=2, sort_keys=True) + "\n")
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
