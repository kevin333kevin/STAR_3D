#!/usr/bin/env python3
"""Raise this in-flight max-thread evaluation's container to its 48 GiB cap."""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
TARGET = str(HERE / "baselines/bp/evaluation_threads224")
PID = 3865052
LIMIT = 48 * 1024**3
LOG = Path(__file__).with_name("active_eval_memory_updates.jsonl")


def run(*args: str) -> str:
    result = subprocess.run(args, check=True, text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT)
    return result.stdout.strip()


while True:
    try:
        os.kill(PID, 0)
    except ProcessLookupError:
        break
    ids = run("docker", "ps", "-q").splitlines()
    for container in ids:
        details = run("docker", "inspect", "--format",
                      "{{.HostConfig.Memory}}|{{.Name}}|{{range .Mounts}}{{.Source}} {{end}}",
                      container)
        memory_raw, name, mounts = details.split("|", 2)
        if TARGET not in mounts:
            continue
        old = int(memory_raw)
        if old >= LIMIT:
            continue
        run("docker", "update", f"--memory={LIMIT}", f"--memory-swap={LIMIT}", container)
        entry = {"unix": time.time(), "container_id": container,
                 "name": name.lstrip("/"), "old_memory_bytes": old,
                 "new_memory_bytes": LIMIT, "thread_count": 224}
        with LOG.open("a") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
        for source in mounts.split():
            source_path = Path(source)
            if source_path.name == "detailed_route_iter0" or source_path.name == "detailed_route_iter1":
                process_path = source_path / "process.json"
                if process_path.is_file():
                    process = json.loads(process_path.read_text())
                    process["runtime_memory_limit_override_gib"] = 48
                    process["runtime_memory_limit_override_reason"] = "Raised from 40 GiB to 48 GiB under the aggregate 256 GB memory cap."
                    process_path.write_text(json.dumps(process, indent=2, ensure_ascii=False) + "\n")
    time.sleep(2)
