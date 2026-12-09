from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .common import unhex_name
from .inventory import logical_signature, is_hbt
from .runner import endpoint_rows, read_metrics


def spef_annotation_audit(sta_dir: Path, log_path: Path) -> dict[str, Any]:
    """Fail closed: routed wires and repeatability are not RC annotation."""
    errors = []
    values = {}
    path = Path(sta_dir) / "rc_annotation_coverage.tsv"
    try:
        values = dict(line.split("\t", 1) for line in path.read_text().splitlines())
        if values.get("policy") != "literal_names_loaded_rc_v1":
            errors.append("missing current SPEF coverage policy")
        for key, expected in (("signal_with_loads", "0"), ("unresolved", "0")):
            if values.get(key) != expected:
                errors.append(f"invalid SPEF coverage: {key}")
        complete = values.get("loaded_signal_coverage_complete") == "1" and values.get("partially_unannotated_drivers") == "0"
        limited = False
        if values.get("limited_missing_accepted") == "1":
            limited = (values.get("accepted_under_policy") == "1"
                       and values.get("loaded_signal_coverage_complete") == "0"
                       and int(values["partially_unannotated_drivers"]) > 0
                       and 0 < int(values["partially_unannotated_nets"]) <= int(values["max_partial_nets"]) <= 1
                       and 0 < int(values["unannotated_load_nodes"]) <= int(values["max_missing_load_nodes"]) <= 8)
        if not complete and not limited:
            errors.append("RC coverage is neither complete nor within explicit limited-missing allowance")
        if int(values["unannotated_drivers"]) != sum(int(values[key]) for key in
                ("no_load", "ideal_clock_with_loads", "signal_with_loads", "unresolved")):
            errors.append("inconsistent annotation classification counts")
    except (OSError, ValueError, KeyError) as exc:
        errors.append(f"missing/malformed SPEF coverage: {exc}")
    try:
        log = Path(log_path).read_text(errors="replace")
        if re.search(r"STA-(?:1647|1648|1649|1650|1651|1652|1656)\b|\[ERROR\b|^Error:", log, re.M):
            errors.append("SPEF name/connectivity warning or native error")
        if "GENERAL_REASSIGN_FINAL_STA_COMPLETE" not in log:
            errors.append("missing successful final STA marker")
    except OSError as exc:
        errors.append(f"missing STA log: {exc}")
    return {"passed": not errors, "coverage": values, "errors": errors,
            "fully_annotated": values.get("loaded_signal_coverage_complete") == "1",
            "limited_missing_accepted": not errors and values.get("limited_missing_accepted") == "1",
            "source": str(path), "log": str(log_path)}


def route_coverage(data: dict[str, Any]) -> dict[str, Any]:
    hbt_degree: dict[str, int] = {}
    for pins in data.get("hbt_pins", {}).values():
        for pin in pins.values():
            net = pin.get("net")
            if net:
                hbt_degree[net] = hbt_degree.get(net, 0) + 1
    # A single dangling driver or port has no physical segment to route. A
    # net with an HBT side counts that side as an endpoint even though HBT
    # pins are emitted in their own inventory records.
    signal = [
        name for name, net in data["nets"].items()
        if net["sigtype"] == "SIGNAL" and len(net.get("pins", ())) + hbt_degree.get(name, 0) >= 2
    ]
    routed = [name for name in signal if data.get("wire_status", {}).get(name) is True]
    missing = sorted(set(signal) - set(routed))
    ignored = sum(1 for name, net in data["nets"].items() if net["sigtype"] == "SIGNAL" and name not in signal)
    return {"signal_net_count": len(signal), "routed_signal_net_count": len(routed), "coverage_fraction": len(routed) / len(signal) if signal else 1.0, "missing_signal_nets": missing[:128], "missing_signal_net_count": len(missing), "ignored_single_pin_signal_net_count": ignored, "complete": not missing}


def compare_routed_state(frozen: dict[str, Any], routed: dict[str, Any]) -> dict[str, Any]:
    errors: list[str] = []
    if set(frozen["instances"]) != set(routed["instances"]):
        errors.append("all instance set changed after routing")
    for name in sorted(set(frozen["instances"]) & set(routed["instances"])):
        left, right = frozen["instances"][name], routed["instances"][name]
        for field in ("master", "xy", "orient"):
            if left.get(field) != right.get(field):
                errors.append(f"routing changed {field} for {name}")
    frozen_ordinary = {name for name, instance in frozen["instances"].items() if not is_hbt(instance)}
    routed_ordinary = {name for name, instance in routed["instances"].items() if not is_hbt(instance)}
    if frozen_ordinary != routed_ordinary:
        errors.append("ordinary instance set changed after routing")
    if logical_signature(frozen) != logical_signature(routed):
        errors.append("logical endpoint connectivity changed after routing")
    return {"passed": not errors, "errors": errors, "all_instance_set_equal": set(frozen["instances"]) == set(routed["instances"]), "ordinary_instance_set_equal": frozen_ordinary == routed_ordinary, "all_master_geometry_orientation_equal": not any("routing changed" in error for error in errors), "ordinary_master_geometry_orientation_equal": not any("routing changed" in error for error in errors), "logical_signature_equal": logical_signature(frozen) == logical_signature(routed)}


def endpoint_audit(sta_dir: Path) -> dict[str, Any]:
    sta_dir = Path(sta_dir)
    meta: dict[str, int] = {}
    meta_path = sta_dir / "endpoint_meta.tsv"
    if meta_path.exists():
        for line in meta_path.read_text(encoding="utf-8").splitlines():
            key, value = line.split("\t", 1)
            meta[key] = int(value)
    metrics = read_metrics(sta_dir / "metrics.tsv") if (sta_dir / "metrics.tsv").exists() else {}
    required = {"native_endpoint_count", "enumerated_endpoint_count", "max_constrained_unique_endpoints", "min_constrained_unique_endpoints"}
    complete = required <= set(meta) and meta["native_endpoint_count"] == meta["enumerated_endpoint_count"] and meta.get("max_path_ends", 0) == meta.get("max_constrained_unique_endpoints", -1) and meta.get("min_path_ends", 0) == meta.get("min_constrained_unique_endpoints", -1)
    return {"complete": complete, "meta": meta, "metrics_present": all(metrics.get(key) is not None for key in ("setup_tns_ns", "setup_wns_ns", "hold_tns_ns", "hold_wns_ns")), "endpoint_rows": {mode: len(rows) for mode, rows in endpoint_rows(sta_dir / "endpoints.tsv").items()} if (sta_dir / "endpoints.tsv").exists() else {}}


def repeat_timing_difference(primary: dict[str, Any], repeat: dict[str, Any], tolerance_ns: float) -> dict[str, Any]:
    keys = ("setup_tns_ns", "setup_wns_ns", "setup_worst_slack_ns")
    differences = {}
    errors = []
    for key in keys:
        left, right = primary.get(key), repeat.get(key)
        if left is None or right is None:
            errors.append(f"missing repeat metric: {key}")
            continue
        differences[key] = abs(float(left) - float(right))
        if differences[key] > tolerance_ns:
            errors.append(f"repeat difference exceeds tolerance: {key}")
    return {"passed": not errors, "tolerance_ns": tolerance_ns, "max_difference_ns": max(differences.values(), default=None), "differences_ns": differences, "errors": errors}


def parse_drc_count(path: Path) -> dict[str, Any]:
    path = Path(path)
    if not path.exists():
        return {"available": False, "total": None, "source": str(path)}
    text = path.read_text(encoding="utf-8", errors="replace")
    count = len(re.findall(r"^violation type:", text, re.M | re.I))
    return {"available": True, "total": count, "source": str(path), "diagnostic_only": True}


def _cell_blocks(text: str) -> dict[str, str]:
    blocks: dict[str, str] = {}
    pattern = re.compile(r"\bcell\s*\(\s*([^()]+?)\s*\)\s*\{")
    for match in pattern.finditer(text):
        depth = 1
        index = match.end()
        while index < len(text) and depth:
            if text[index] == "{":
                depth += 1
            elif text[index] == "}":
                depth -= 1
            index += 1
        if depth == 0:
            blocks[match.group(1).strip()] = text[match.end():index - 1]
    return blocks


def _library_pg_pins(text: str) -> set[str]:
    """Return supply pins represented by Liberty pg_pin blocks."""
    return {
        match.group(1).strip()
        for match in re.finditer(r"\bpg_pin\s*\(\s*([^()]+?)\s*\)\s*\{", text)
    }


def _liberty_pin_present(body: str, pin: str) -> bool:
    """Accept scalar Liberty pins and bit pins covered by a Liberty bus."""
    names = [pin]
    if "[" in pin:
        names.append(pin.split("[", 1)[0])
    for name in names:
        if re.search(r"\b(?:pin|bus)\s*\(\s*" + re.escape(name) + r"\s*\)", body):
            return True
    return False


def liberty_coverage(lib_paths: list[Path], actual_data: dict[str, Any] | None = None) -> dict[str, Any]:
    required = [f"INV_X{drive}_upper" for drive in (1, 2, 4, 8, 16, 32)]
    joined = "\n".join(Path(path).read_text(encoding="utf-8", errors="strict") for path in lib_paths)
    blocks = _cell_blocks(joined)
    library_pg_pins = _library_pg_pins(joined)
    present = {cell: cell in blocks for cell in required}
    actual_masters = sorted({inst["master"] for inst in (actual_data or {}).get("instances", {}).values() if not is_hbt(inst)})
    missing_masters = [master for master in actual_masters if master not in blocks]
    missing_pins: dict[str, list[str]] = {}
    for master in actual_masters:
        # Nangate's Liberty expresses VDD/VSS through voltage_map and omits
        # them as per-cell pin blocks.  Require every actual signal/timing pin
        # while treating DB power/ground pins as library-level supply data.
        expected_pins = sorted(
            pin for pin, info in (actual_data or {}).get("masters", {}).get(master, {}).get("pins", {}).items()
            if str(info.get("io", "")).upper() not in {"POWER", "GROUND"} and pin not in library_pg_pins
        )
        body = blocks.get(master, "")
        absent = [pin for pin in expected_pins if not _liberty_pin_present(body, pin)]
        if absent:
            missing_pins[master] = absent
    complete = all(present.values()) and not missing_masters and not missing_pins
    return {"required_upper_inverters": required, "present": present, "library_pg_pins": sorted(library_pg_pins), "actual_masters_checked": len(actual_masters), "missing_actual_masters": missing_masters[:128], "missing_actual_pin_coverage": missing_pins, "complete": complete, "lib_count": len(lib_paths)}
