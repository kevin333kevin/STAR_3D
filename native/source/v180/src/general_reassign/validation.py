from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from .common import digest
from .manifests import ACTIVE_DESIGNS, load_json, validate_package


def audit_search_boundary(bundle: Path, search_program: Path) -> dict[str, Any]:
    bundle = Path(bundle)
    manifest = load_json(bundle / "manifest.json")
    names = sorted(path.name for path in Path(search_program).iterdir() if path.is_file())
    forbidden = [name for name in names if any(token in name.lower() for token in ("route", "rcx", "spef", "final"))]
    process_mounts = []
    for process in bundle.parent.rglob("process.json"):
        try:
            record = json.loads(process.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        process_mounts.append({"path": str(process), "argv": record.get("argv", [])})
    whole_workspace_mounts = []
    for item in process_mounts:
        for mount in item["argv"]:
            value = str(mount)
            if "general_method_v1" not in value or ":/" not in value:
                continue
            host_path = value.split(":/", 1)[0]
            allowed_search_output = "/search/" in host_path
            allowed_candidate_output = "/native" in host_path
            allowed_program = "/search_runtime" in host_path
            if not allowed_search_output and not allowed_candidate_output and not allowed_program:
                whole_workspace_mounts.append(mount)
    return {"bundle_manifest_schema": manifest.get("schema"), "search_program_files": names, "search_program_has_route_or_evaluator_script": bool(forbidden), "forbidden_program_files": forbidden, "whole_workspace_mounts": whole_workspace_mounts, "evaluator_manifest_in_bundle": (bundle / "evaluation_inputs.json").exists(), "passed": not forbidden and not whole_workspace_mounts and not (bundle / "evaluation_inputs.json").exists()}


def run_static_validation(work_root: Path, search_manifest: Path, evaluation_manifest: Path, config: Path) -> dict[str, Any]:
    work_root = Path(work_root).resolve()
    package = validate_package(search_manifest, evaluation_manifest, require_image=True)
    cfg = load_json(config)
    checks = {
        "active_designs_exact": cfg.get("active_designs") == list(ACTIVE_DESIGNS),
        "same_common_config": not cfg.get("search", {}).get("per_design_algorithm_overrides", True),
        "no_predicted_admission_gate": cfg.get("search", {}).get("predicted_percent_admission_gate") is None,
        "new_invocation_starts_from_B": cfg.get("development", {}).get("new_invocation_starts_from_B") is True,
        "repeat_router_calls_zero": cfg.get("runtime", {}).get("repeat_router_calls") == 0,
        "agent_role_declared": cfg.get("development", {}).get("independent_research_agents") == 1,
        "package_preflight": package.get("status") == "passed",
    }
    return {"schema": "general_reassign_static_validation_v1", "checks": checks, "passed": all(checks.values()), "package": package, "config_sha256": digest(cfg)}


def audit_batch(run_root: Path, *, designs: list[str] | tuple[str, ...] = ACTIVE_DESIGNS, n: int = 8) -> dict[str, Any]:
    """Audit stage ordering, mount separation, and final-attempt limits."""
    root = Path(run_root).resolve()
    design_results: dict[str, Any] = {}
    for design in designs:
        candidates = sorted((root / design).glob("*/"))
        design_root = candidates[-1] if candidates else None
        if design_root is None:
            design_results[design] = {"passed": False, "reason": "missing_design_batch"}
            continue
        portfolio_path = design_root / "portfolio.json"
        portfolio = json.loads(portfolio_path.read_text(encoding="utf-8")) if portfolio_path.exists() else {}
        freeze_time = float(portfolio.get("frozen_unix", 0.0))
        search_processes = [json.loads(path.read_text(encoding="utf-8")) for path in (design_root / "search").rglob("process.json")]
        evaluation_processes = [json.loads(path.read_text(encoding="utf-8")) for path in (design_root / "evaluation").rglob("process.json")]
        route_labels = ("global_route", "detailed_route", "openrcx", "final_sta", "route_inventory")
        route_before_freeze = [record.get("label") for record in evaluation_processes if any(token in str(record.get("label", "")) for token in route_labels) and float(record.get("started_unix", 0.0)) < freeze_time]
        search_program_leaks = [arg for record in search_processes for arg in record.get("argv", []) if "evaluation_runtime" in str(arg)]
        evaluation_program_leaks = [arg for record in evaluation_processes for arg in record.get("argv", []) if "search_runtime" in str(arg)]
        ledger_path = design_root / "ledger.json"
        ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.exists() else {}
        attempts = ledger.get("final_attempts", {})
        final_results = [json.loads(path.read_text(encoding="utf-8")) for path in (design_root / "evaluation").glob("*/final_result.json")]
        repeated_router_calls = [record.get("candidate_id") for record in final_results if record.get("native_calls", {}).get("repeat_router", 0) != 0]
        design_results[design] = {
            "passed": bool(portfolio_path.exists() and portfolio.get("search_access_closed") and not route_before_freeze and not search_program_leaks and not evaluation_program_leaks and len(attempts) <= int(n) and not repeated_router_calls),
            "portfolio_frozen": bool(portfolio.get("search_access_closed")),
            "freeze_unix": freeze_time,
            "search_process_count": len(search_processes),
            "evaluation_process_count": len(evaluation_processes),
            "route_before_freeze": route_before_freeze,
            "search_program_leaks": search_program_leaks,
            "evaluation_program_leaks": evaluation_program_leaks,
            "final_attempt_count": len(attempts),
            "final_result_count": len(final_results),
            "repeat_router_calls": repeated_router_calls,
        }
    return {"schema": "general_reassign_batch_validation_v1", "run_root": str(root), "designs": design_results, "passed": all(item.get("passed") for item in design_results.values())}
