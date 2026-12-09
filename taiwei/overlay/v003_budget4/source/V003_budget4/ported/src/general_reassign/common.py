from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Iterable


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def artifact(path: Path, *, kind: str | None = None, key: str | None = None) -> dict[str, Any]:
    path = Path(path).resolve(strict=True)
    return {
        "kind": kind or "file",
        "key": key or path.name,
        "path": str(path),
        "sha256": sha256(path),
        "bytes": path.stat().st_size,
    }


def verify_artifact(record: dict[str, Any], *, allow_missing_bytes: bool = False) -> Path:
    path = Path(record["path"]).resolve(strict=True)
    if sha256(path) != record["sha256"]:
        raise ValueError(f"artifact hash changed: {path}")
    if not allow_missing_bytes and "bytes" in record and path.stat().st_size != record["bytes"]:
        raise ValueError(f"artifact size changed: {path}")
    return path


def jsonable(value: Any) -> Any:
    kind = type(value)
    if kind in (str, int, float, bool, type(None)):
        return value
    if kind is dict:
        return {str(k): jsonable(v) for k, v in value.items()}
    if kind in (list, tuple):
        return [jsonable(x) for x in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, set):
        return sorted(jsonable(x) for x in value)
    if isinstance(value, tuple):
        return [jsonable(x) for x in value]
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [jsonable(x) for x in value]
    return value


def canonical_json(value: Any) -> str:
    return json.dumps(jsonable(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def atomic_write(path: Path, data: str | bytes) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data.encode("utf-8") if isinstance(data, str) else data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)
    return path


def write_json(path: Path, value: Any) -> Path:
    return atomic_write(Path(path), json.dumps(jsonable(value), indent=2, sort_keys=True) + "\n")


def append_jsonl(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(canonical_json(value) + "\n")
        f.flush()
        os.fsync(f.fileno())


def hex_name(name: str) -> str:
    return name.encode("utf-8").hex()


from functools import lru_cache


@lru_cache(maxsize=262144)
def unhex_name(value: str) -> str:
    return bytes.fromhex(value).decode("utf-8")


def safe_id(value: str, fallback: str = "item") -> str:
    value = re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("._-")
    return value or fallback


def stable_unique(items: Iterable[Any], key=lambda x: x) -> list[Any]:
    result: list[Any] = []
    seen: set[Any] = set()
    for item in items:
        marker = key(item)
        if marker in seen:
            continue
        seen.add(marker)
        result.append(item)
    return result
