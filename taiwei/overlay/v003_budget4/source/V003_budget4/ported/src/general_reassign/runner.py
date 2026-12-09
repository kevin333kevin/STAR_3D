from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

from .common import atomic_write, write_json


class NativeRunner:
    """Run one immutable OpenROAD process with explicit bundle mounts."""

    def __init__(self, *, image: str, program_root: Path, binary_name: str = "openroad", threads: int = 8, memory_gib: int = 64):
        self.image = image
        self.program_root = Path(program_root).resolve()
        self.binary_name = binary_name
        self.threads = threads
        self.memory_gib = memory_gib

    @staticmethod
    def _container_path(path: Path, bundle: Path, work: Path, program: Path) -> str:
        path = Path(path).resolve()
        for root, mount in ((bundle.resolve(), "/input"), (work.resolve(), "/output"), (program.resolve(), "/program")):
            try:
                return mount + "/" + str(path.relative_to(root)).replace(os.sep, "/")
            except ValueError:
                continue
        raise ValueError(f"path is outside explicit runner mounts: {path}")

    def run_tcl(
        self,
        *,
        script: Path,
        bundle: Path,
        work: Path,
        environment: dict[str, str],
        label: str,
        timeout_s: int | None = None,
        record_stem: str = "process",
    ) -> dict[str, Any]:
        bundle, work = Path(bundle).resolve(strict=True), Path(work).resolve()
        work.mkdir(parents=True, exist_ok=True)
        script = Path(script).resolve(strict=True)
        if (not record_stem
                or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
                       for ch in record_stem)):
            raise ValueError("invalid native process record stem")
        record_path = work / f"{record_stem}.json"
        log_path = work / f"{record_stem}.log"
        result_path = work / f"{record_stem}.result.json"
        argv = [
            "docker", "run", "--rm", "--network", "none", "--memory", f"{self.memory_gib}g", "--memory-swap", f"{self.memory_gib}g",
            "--user", f"{os.getuid()}:{os.getgid()}",
            "--entrypoint", "/input/openroad",
            "-v", f"{bundle}:/input:ro",
            "-v", f"{work}:/output:rw",
            "-v", f"{self.program_root}:/program:ro",
        ]
        for key, value in sorted(environment.items()):
            argv += ["-e", f"{key}={value}"]
        argv += [self.image, "-no_init", "-threads", str(self.threads), "-exit", self._container_path(script, bundle, work, self.program_root)]
        record = {"schema": "general_reassign_process_v1", "label": label, "argv": argv, "environment": environment, "started_unix": time.time()}
        write_json(record_path, record)
        started = time.time()
        try:
            result = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=timeout_s, check=False)
            status = {"returncode": result.returncode, "elapsed_s": time.time() - started, "finished_unix": time.time()}
            atomic_write(log_path, result.stdout)
        except subprocess.TimeoutExpired as exc:
            output = exc.stdout or ""
            atomic_write(log_path, output)
            status = {"returncode": None, "timeout": True, "elapsed_s": time.time() - started, "finished_unix": time.time()}
            write_json(result_path, status)
            raise RuntimeError(f"native process timed out: {label}")
        write_json(result_path, status)
        if result.returncode != 0:
            raise RuntimeError(f"native process failed ({result.returncode}): {label}; see {log_path}")
        def output_record(path):
            return {"path": str(path), "bytes": path.stat().st_size, "hash_computed": False}
        return {**record, **status, "log": output_record(log_path),
                "result": output_record(result_path)}


def read_metrics(path: Path) -> dict[str, float | None]:
    result: dict[str, float | None] = {}
    for line in Path(path).read_text().splitlines():
        if not line.strip() or "\t" not in line:
            continue
        key, value = line.split("\t", 1)
        result[key] = None if not value.strip() else float(value)
    return result


def endpoint_rows(path: Path) -> dict[str, dict[str, float | None]]:
    rows: dict[str, dict[str, float | None]] = {"max": {}, "min": {}}
    for line in Path(path).read_text().splitlines()[1:]:
        mode, endpoint_hex, value, constrained = line.split("\t")
        rows.setdefault(mode, {})[endpoint_hex] = None if not value else float(value)
    return rows
