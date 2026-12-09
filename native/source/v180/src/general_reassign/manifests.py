from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from copy import deepcopy
from pathlib import Path
from typing import Any

from .common import artifact, digest, safe_id, verify_artifact, write_json


ACTIVE_DESIGNS = ("ibex", "jpeg", "swerv_wrapper")
SEARCH_FORBIDDEN_KEYS = re.compile(
    r"(route|routed|spef|extracted|drc|best_known|historical|candidate|winner|metric|slack|timing)",
    re.I,
)
SEARCH_ALLOWED_TOP_LEVEL = {"schema", "package_state", "permitted_stage", "runtime_access", "designs"}


def load_json(path: Path) -> dict[str, Any]:
    path = Path(path).resolve(strict=True)
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object: {path}")
    return value


def _assert_record(record: dict[str, Any], label: str) -> Path:
    if not isinstance(record, dict) or "path" not in record or "sha256" not in record:
        raise ValueError(f"{label} is not a hashed artifact record")
    return verify_artifact(record)


def _scan_forbidden(value: Any, path: str = "") -> list[str]:
    hits: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            current = f"{path}.{key}" if path else str(key)
            if SEARCH_FORBIDDEN_KEYS.search(str(key)):
                hits.append(current)
            hits.extend(_scan_forbidden(child, current))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            hits.extend(_scan_forbidden(child, f"{path}[{index}]"))
    return hits


def _source_imports(path: Path) -> list[str]:
    imports: list[str] = []
    for line in path.read_text(encoding="utf-8", errors="strict").splitlines():
        match = re.match(r"\s*(?:source|read_sdc|read_liberty|read_db|read_spef)\s+(.+)", line)
        if match:
            imports.append(match.group(1).strip())
    return imports


def _check_tcl_source(path: Path) -> list[str]:
    """Reject source/import forms that can escape the individual-file bundle."""
    bad: list[str] = []
    for import_value in _source_imports(path):
        if import_value.startswith("$::env(") or import_value.startswith("${::env("):
            continue
        if import_value.startswith("[file join $::env("):
            continue
        bad.append(f"{path}:{import_value}")
    return bad


def validate_search_manifest(path: Path) -> dict[str, Any]:
    data = load_json(path)
    unknown = set(data) - SEARCH_ALLOWED_TOP_LEVEL
    if unknown:
        raise ValueError(f"search manifest has unknown top-level keys: {sorted(unknown)}")
    if data.get("permitted_stage") not in {None, "pre_route_search", "post_repair_legal_pre_route"}:
        raise ValueError("search manifest is not a pre-route manifest")
    designs = data.get("designs")
    if not isinstance(designs, dict) or not designs:
        raise ValueError("search manifest has no designs")
    for design, entry in designs.items():
        if not isinstance(entry, dict):
            raise ValueError(f"bad search entry {design}")
        forbidden = _scan_forbidden(entry)
        # `baseline_odb` is the deliberately named fixed starting input and
        # `tier_master_suffixes`/constraint names are safe metadata. The
        # recursive scan is therefore applied only to values that could be
        # passed to the search runtime.
        allowed_hits = [x for x in forbidden if not x.endswith(".baseline_odb")]
        if allowed_hits:
            raise ValueError(f"search entry contains evaluator/history fields: {allowed_hits[:8]}")
        _assert_record(entry["baseline_odb"], f"{design}.baseline_odb")
        _assert_record(entry["sdc"], f"{design}.sdc")
        _assert_record(entry["static_openroad_binary"], f"{design}.static_openroad_binary")
        libs = entry.get("liberty_files", [])
        sources = entry.get("static_platform_sources", [])
        if not libs or not sources:
            raise ValueError(f"{design}: missing complete static model/source list")
        for index, record in enumerate(libs):
            _assert_record(record, f"{design}.liberty_files[{index}]")
        for index, record in enumerate(sources):
            source = _assert_record(record, f"{design}.static_platform_sources[{index}]")
            bad = _check_tcl_source(source)
            if bad:
                raise ValueError(f"transitive static source import is not allowlisted: {bad}")
        if entry.get("container_image", "") == "":
            raise ValueError(f"{design}: missing immutable evaluation image identity")
        if entry.get("tier_master_suffixes") != {"upper": "_upper", "bottom": "_bottom"}:
            raise ValueError(f"{design}: tier suffixes must come from the manifest")
    return data


def validate_evaluation_manifest(path: Path) -> dict[str, Any]:
    data = load_json(path)
    if data.get("access") != "evaluator_only_after_portfolio_freeze":
        raise ValueError("evaluation manifest does not declare evaluator-only access")
    designs = data.get("designs")
    if not isinstance(designs, dict) or not designs:
        raise ValueError('evaluation manifest has no designs')
    for design, entry in designs.items():
        for key in ("fixed_B", "sdc", "backend_binary", "baseline_metrics", "environment_manifest"):
            _assert_record(entry[key], f"{design}.{key}")
        contract = entry.get("contract", {})
        required = {
            "iterations": [0, 1],
            "selected_iteration": 1,
            "threads": 8,
            "seed": 0,
            "ideal_clock": True,
            "routing_layers": ["metal2", "metal20"],
            "repair_calls": 0,
            "guide_rc_fallback": False,
        }
        for key, expected in required.items():
            if contract.get(key) != expected:
                raise ValueError(f"{design}: frozen evaluation contract mismatch at {key}")
        if "-droute_end_iter 1" not in contract.get("drt_args", ""):
            raise ValueError(f"{design}: final DRT contract is not iteration 1")
    return data


def _copy_hashed(source_record: dict[str, Any], destination: Path, *, kind: str, key: str) -> dict[str, Any]:
    source = _assert_record(source_record, key)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    copied = artifact(destination, kind=kind, key=key)
    if copied["sha256"] != source_record["sha256"]:
        raise ValueError(f"copy changed {key}")
    return copied


def build_search_bundle(search_manifest: dict[str, Any], design: str, run_dir: Path) -> tuple[Path, dict[str, Any]]:
    """Create the only file set visible to a search worker.

    The bundle contains B, approved constraints, fresh model inputs and static
    platform files. It intentionally has no route/evaluation manifest, report,
    knowledge, prior candidate, SPEF, or whole-workspace mount.
    """
    if design not in search_manifest["designs"]:
        raise KeyError(f"unknown design in search manifest: {design}")
    entry = search_manifest["designs"][design]
    root = Path(run_dir).resolve() / "search" / "bundle"
    if root.exists():
        raise FileExistsError(f"search bundle already exists: {root}")
    root.mkdir(parents=True)
    files: list[dict[str, Any]] = []
    files.append(_copy_hashed(entry["baseline_odb"], root / "B.odb", kind="pre_route_odb", key="B.odb"))
    files.append(_copy_hashed(entry["sdc"], root / "approved.sdc", kind="approved_sdc", key="approved.sdc"))
    files.append(_copy_hashed(entry["static_openroad_binary"], root / "openroad", kind="search_binary", key="openroad"))
    constraints_entry = deepcopy(entry.get("constraints", {}))
    # The capacity input establishes the fixed
    # limit. Search receives the hash and the declared limit, never a path
    # into the legacy workspace that could be followed by a worker.
    capacity_input = constraints_entry.get("capacity_input")
    if isinstance(capacity_input, dict):
        constraints_entry["capacity_input"] = {"sha256": capacity_input.get("sha256"), "access": "hash_only"}
    constraints = {
        "schema": "general_reassign_search_constraints_v1",
        "design_token": "opaque",
        "geometry": entry.get("geometry", {}),
        "constraints": constraints_entry,
        "tier_master_suffixes": entry["tier_master_suffixes"],
        "source_identity": {
            "B_sha256": entry["baseline_odb"]["sha256"],
            "SDC_sha256": entry["sdc"]["sha256"],
        },
    }
    constraints_path = root / "constraints.json"
    write_json(constraints_path, constraints)
    files.append(artifact(constraints_path, kind="constraints", key="constraints.json"))
    for index, record in enumerate(entry["liberty_files"]):
        suffix = Path(record["path"]).suffix or ".lib"
        files.append(_copy_hashed(record, root / f"lib_{index:03d}{suffix}", kind="liberty", key=f"lib_{index:03d}"))
    for record in entry["static_platform_sources"]:
        source_name = safe_id(record["key"], "platform.tcl")
        files.append(_copy_hashed(record, root / source_name, kind="platform_source", key=record["key"]))
    manifest = {
        "schema": "general_reassign_sanitized_search_bundle_v1",
        "stage": "pre_route_search",
        "design_token": "opaque",
        "source_manifest_sha256": digest({"design": design, "entry": entry}),
        "files": files,
        "allowed_inputs": [
            "B.odb",
            "approved.sdc",
            "constraints.json",
            "lib_*.lib",
            "setRC.tcl",
            "fastroute.tcl",
            "make_tracks.tcl",
            "fresh placement or global-route RC/STA produced in this invocation",
        ],
        "excluded_inputs": [
            "evaluation_inputs.json",
            "routed ODB/wires/guides/SPEF",
            "historical candidate/catalog/best-known files",
            "research knowledge and old CSVs",
        ],
        "mount_policy": "individual allowlisted bundle plus current invocation output only",
    }
    write_json(root / "manifest.json", manifest)
    return root, manifest


def build_evaluation_bundle(
    search_manifest: dict[str, Any],
    evaluation_manifest: dict[str, Any],
    design: str,
    candidate_odb: Path,
    evaluation_dir: Path,
) -> tuple[Path, dict[str, Any]]:
    """Stage a post-freeze evaluator bundle with one candidate only."""
    if design not in search_manifest["designs"] or design not in evaluation_manifest["designs"]:
        raise KeyError(f"unknown evaluation design: {design}")
    root = Path(evaluation_dir).resolve() / "bundle"
    if root.exists():
        raise FileExistsError(f"evaluation bundle already exists: {root}")
    root.mkdir(parents=True)
    search_entry = search_manifest["designs"][design]
    eval_entry = evaluation_manifest["designs"][design]
    candidate_record = _copy_hashed(artifact(Path(candidate_odb), kind="frozen_candidate_odb", key="input.odb"), root / "input.odb", kind="frozen_candidate_odb", key="input.odb")
    files: list[dict[str, Any]] = [candidate_record]
    files.append(_copy_hashed(eval_entry["sdc"], root / "approved.sdc", kind="approved_sdc", key="approved.sdc"))
    files.append(_copy_hashed(eval_entry["backend_binary"], root / "openroad", kind="frozen_backend_binary", key="openroad"))
    for index, record in enumerate(search_entry["liberty_files"]):
        suffix = Path(record["path"]).suffix or ".lib"
        files.append(_copy_hashed(record, root / f"lib_{index:03d}{suffix}", kind="liberty", key=f"lib_{index:03d}"))
    for record in search_entry["static_platform_sources"]:
        source_name = safe_id(record["key"], "platform.tcl")
        files.append(_copy_hashed(record, root / source_name, kind="platform_source", key=record["key"]))
    rules = eval_entry.get("extraction_rules", [])
    if len(rules) != 1:
        raise ValueError(f"{design}: exactly one frozen RCX rule record is required")
    files.append(_copy_hashed(rules[0], root / "RCX_RULES.rules", kind="rcx_rules", key="RCX_RULES"))
    contract = {
        "schema": "general_reassign_frozen_evaluation_contract_v1",
        "design_token": "opaque",
        "contract": eval_entry["contract"],
        "source_identity": {"candidate_sha256": candidate_record["sha256"], "sdc_sha256": eval_entry["sdc"]["sha256"], "backend_sha256": eval_entry["backend_binary"]["sha256"], "rcx_rules_sha256": rules[0]["sha256"]},
    }
    contract_path = root / "contract.json"
    write_json(contract_path, contract)
    files.append(artifact(contract_path, kind="frozen_contract", key="contract.json"))
    manifest = {
        "schema": "general_reassign_sanitized_evaluation_bundle_v1",
        "stage": "post_portfolio_freeze_evaluation",
        "design_token": "opaque",
        "files": files,
        "allowed_inputs": ["input.odb", "approved.sdc", "contract.json", "RCX_RULES.rules", "lib_*.lib", "setRC.tcl", "fastroute.tcl", "make_tracks.tcl", "frozen backend"],
        "excluded_inputs": ["search descriptors and timing observations", "other candidates", "historical routed databases", "baseline metrics until selection in the controller"],
        "route_contract": eval_entry["contract"],
        "mount_policy": "one frozen candidate plus immutable evaluator inputs and current evaluation output",
    }
    write_json(root / "manifest.json", manifest)
    return root, manifest


def check_image(image: str) -> bool:
    try:
        result = subprocess.run(["docker", "image", "inspect", image], capture_output=True, text=True, timeout=30)
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def validate_package(search_path: Path, evaluation_path: Path, *, require_image: bool = True) -> dict[str, Any]:
    search = validate_search_manifest(search_path)
    evaluation = validate_evaluation_manifest(evaluation_path)
    errors: list[str] = []
    available = set(search['designs']) | set(evaluation['designs'])
    for design in sorted(available):
        if design not in search['designs'] or design not in evaluation['designs']:
            errors.append(f"matching search/evaluation entry missing for {design}")
        else:
            if search["designs"][design]["baseline_odb"]["sha256"] != evaluation["designs"][design]["fixed_B"]["sha256"]:
                errors.append(f"{design}: search B and evaluation B differ")
            if search["designs"][design]["sdc"]["sha256"] != evaluation["designs"][design]["sdc"]["sha256"]:
                errors.append(f"{design}: search/evaluation SDC differs")
            if search["designs"][design]["container_image"] != evaluation["designs"][design]["container_image"]:
                errors.append(f"{design}: image differs")
            if require_image and not check_image(search["designs"][design]["container_image"]):
                errors.append(f"{design}: immutable container image unavailable")
    if errors:
        raise ValueError("package preflight failed: " + "; ".join(errors))
    return {
        "status": "passed",
        "search_manifest": str(Path(search_path).resolve()),
        "evaluation_manifest": str(Path(evaluation_path).resolve()),
        "active_designs": sorted(available),
        "search_input_hash": digest(search),
        "evaluation_input_hash": digest(evaluation),
        "image_checked": require_image,
        "input_boundary": "search/evaluator manifests and processes remain separate",
    }
