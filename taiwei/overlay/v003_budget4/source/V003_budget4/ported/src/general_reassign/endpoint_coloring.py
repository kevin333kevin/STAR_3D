"""Fresh-B endpoint-path joint tier coloring with held-driver controls.

Four bounded path contexts each produce a held-anchor control and a joint
driver/receiver assignment.  All eight descriptors are generated before any
native measurement.  Liberty scores are explicitly hypothetical.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

from .common import digest
from .endpoint_coloring_helper import evaluate_context
from .inventory import component_groups, is_hbt, tier
from .joint_row_assignment import _fixed
from .native_repair import build_descriptor
from .row_geometry import choose_orientation, dimensions
from .topology import paired_master


SLOTS = ("H0", "J0", "H1", "J1", "H2", "J2", "H3", "J3")


class HostBudgetExceeded(RuntimeError):
    def __init__(self, resource, observed, cap):
        super().__init__(f"{resource}={observed} exceeds host cap {cap}")
        self.resource = resource
        self.observed = int(observed)
        self.cap = int(cap)


def _bounded(options, key, default, ceiling):
    value = int(options.get(key, default))
    if value < 1 or value > ceiling:
        raise ValueError(f"{key} must be in [1,{ceiling}]")
    return value


def _failure(slot, reason, detail=None):
    role = "held_anchor" if slot[0] == "H" else "joint_release"
    value = {
        "family": "endpoint_coloring", "targets": {},
        "lane": "wns" if int(slot[1]) < 2 else "tns", "lane_score": 0.0,
        "source": "current_invocation_fresh_B_endpoint_path_domain",
        "rationale": "charged bounded endpoint-coloring host failure",
        "endpoint_coloring_evidence": {
            "schema": "general_reassign_endpoint_coloring_evidence_v1",
            "slot": slot, "context": int(slot[1]), "role": role,
            "fixed_B_reconstruction": True,
            "same_invocation_routed_feedback": False,
            "hypothetical_model_is_not_native_timing": True,
        },
        "host_failure": {"reason": reason, "detail": detail,
                         "consumes_attempt": True,
                         "bounded_failure_not_impossibility": True},
    }
    token = digest(value)
    return {**value, "candidate_id": "c_" + token[:20],
            "descriptor_digest": token}


def _run_helper(request, *, memory_mib, cpu_seconds, wall_seconds,
                max_io_bytes):
    if not Path("/usr/bin/prlimit").exists():
        raise RuntimeError("/usr/bin/prlimit is required")
    with tempfile.TemporaryDirectory(prefix="endpoint_coloring_") as directory:
        source = Path(directory) / "request.json"
        destination = Path(directory) / "result.json"
        encoded = json.dumps(request, separators=(",", ":"))
        input_bytes = len(encoded.encode())
        if input_bytes > int(max_io_bytes):
            raise HostBudgetExceeded("helper_input_bytes", input_bytes,
                                     int(max_io_bytes))
        source.write_text(encoded)
        command = ["/usr/bin/prlimit", f"--as={int(memory_mib) * 2**20}",
                   f"--cpu={int(cpu_seconds)}", "--", sys.executable,
                   "-m", "general_reassign.endpoint_coloring_helper",
                   str(source), str(destination)]
        environment = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[1])}
        try:
            completed = subprocess.run(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, text=True, timeout=float(wall_seconds),
                check=False, env=environment)
        except subprocess.TimeoutExpired as exc:
            raise HostBudgetExceeded("helper_wall_seconds",
                                     int(wall_seconds) + 1,
                                     int(wall_seconds)) from exc
        if completed.returncode == 73:
            cap = int(memory_mib) * 2**20
            raise HostBudgetExceeded("helper_address_space_bytes", cap + 1, cap)
        if completed.returncode < 0 and -completed.returncode in {
                signal.SIGXCPU, signal.SIGKILL}:
            raise HostBudgetExceeded("helper_cpu_seconds",
                                     int(cpu_seconds) + 1, int(cpu_seconds))
        if completed.returncode != 0 or not destination.exists():
            detail = (completed.stderr or "").strip()[-2048:]
            raise RuntimeError(
                f"endpoint-coloring helper failed rc={completed.returncode}: {detail}")
        if destination.stat().st_size > int(max_io_bytes):
            raise HostBudgetExceeded("helper_output_bytes",
                                     destination.stat().st_size,
                                     int(max_io_bytes))
        return json.loads(destination.read_text())


def _checked_library_bytes(paths, cap):
    total = 0
    for item in paths:
        path = Path(item)
        if not path.is_file():
            raise RuntimeError(f"endpoint-coloring Liberty input unavailable: {path}")
        total += path.stat().st_size
        if total > cap:
            raise HostBudgetExceeded("model_library_bytes", total, cap)
    return total


def _pin_name(point):
    value = point.get("pin", "")
    return value.rsplit("/", 1)[1] if "/" in value else value


def _instance_name(point):
    value = point.get("pin", "")
    return value.rsplit("/", 1)[0] if "/" in value else None


def _cap_query(master, pin):
    value = {"master": master, "pin": pin, "transition": None}
    return {**value, "query_id": "cap_" + digest(value)[:20]}


def _arc_query(master, left, right):
    value = {"master": master, "input_pin": _pin_name(left),
             "output_pin": _pin_name(right),
             "output_transition": right["polarity"],
             "input_slew_ns": float(left["slew_ns"])}
    return {**value, "query_id": "arc_" + digest(value)[:20]}


def _paired_info(data, name, suffixes, eligible, protected):
    instance = data["instances"].get(name)
    if (instance is None or name not in eligible or name in protected
            or is_hbt(instance) or instance.get("sequential")
            or instance.get("block") or instance.get("dont_touch")):
        return None
    try:
        paired = paired_master(instance["master"], suffixes)
    except (KeyError, ValueError):
        return None
    if not paired or paired == instance["master"] or paired not in data["masters"]:
        return None
    return paired


def _hbt_inputs(data, suffixes):
    """Return an unambiguous HBT input master/pin for each driver tier."""
    result = {}
    for name, instance in data["instances"].items():
        if not is_hbt(instance):
            continue
        for net_name in data.get("hbt_pins", {}).get(name, {}).values():
            physical = net_name.get("net")
            if physical not in data["nets"]:
                continue
            hbt_pin = next((pin for pin in data["nets"][physical]["pins"]
                            if pin["kind"] == "I" and pin["name"] == name
                            and pin.get("io") == "INPUT"), None)
            driver = next((pin for pin in data["nets"][physical]["pins"]
                           if pin.get("io") == "OUTPUT" and pin["kind"] == "I"
                           and not is_hbt(data["instances"].get(
                               pin["name"], {}))), None)
            if hbt_pin is None or driver is None:
                continue
            driver_tier = tier(data["instances"][driver["name"]]["master"],
                               suffixes)
            record = (instance["master"], hbt_pin["pin"])
            if driver_tier in result and result[driver_tier] != record:
                result[driver_tier] = None
            else:
                result[driver_tier] = record
    return result


def _validate_bounds(data, paths, endpoint_slacks, limits):
    values = {
        "inventory_instances": len(data["instances"]),
        "rows": len(data.get("rows", ())), "nets": len(data["nets"]),
        "net_pins": sum(len(net.get("pins", ()))
                        for net in data["nets"].values()),
        "endpoint_table": len(endpoint_slacks), "input_paths": len(paths),
    }
    caps = {
        "inventory_instances": limits["max_inventory_instances"],
        "rows": limits["max_rows"], "nets": limits["max_nets"],
        "net_pins": limits["max_net_pins"],
        "endpoint_table": limits["max_endpoint_table"],
        "input_paths": limits["max_input_paths"],
    }
    for key, value in values.items():
        if value > caps[key]:
            raise HostBudgetExceeded(key, value, caps[key])


def _representative_paths(paths, endpoint_slacks, cap):
    """Stratify fresh-B reports into worst, near-zero, and broad groups."""
    eligible = [path for path in paths if path.get("mode") == "max"
                and path.get("endpoint") in endpoint_slacks
                and math.isfinite(float(endpoint_slacks[path["endpoint"]]))]

    def slack(path):
        return float(path.get("slack_ns", endpoint_slacks[path["endpoint"]]))

    def identity(path):
        return digest({"endpoint": path.get("endpoint"),
                       "group": path.get("group"),
                       "start": path.get("startpoint_description"),
                       "points": [row.get("pin") for row in path.get("points", ())]})

    worst = sorted(eligible, key=lambda row: (
        slack(row), row.get("endpoint", ""), identity(row)))
    near = sorted(eligible, key=lambda row: (
        abs(slack(row)), slack(row), row.get("endpoint", ""), identity(row)))
    buckets = defaultdict(list)
    for row in eligible:
        key = (row.get("group", ""), row.get("startpoint_description", ""))
        buckets[key].append(row)
    for rows in buckets.values():
        rows.sort(key=lambda row: (slack(row), row.get("endpoint", ""),
                                   identity(row)))
    breadth = []
    for offset in range(max((len(rows) for rows in buckets.values()), default=0)):
        for key in sorted(buckets):
            if offset < len(buckets[key]):
                breadth.append(buckets[key][offset])

    chosen, seen = [], set()
    quota = max(1, int(cap) // 4)

    def add(rows, limit):
        target = min(int(limit), int(cap))
        if len(chosen) >= target:
            return
        for row in rows:
            if len(chosen) >= target:
                break
            token = identity(row)
            if token in seen:
                continue
            seen.add(token)
            chosen.append(row)

    add(worst, min(cap, quota))
    add(near, min(cap, len(chosen) + quota))
    add(breadth, min(cap, len(chosen) + quota))
    add(worst, cap)
    return chosen, {"eligible_paths": len(eligible),
                    "selected_paths": len(chosen),
                    "selected_negative": sum(slack(row) < 0 for row in chosen),
                    "selected_nonnegative": sum(slack(row) >= 0 for row in chosen),
                    "selection": "worst_near_zero_group_breadth_then_worst_fill"}


def _domain(data, paths, endpoint_slacks, *, suffixes, eligible, protected,
            limits):
    _validate_bounds(data, paths, endpoint_slacks, limits)
    groups = component_groups(data)
    if len(groups) > limits["max_component_groups"]:
        raise HostBudgetExceeded("component_groups", len(groups),
                                 limits["max_component_groups"])
    terminals = sum(len(group["endpoints"]) for group in groups)
    if terminals > limits["max_component_terminals_total"]:
        raise HostBudgetExceeded("component_terminals", terminals,
                                 limits["max_component_terminals_total"])
    endpoint_group = {}
    groups_by_name = defaultdict(set)
    supported_groups = {}
    excluded_large_groups = 0
    for group in groups:
        if len(group["endpoints"]) > limits["component_terminal_cap"]:
            excluded_large_groups += 1
            continue
        supported_groups[group["key"]] = group
        for endpoint in group["endpoints"]:
            endpoint_group[(endpoint["kind"], endpoint["name"],
                            endpoint.get("pin", ""))] = group
            if endpoint["kind"] == "I":
                groups_by_name[endpoint["name"]].add(group["key"])
    hbt_inputs = _hbt_inputs(data, suffixes)
    arc_queries, cap_queries = {}, {}
    outputs, retained_paths = [], []
    candidates, representative_counts = _representative_paths(
        paths, endpoint_slacks, limits["max_representative_paths"])
    stage_total = 0
    for path_index, path in enumerate(candidates):
        path_id = "path_" + digest({"index": path_index,
            "endpoint": path["endpoint"], "group": path.get("group"),
            "points": [point.get("pin") for point in path.get("points", ())]})[:20]
        stage_ids = []
        required_ordinary_arc_occurrences = set()
        modeled_ordinary_arc_occurrences = set()
        complete_path_scan = True
        for point_index, (left, right) in enumerate(zip(
                path.get("points", ()), path.get("points", ())[1:])):
            name = _instance_name(right)
            if name is None or name != _instance_name(left):
                continue
            ordinary = data["instances"].get(name)
            if (ordinary is None or is_hbt(ordinary)
                    or ordinary.get("sequential")):
                continue
            occurrence = (point_index, name, _pin_name(left), _pin_name(right))
            # Recognize every ordinary same-instance input/output occurrence
            # before checking whether its measurement and model inputs exist.
            # Missing pin metadata is conservative: it remains required but
            # cannot enter the modeled set below.
            required_ordinary_arc_occurrences.add(occurrence)
            master_pins = data["masters"].get(
                ordinary.get("master"), {}).get("pins", {})
            left_pin = master_pins.get(_pin_name(left), {})
            right_pin = master_pins.get(_pin_name(right), {})
            if (left_pin.get("io") != "INPUT"
                    or right_pin.get("io") != "OUTPUT"
                    or left.get("slew_ns") is None
                    or right.get("load_ff") is None
                    or not math.isfinite(float(left["slew_ns"]))
                    or not math.isfinite(float(right["load_ff"]))):
                continue
            group = endpoint_group.get(("I", name, _pin_name(right)))
            if group is None or group["key"] not in supported_groups:
                continue
            drivers = [row for row in group["endpoints"]
                       if row.get("io") == "OUTPUT"]
            if (len(drivers) != 1 or drivers[0]["kind"] != "I"
                    or drivers[0]["name"] != name
                    or drivers[0].get("pin") != _pin_name(right)
                    or any(row["kind"] == "B" for row in group["endpoints"])):
                continue
            driver = data["instances"].get(name)
            if driver is None or is_hbt(driver):
                continue
            driver_master = driver["master"]
            driver_tier = tier(driver_master, suffixes)
            paired_driver = _paired_info(data, name, suffixes,
                                         eligible, protected)
            paired_tier = (tier(paired_driver, suffixes)
                           if paired_driver else driver_tier)
            b_query = _arc_query(driver_master, left, right)
            arc_queries[b_query["query_id"]] = b_query
            paired_query = None
            if paired_driver:
                paired_query = _arc_query(paired_driver, left, right)
                arc_queries[paired_query["query_id"]] = paired_query
            receivers = []
            for endpoint in group["endpoints"]:
                if endpoint.get("io") != "INPUT" or endpoint["kind"] != "I":
                    continue
                instance = data["instances"].get(endpoint["name"])
                if instance is None or is_hbt(instance):
                    continue
                before_master = instance["master"]
                before_tier = tier(before_master, suffixes)
                before_q = _cap_query(before_master, endpoint["pin"])
                cap_queries[before_q["query_id"]] = before_q
                paired = _paired_info(data, endpoint["name"], suffixes,
                                      eligible, protected)
                after_tier = tier(paired, suffixes) if paired else before_tier
                after_q = (_cap_query(paired, endpoint["pin"])
                           if paired else before_q)
                cap_queries[after_q["query_id"]] = after_q
                receivers.append({
                    "name": endpoint["name"], "pin": endpoint["pin"],
                    "before_master": before_master,
                    "after_master": paired or before_master,
                    "before_tier": before_tier, "after_tier": after_tier,
                    "before_cap_query_id": before_q["query_id"],
                    "after_cap_query_id": after_q["query_id"],
                    "movable": bool(paired), "movable_in_context": False,
                })
            if not receivers:
                continue
            required_tiers = {driver_tier}
            direct_interconnect = data.get("interconnect_model") == "taiwei_signal_nets"
            if paired_driver:
                required_tiers.add(paired_tier)
            if direct_interconnect:
                required_tiers = set()
            hbt_query_ids = {}
            for tier_name in sorted(required_tiers):
                hbt = hbt_inputs.get(tier_name)
                if hbt:
                    query = _cap_query(*hbt)
                    cap_queries[query["query_id"]] = query
                    hbt_query_ids[tier_name] = query["query_id"]
            stage_id = "stage_" + digest({"path": path_id,
                "point": point_index, "driver": name,
                "input": _pin_name(left), "output": _pin_name(right),
                "transition": right["polarity"]})[:20]
            debt = max(0.0, -float(path.get(
                "slack_ns", endpoint_slacks[path["endpoint"]])))
            outputs.append({
                "stage_id": stage_id, "path_id": path_id,
                "endpoint": path["endpoint"], "path_group": path.get("group", ""),
                "group_key": group["key"], "driver": name,
                "driver_master": driver_master, "driver_tier": driver_tier,
                "paired_driver_master": paired_driver,
                "paired_driver_tier": paired_tier,
                "driver_movable": bool(paired_driver),
                "input_pin": _pin_name(left), "output_pin": _pin_name(right),
                "output_transition": right["polarity"],
                "input_slew_ns": float(left["slew_ns"]),
                "native_output_load_ff": float(right["load_ff"]),
                "native_cell_increment_ns": float(right.get("delay_ns", 0.0)),
                "b_arc_query_id": b_query["query_id"],
                "paired_arc_query_id": (paired_query["query_id"]
                                        if paired_query else None),
                "hbt_cap_query_ids": hbt_query_ids,
                "required_hbt_tiers": sorted(required_tiers),
                "interconnect_model": data.get("interconnect_model", "open3dbench_hbt"),
                "receivers": receivers, "path_debt_ns": debt,
            })
            stage_ids.append(stage_id)
            modeled_ordinary_arc_occurrences.add(occurrence)
            stage_total += 1
            if stage_total >= limits["max_path_stages"]:
                complete_path_scan = False
                break
        if stage_ids:
            retained_paths.append({
                "path_id": path_id, "endpoint": path["endpoint"],
                "group": path.get("group", ""),
                "baseline_slack_ns": float(path.get(
                    "slack_ns", endpoint_slacks[path["endpoint"]])),
                # The endpoint table is the fresh-B reference even when this
                # bounded path reserve does not contain its worst alternative.
                "endpoint_baseline_slack_ns": float(
                    endpoint_slacks[path["endpoint"]]),
                "stage_ids": stage_ids,
                "ordinary_arc_occurrences": len(
                    required_ordinary_arc_occurrences),
                "modeled_ordinary_arc_occurrences": len(
                    modeled_ordinary_arc_occurrences),
                "complete_arc_occurrence_support": (
                    complete_path_scan
                    and modeled_ordinary_arc_occurrences
                        == required_ordinary_arc_occurrences),
                "startpoint": path.get("startpoint_description", ""),
                "endpoint_description": path.get("endpoint_description", ""),
            })
        if stage_total >= limits["max_path_stages"]:
            break
    return {"outputs": outputs, "paths": retained_paths,
            "arc_queries": list(arc_queries.values()),
            "cap_queries": list(cap_queries.values()),
            "groups_by_name": groups_by_name,
            "bounds": {"input_paths": len(paths),
                       "representative_paths": len(retained_paths),
                       "complete_representative_paths": sum(
                           bool(row.get("complete_arc_occurrence_support"))
                           for row in retained_paths),
                       "incomplete_representative_paths": sum(
                           not bool(row.get("complete_arc_occurrence_support"))
                           for row in retained_paths),
                       "modeled_arc_occurrences": len(outputs),
                       "component_groups": len(groups),
                       "complete_component_terminals": terminals,
                       "excluded_large_groups": excluded_large_groups,
                       **representative_counts}}


def _select_paths(domain, index, limits):
    paths = domain["paths"]
    by_stage = {row["stage_id"]: row for row in domain["outputs"]}
    def movable_count(row):
        return sum(
            int(by_stage[stage]["driver_movable"])
            + sum(int(receiver["movable"])
                  for receiver in by_stage[stage]["receivers"])
            for stage in row["stage_ids"])
    endpoint_debt = {row["endpoint"]: max(0.0, -row["baseline_slack_ns"])
                     for row in paths}
    worst = sorted(paths, key=lambda row: (
        row["baseline_slack_ns"], row["endpoint"], row["path_id"]))
    if index == 0:
        endpoints = []
        for row in worst:
            if row["endpoint"] not in endpoints:
                endpoints.append(row["endpoint"])
            if len(endpoints) == 4:
                break
        pool = sorted(paths, key=lambda row: (
            row["endpoint"] not in endpoints, endpoints.index(row["endpoint"])
            if row["endpoint"] in endpoints else len(endpoints),
            row["baseline_slack_ns"], row["path_id"]))
    elif index == 1:
        group_endpoints = defaultdict(set)
        for row in paths:
            for stage_id in row["stage_ids"]:
                group_endpoints[by_stage[stage_id]["group_key"]].add(row["endpoint"])
        shared = sorted(group_endpoints, key=lambda key: (
            -len(group_endpoints[key]),
            -sum(endpoint_debt.get(ep, 0.0) for ep in group_endpoints[key]), key))
        focus = set(shared[:8])
        pool = sorted(paths, key=lambda row: (
            -sum(by_stage[stage]["group_key"] in focus for stage in row["stage_ids"]),
            -movable_count(row), row["baseline_slack_ns"], row["path_id"]))
    elif index == 2:
        # Round-robin endpoint and path-group breadth.
        pool = sorted(paths, key=lambda row: (
            row["group"], -movable_count(row), row["endpoint"],
            row["baseline_slack_ns"],
            row["path_id"]))
    else:
        # Stress endpoints nearest zero, including slightly positive competitors.
        pool = sorted(paths, key=lambda row: (
            abs(row["baseline_slack_ns"]), row["baseline_slack_ns"],
            row["endpoint"], row["path_id"]))
    chosen, endpoints, stages = [], set(), 0
    seen = set()
    for row in pool + worst:
        if row["path_id"] in seen:
            continue
        if movable_count(row) == 0:
            continue
        new_endpoint = row["endpoint"] not in endpoints
        if new_endpoint and len(endpoints) >= limits["endpoints_per_context"]:
            continue
        remaining = limits["arcs_per_context"] - stages
        if remaining <= 0:
            break
        # A partial path cannot establish an endpoint improvement and becomes
        # a frozen-B alternative in the scorer.  Reserve only complete paths;
        # a later shorter path may still fit the remaining bounded context.
        if len(row["stage_ids"]) > remaining:
            continue
        stage_ids = row["stage_ids"]
        if not stage_ids:
            continue
        chosen.append({**row, "stage_ids": stage_ids,
                       "truncated_by_context_arc_cap": False,
                       "complete_arc_occurrence_support": bool(
                           row.get("complete_arc_occurrence_support"))})
        seen.add(row["path_id"])
        endpoints.add(row["endpoint"])
        stages += len(stage_ids)
        if len(chosen) >= limits["paths_per_context"]:
            break
    return chosen


def _contexts(domain, limits):
    by_stage = {row["stage_id"]: row for row in domain["outputs"]}
    contexts = []
    for index in range(4):
        paths = _select_paths(domain, index, limits)
        selected_ids = {stage for path in paths for stage in path["stage_ids"]}
        outputs = [deepcopy(row) for row in domain["outputs"]
                   if row["stage_id"] in selected_ids]
        variables = {}
        all_component_movable = set()
        component_sets = defaultdict(set)
        for output in outputs:
            debt_weight = max(output["path_debt_ns"], 1e-6)
            if output["driver_movable"]:
                all_component_movable.add(output["driver"])
                row = variables.setdefault(output["driver"], {
                    "name": output["driver"], "path_debt_weight": 0.0,
                    "arc_weight": 0.0,
                    "unknown_incident_components": max(
                        0, len(domain["groups_by_name"].get(output["driver"], ())) - 1),
                    "is_supported_driver": True})
                # The same cell can first enter the union as a receiver on an
                # earlier stage.  Preserve its later driver role explicitly.
                row["is_supported_driver"] = True
                row["driver_cell_increment_ns"] = max(
                    row.get("driver_cell_increment_ns", 0.0),
                    max(0.0, output["native_cell_increment_ns"]))
                row["path_debt_weight"] += debt_weight
                row["arc_weight"] += max(0.0, output["native_cell_increment_ns"])
                component_sets[output["group_key"]].add(output["driver"])
            for receiver in output["receivers"]:
                if not receiver["movable"]:
                    continue
                all_component_movable.add(receiver["name"])
                row = variables.setdefault(receiver["name"], {
                    "name": receiver["name"], "path_debt_weight": 0.0,
                    "arc_weight": 0.0,
                    "unknown_incident_components": max(
                        0, len(domain["groups_by_name"].get(receiver["name"], ())) - 1),
                    "is_supported_driver": False})
                row["path_debt_weight"] += debt_weight
                row["arc_weight"] += abs(float(output["native_output_load_ff"]))
                component_sets[output["group_key"]].add(receiver["name"])
        ranked = sorted(variables.values(), key=lambda row: (
            -row["path_debt_weight"], -row["arc_weight"],
            row["unknown_incident_components"], row["name"]))
        # Extra near-critical paths may otherwise crowd out the original
        # worst-path move variables.  Reserve a bounded core from the first
        # 128 whole-path arcs, then add variables from the expanded context.
        core_limits = {**limits, "arcs_per_context": min(
            limits["core_arc_reserve"], limits["arcs_per_context"])}
        core_stage_ids = {stage for path in _select_paths(
            domain, index, core_limits) for stage in path["stage_ids"]}
        core_names = set()
        for output in outputs:
            if output["stage_id"] not in core_stage_ids:
                continue
            if output["driver_movable"]:
                core_names.add(output["driver"])
            core_names.update(receiver["name"] for receiver in
                output["receivers"] if receiver["movable"])
        core_ranked = [row for row in ranked if row["name"] in core_names]
        core_cap = min(limits["core_variable_reserve"],
                       limits["variables_per_context"])
        # Retain supported critical drivers for both the held and joint arms.
        driver_rows = [row for row in core_ranked
                       if row["is_supported_driver"]][
                           :min(limits["core_driver_reserve"], core_cap)]
        driver_names = {row["name"] for row in driver_rows}
        core_order = (driver_rows + [row for row in core_ranked
                                    if row["name"] not in driver_names])[:core_cap]
        core_kept = {row["name"] for row in core_order}
        # A deep serial cell-delay chain can become the next WNS bottleneck
        # after the leading path improves.  Reserve its largest movable
        # driver arcs across the full whole-path context before broad fill.
        delay_rows = sorted((row for row in ranked
                             if row["is_supported_driver"]
                             and row["name"] not in core_kept), key=lambda row: (
                                 -row.get("driver_cell_increment_ns", 0.0),
                                 -row["path_debt_weight"], row["name"]))[
                                     :min(limits.get("delay_driver_reserve", 0),
                                          limits["variables_per_context"]
                                          - len(core_order))]
        reserved = core_kept | {row["name"] for row in delay_rows}
        ordered = (core_order + delay_rows + [row for row in ranked
                                               if row["name"] not in reserved])[
                                     :limits["variables_per_context"]]
        allowed = {row["name"] for row in ordered}
        for output in outputs:
            output["driver_movable"] = (output["driver_movable"]
                                         and output["driver"] in allowed)
            for receiver in output["receivers"]:
                receiver["movable_in_context"] = (receiver["movable"]
                                                    and receiver["name"] in allowed)
        anchors = [row["name"] for row in driver_rows[
            :limits["anchors_per_context"]]]
        contexts.append({
            "context": index, "lane": "wns" if index < 2 else "tns",
            "paths": paths, "outputs": outputs, "variables": ordered,
            "anchors": anchors,
            "all_component_movable_cells": sorted(all_component_movable),
            "component_variable_sets": [sorted(names & allowed)
                                        for _, names in sorted(component_sets.items())
                                        if len(names & allowed) > 1],
            "selection_policy": ("worst_endpoint_alternatives" if index == 0
                else "shared_debt_cone" if index == 1
                else "broad_debt_coverage" if index == 2
                else "near_critical_competition"),
        })
    return contexts


def _filter_geometry_domains(data, contexts, *, suffixes, protected,
                             displacement_cap_um, options):
    """Keep row-compatible moves; occupancy is resolved by native two-die DPL.

    The deployed endpoint-coloring arm defers placement.  A vacant B site is
    therefore not a prerequisite for trying a tier move: ordinary cells on
    either destination die may overlap temporarily before OpenDP legalizes
    that die.  This check only bounds row/site/orientation/core/displacement;
    capacity and the final overlap-free physical audit remain independent.
    """
    budget = round(float(displacement_cap_um if displacement_cap_um is not None
                         else options.get("search_radius_um", 50))
                   * int(data["dbu"]))
    rows = int(options.get("geometry_max_rows", 32))
    slots = int(options.get("geometry_max_slots", 32))
    scan = int(options.get("row_scan_cap", 512))
    diagnostics = []
    counts_cache = {}
    truncation_cache = {}
    for context in contexts:
        counts = {}
        truncation = {"row_scan": 0, "row_retention": 0,
                      "slot_retention": 0}
        for row in context["variables"]:
            name = row["name"]
            if name not in counts_cache:
                before = data["instances"][name]
                if _fixed(before, protected):
                    counts_cache[name] = 0
                    truncation_cache[name] = {key: 0 for key in truncation}
                else:
                    master_name = paired_master(before["master"], suffixes)
                    master = data["masters"][master_name]
                    compatible = []
                    for site_row in data["rows"]:
                        if site_row.get("site") != master.get("site"):
                            continue
                        orient = choose_orientation(
                            master, site_row, before["orient"], True)
                        if orient is None:
                            continue
                        size = dimensions(master, orient)
                        if size is None:
                            continue
                        width, height = size
                        if site_row.get("site_height") not in (None, height):
                            continue
                        y = int(site_row["box"][1])
                        vertical = abs(y - int(before["xy"][1]))
                        if vertical > budget:
                            continue
                        horizontal = budget - vertical
                        lo = max(int(site_row["box"][0]),
                                 int(before["xy"][0]) - horizontal)
                        hi = min(int(site_row["box"][2]) - width,
                                 int(before["xy"][0]) + horizontal)
                        pitch = max(1, int(site_row.get("spacing", 1)))
                        origin = int(site_row.get(
                            "origin", site_row["box"][:2])[0])
                        first = -((origin - lo) // pitch)
                        last = (hi - origin) // pitch
                        if first <= last:
                            compatible.append((vertical, site_row["name"],
                                               last - first + 1))
                    compatible.sort()
                    local = {key: 0 for key in truncation}
                    if len(compatible) > scan:
                        local["row_scan"] = len(compatible) - scan
                        compatible = compatible[:scan]
                    if len(compatible) > rows:
                        local["row_retention"] = len(compatible) - rows
                        compatible = compatible[:rows]
                    sites = sum(item[2] for item in compatible)
                    local["slot_retention"] = max(0, sites - slots)
                    counts_cache[name] = min(sites, slots)
                    truncation_cache[name] = local
            counts[name] = counts_cache[name]
            for key in truncation:
                truncation[key] += truncation_cache[name][key]
        before = len(context["variables"])
        context["variables"] = [
            {**row, "bounded_geometry_domain_size": counts.get(row["name"], 0)}
            for row in context["variables"] if counts.get(row["name"], 0) > 0]
        allowed = {row["name"] for row in context["variables"]}
        # Refill from the same pre-ranked driver list after bounded geometry
        # filtering.  A high-ranked driver with no legal row domain must not
        # erase the H/J ablation when lower-ranked supported drivers remain.
        context["anchors"] = [row["name"] for row in context["variables"]
                              if row.get("is_supported_driver")][:
                                  int(options.get("anchors_per_context", 6))]
        context["component_variable_sets"] = [
            [name for name in group if name in allowed]
            for group in context["component_variable_sets"]
            if len([name for name in group if name in allowed]) > 1]
        for output in context["outputs"]:
            output["driver_movable"] = (output["driver_movable"]
                                         and output["driver"] in allowed)
            for receiver in output["receivers"]:
                receiver["movable_in_context"] = (receiver["movable_in_context"]
                                                    and receiver["name"] in allowed)
        diagnostics.append({"context": context["context"],
                            "variables_before": before,
                            "variables_after": len(context["variables"]),
                            "domain_truncation": truncation,
                            "temporary_overlap_allowed_on_both_dies": True,
                            "occupancy_gate_applied": False})
    return diagnostics


def _compact_evaluation(evaluation):
    return {
        "score": evaluation.get("score"),
        "total_debt_ns": evaluation.get("total_debt_ns"),
        "added_debt_ns": evaluation.get("added_debt_ns"),
        "worst_debt_ns": evaluation.get("worst_debt_ns"),
        "total_relief_ns": evaluation.get("total_relief_ns"),
        "unknown_count": evaluation.get("unknown_count"),
        "endpoints": evaluation.get("endpoints", [])[:16],
        "paths": [{key: row.get(key) for key in (
            "path_id", "endpoint", "baseline_slack_ns",
            "endpoint_baseline_slack_ns",
            "conditional_path_delay_delta_ns", "hypothetical_slack_ns",
            "model_supported")} for row in evaluation.get("paths", [])[:32]],
        "stage_results": [{key: row.get(key) for key in (
            "stage_id", "supported", "driver_moved", "driver_tier_before",
            "driver_tier_after", "native_output_load_ff",
            "hypothetical_output_load_ff", "conditional_delay_delta_ns",
            "unknown_reason", "unchanged_unsupported_model")}
            for row in evaluation.get("stage_results", [])[:128]],
        "modeled_quantities_are_hypothetical": True,
    }


def _convert_descriptor(descriptor, *, slot, context, role, intent,
                        groups_by_name, solution):
    original = descriptor.pop("native_repair_evidence", {})
    donors = sorted(original.get("capacity_donors", ()))
    evaluation = evaluate_context(context, set(intent))
    affected = sorted({group for name in descriptor.get("targets", {})
                       for group in groups_by_name.get(name, ())})
    evidence = {
        "schema": "general_reassign_endpoint_coloring_evidence_v1",
        "slot": slot, "context": context["context"], "role": role,
        "context_selection_policy": context["selection_policy"],
        "lane": context["lane"],
        "electrical_intent": dict(sorted(intent.items())),
        "hard_retained_context_cells": sorted(
            set(context["all_component_movable_cells"]) - set(intent)),
        "critical_driver_anchors": context["anchors"],
        "held_anchor_cells": context["anchors"] if role == "held_anchor" else [],
        "released_anchor_cells": context["anchors"] if role == "joint_release" else [],
        "represented_endpoints": len({row["endpoint"] for row in context["paths"]}),
        "represented_paths": len(context["paths"]),
        "modeled_arc_occurrences": len(context["outputs"]),
        "context_variables": len(context["variables"]),
        "pre_capacity_solution": {
            "states_charged": solution.get("states_charged"),
            "state_cap": solution.get("state_cap"),
            "primary_solver": solution.get("selected_solver"),
            "actual_selected_solver": solution.get(
                "actual_selected_solver"),
            "coloring_states_charged": solution.get(
                "coloring_states_charged"),
            "frontier_states_charged": solution.get(
                "frontier_states_charged"),
            "frontier_complete": solution.get("frontier_complete"),
            "frontier_components": solution.get("frontier_components"),
            "frontier_strict_guarded_improvement": solution.get(
                "frontier_strict_guarded_improvement"),
            "all_children_charged": solution.get("all_children_charged"),
            "selected_alternative_index": solution.get(
                "selected_alternative_index"),
            "best_evaluation": _compact_evaluation(
                solution.get("best_evaluation", {})),
        },
        "pre_capacity_selected_intent_evaluation": _compact_evaluation(evaluation),
        "capacity_donors": donors,
        "complete_affected_component_ids": affected,
        "unmodeled_donor_components_are_unknown": bool(donors),
        "fixed_residual_wire_hypothesis": True,
        "fixed_input_slew_hypothesis": True,
        "hypothetical_model_is_not_native_timing": True,
        "native_load_slew_wire_and_cell_delay_measurement_required": True,
        "fixed_B_reconstruction": True,
        "same_invocation_routed_feedback": False,
        **{key: value for key, value in original.items()
           if key in {"ordinary_plan_identity", "planned_ordinary_cells",
                      "planned_collateral_cells", "bounded_geometry_failure",
                      "hard_retained_B_cells",
                      "defer_geometry_to_native_tier_dpl",
                      "temporary_overlap_allowed_on_both_dies",
                      "final_overlap_allowed"}},
    }
    descriptor["family"] = "endpoint_coloring"
    descriptor["source"] = "current_invocation_fresh_B_path_and_Liberty"
    descriptor["rationale"] = (
        "held critical-driver endpoint-path coloring control"
        if role == "held_anchor" else
        "joint critical-driver and receiver endpoint-path tier coloring")
    descriptor["endpoint_coloring_evidence"] = evidence
    if descriptor.get("explicit_ordinary_plan"):
        descriptor["explicit_ordinary_plan"]["solver"]["family"] = \
            "bounded_endpoint_coloring_joint_rows"
    value = {key: deepcopy(item) for key, item in descriptor.items()
             if key not in {"candidate_id", "descriptor_digest"}}
    token = digest(value)
    descriptor["candidate_id"] = "c_" + token[:20]
    descriptor["descriptor_digest"] = token
    return descriptor


def _anchor_partition_count(context, moved):
    moved = set(moved)
    anchors = set(context["anchors"])
    count = 0
    for output in context["outputs"]:
        if output["driver"] not in anchors:
            continue
        driver_tier = (output["paired_driver_tier"]
                       if output["driver"] in moved else output["driver_tier"])
        for receiver in output["receivers"]:
            if receiver["name"] not in anchors:
                continue
            receiver_tier = (receiver["after_tier"]
                             if receiver["name"] in moved
                             else receiver["before_tier"])
            before_cross = (output["driver_tier"] != receiver["before_tier"])
            after_cross = (driver_tier != receiver_tier)
            count += int(before_cross != after_cross)
    return count


def propose_endpoint_coloring_maps(data, path_observations, baseline_paths,
        endpoint_slacks, *, library_paths, suffixes, eligible, protected,
        capacity_fraction, displacement_cap_um, capacity_options, options):
    """Return the immutable H0/J0...H3/J3 descriptor registry."""
    limits = {
        "max_inventory_instances": _bounded(options, "max_inventory_instances", 250000, 250000),
        "max_rows": _bounded(options, "max_rows", 250000, 250000),
        "max_nets": _bounded(options, "max_nets", 250000, 250000),
        "max_net_pins": _bounded(options, "max_net_pins", 1000000, 1000000),
        "max_component_groups": _bounded(options, "max_component_groups", 250000, 250000),
        "max_component_terminals_total": _bounded(options, "max_component_terminals_total", 1000000, 1000000),
        "component_terminal_cap": _bounded(options, "component_terminal_cap", 4096, 4096),
        "max_endpoint_table": _bounded(options, "max_endpoint_table", 250000, 250000),
        "max_input_paths": _bounded(options, "max_input_paths", 10000, 10000),
        "max_representative_paths": _bounded(options, "max_representative_paths", 256, 256),
        "max_path_stages": _bounded(options, "max_path_stages", 16384, 16384),
        "endpoints_per_context": _bounded(options, "endpoints_per_context", 16, 16),
        "paths_per_context": _bounded(options, "paths_per_context", 32, 32),
        "arcs_per_context": _bounded(options, "arcs_per_context", 192, 192),
        "variables_per_context": _bounded(options, "variables_per_context", 160, 160),
        "core_arc_reserve": _bounded(options, "core_arc_reserve", 128, 128),
        "core_variable_reserve": _bounded(options, "core_variable_reserve", 64, 64),
        "core_driver_reserve": _bounded(options, "core_driver_reserve", 24, 24),
        "delay_driver_reserve": _bounded(options, "delay_driver_reserve", 40, 40),
        "anchors_per_context": _bounded(options, "anchors_per_context", 6, 6),
    }
    helper = {
        "memory_mib": _bounded(options, "helper_memory_mib", 1024, 1024),
        "cpu_seconds": _bounded(options, "helper_cpu_seconds", 60, 60),
        "wall_seconds": float(options.get("helper_wall_seconds", 80)),
        "max_io_bytes": _bounded(options, "max_helper_io_bytes", 67108864, 67108864),
    }
    if not 0 < helper["wall_seconds"] <= 80:
        raise ValueError("helper_wall_seconds must be in (0,80]")
    max_library_bytes = _bounded(options, "max_library_bytes",
                                 128 * 2**20, 128 * 2**20)
    solve_limits = {
        "beam_width": _bounded(options, "beam_width", 16, 16),
        "children_per_state": _bounded(options, "children_per_state", 16, 16),
        "states_per_role": _bounded(options, "states_per_role", 2048, 2048),
        # Eight per role preserves sixteen symbolic states per context total.
        "retained_states": _bounded(options, "retained_states", 8, 8),
        "max_moves": _bounded(options, "max_moves", 80, 80),
    }
    started = time.monotonic()
    try:
        domain = _domain(data, path_observations, endpoint_slacks,
                         suffixes=suffixes, eligible=set(eligible),
                         protected=set(protected), limits=limits)
        contexts = _contexts(domain, limits)
        geometry_domains = _filter_geometry_domains(
            data, contexts, suffixes=suffixes, protected=set(protected),
            displacement_cap_um=displacement_cap_um, options=options)
        if len(contexts) != 4 or any(not row["variables"] for row in contexts):
            descriptors = [_failure(slot, "four nonempty path contexts unavailable")
                           for slot in SLOTS]
            return descriptors, {
                "schema": "general_reassign_endpoint_coloring_diagnostics_v1",
                "status": "insufficient_contexts", "native_calls": 0,
                "domain_bounds": domain["bounds"],
                "geometry_domain_filter": geometry_domains}
        resolved_libraries = [str(Path(path).resolve()) for path in library_paths]
        checked_bytes = _checked_library_bytes(resolved_libraries,
                                               max_library_bytes)
        request = {
            "schema": "general_reassign_endpoint_coloring_request_v1",
            "library_paths": resolved_libraries,
            "arc_queries": domain["arc_queries"],
            "cap_queries": domain["cap_queries"], "contexts": contexts,
            "limits": {"max_library_bytes": max_library_bytes},
            "solve_limits": solve_limits,
            "solver_mode": options.get("solver_mode", "variable_coloring"),
        }
        solved = _run_helper(request, **helper)
    except HostBudgetExceeded as exc:
        detail = {"resource": exc.resource, "observed": exc.observed,
                  "cap": exc.cap}
        descriptors = [_failure(slot, "endpoint-coloring host cap exhausted", detail)
                       for slot in SLOTS]
        return descriptors, {
            "schema": "general_reassign_endpoint_coloring_diagnostics_v1",
            "status": "host_cap_exhausted", "host_failure": detail,
            "native_calls": 0, "slots": len(descriptors)}

    solved_by_context = {row["context"]["context"]: row
                         for row in solved["contexts"]}
    descriptors = []
    attempted_intents = set()
    geometry_options = {
        "defer_geometry_to_native_tier_dpl": bool(options.get(
            "defer_geometry_to_native_tier_dpl", False)),
        "max_targets": _bounded(options, "max_targets", 80, 80),
        "max_collateral": _bounded(options, "max_collateral", 8, 8),
        "max_rows": _bounded(options, "geometry_max_rows", 32, 32),
        "max_slots": _bounded(options, "geometry_max_slots", 32, 32),
        "row_scan_cap": _bounded(options, "row_scan_cap", 512, 512),
        # Each alternative has an independent bounded geometry grant.
        "state_cap_per_seed": _bounded(options, "geometry_states_per_map", 2048, 2048),
        "solutions_per_seed": 1,
        "helper_wall_seconds": float(options.get("geometry_helper_wall_seconds", 2.5)),
        "helper_cpu_seconds": _bounded(options, "geometry_helper_cpu_seconds", 2, 4),
        "helper_memory_mib": _bounded(options, "geometry_helper_memory_mib", 256, 256),
        "max_helper_io_bytes": _bounded(options, "geometry_max_helper_io_bytes", 16777216, 67108864),
        "search_radius_um": float(options.get("search_radius_um", 50)),
    }
    if not 0 < geometry_options["helper_wall_seconds"] <= 2.5:
        raise ValueError("geometry_helper_wall_seconds must be in (0,2.5]")
    geometry_alternatives = _bounded(
        options, "geometry_alternatives_per_slot", 2, 4)
    slot_diagnostics = []
    selected_maps = {}
    for slot in SLOTS:
        index = int(slot[1])
        role_key = "held" if slot[0] == "H" else "joint"
        role = "held_anchor" if slot[0] == "H" else "joint_release"
        solved_row = solved_by_context.get(index)
        if not solved_row:
            descriptor = _failure(slot, "missing solved context")
            descriptors.append(descriptor)
            continue
        context = solved_row["context"]
        solution = solved_row[role_key]
        attempts = []
        descriptor = None
        alternatives = solution.get("alternatives", [])[:geometry_alternatives]
        for variant_index, variant in enumerate(alternatives):
            moved = set(variant.get("map", ()))
            key = tuple(sorted(moved))
            if not moved or key in attempted_intents:
                attempts.append({"variant_index": variant_index,
                                 "reason": "empty_or_duplicate_absolute_map"})
                continue
            attempted_intents.add(key)
            intent = {name: paired_master(data["instances"][name]["master"],
                                          suffixes) for name in sorted(moved)}
            all_context = {row["name"] for row in context["variables"]}
            retained = set(context["all_component_movable_cells"]) - moved
            evidence = {"lane": context["lane"],
                        "lane_score": -float(variant["evaluation"][
                            "worst_debt_ns" if context["lane"] == "wns"
                            else "total_debt_ns"]),
                        "endpoint_coloring_slot": slot,
                        "endpoint_coloring_role": role,
                        "electrical_intent": intent,
                        "hard_retained_B_cells": sorted(retained)}
            built = build_descriptor(
                data, intent, retained, evidence,
                eligible=set(eligible), protected=set(protected),
                suffixes=suffixes, capacity_fraction=capacity_fraction,
                displacement_cap_um=displacement_cap_um,
                capacity_options=capacity_options, options=geometry_options,
                baseline_endpoints=endpoint_slacks, baseline_paths=baseline_paths)
            attempts.append({"variant_index": variant_index,
                             "solver": variant.get("solver", "variable_coloring"),
                             "intent_cells": len(intent),
                             "intent_digest": digest(dict(sorted(intent.items()))),
                             "host_failure": built.get("host_failure", {}).get("reason")})
            if not built.get("host_failure"):
                solution_evidence = {**solution,
                    "selected_alternative_index": variant_index,
                    "actual_selected_solver": variant.get(
                        "solver", "variable_coloring"),
                    "bounded_geometry_attempts": attempts}
                descriptor = _convert_descriptor(
                    built, slot=slot, context=context, role=role,
                    intent=intent, groups_by_name=domain["groups_by_name"],
                    solution=solution_evidence)
                break
        if descriptor is None:
            descriptor = _failure(slot,
                "empty duplicate or uncertifiable bounded coloring maps",
                {"attempts": attempts})
        descriptors.append(descriptor)
        selected_map = sorted(descriptor.get(
            "endpoint_coloring_evidence", {}).get("electrical_intent", {}))
        selected_maps[slot] = selected_map
        slot_diagnostics.append({
            "slot": slot, "context": index, "role": role,
            "candidate_id": descriptor["candidate_id"],
            "host_failure": bool(descriptor.get("host_failure")),
            "targets": len(descriptor.get("targets", {})),
            "states_charged": solution.get("states_charged"),
            "primary_solver": solution.get("selected_solver"),
            "actual_selected_solver": descriptor.get(
                "endpoint_coloring_evidence", {}).get(
                    "pre_capacity_solution", {}).get(
                        "actual_selected_solver"),
            "frontier_strict_guarded_improvement": solution.get(
                "frontier_strict_guarded_improvement"),
            "anchor_to_anchor_partitions": _anchor_partition_count(
                context, selected_map),
            "selected_absolute_map": selected_map,
            "selected_alternative_index": descriptor.get(
                "endpoint_coloring_evidence", {}).get(
                    "pre_capacity_solution", {}).get(
                        "selected_alternative_index"),
            "best_hypothetical_total_relief_ns": solution.get(
                "best_evaluation", {}).get("total_relief_ns"),
            "best_hypothetical_worst_debt_ns": solution.get(
                "best_evaluation", {}).get("worst_debt_ns"),
        })
    empty_evaluations = {
        index: evaluate_context(solved_by_context[index]["context"], set())
        for index in range(4)}
    diagnostics = {
        "schema": "general_reassign_endpoint_coloring_diagnostics_v1",
        "status": "complete", "native_calls": 0,
        "routed_inputs": False, "historical_inputs": False,
        "domain_bounds": domain["bounds"],
        "checked_model_library_bytes": checked_bytes,
        "model_library_bytes": solved.get("library_bytes"),
        "contexts": [{"context": row["context"], "lane": row["lane"],
                      "selection_policy": row["selection_policy"],
                      "endpoints": len({path["endpoint"] for path in row["paths"]}),
                      "paths": len(row["paths"]), "arcs": len(row["outputs"]),
                      "variables": len(row["variables"]),
                      "anchors": len(row["anchors"]),
                      "model_supported_arcs": sum(
                          output.get("model_supported", False)
                          for output in solved_by_context[row["context"]][
                              "context"]["outputs"]),
                      "empty_map_modeled_paths": sum(
                          path.get("model_supported", False)
                          for path in empty_evaluations[
                              row["context"]].get("paths", ())),
                      "empty_map_endpoint_baseline_guards": sum(
                          not endpoint.get(
                              "endpoint_baseline_path_present", False)
                          for endpoint in empty_evaluations[
                              row["context"]].get("endpoints", ())),
                      "complete_paths": sum(
                          bool(path.get("complete_arc_occurrence_support"))
                          for path in row["paths"]),
                      "incomplete_paths": sum(
                          not bool(path.get("complete_arc_occurrence_support"))
                          for path in row["paths"]),
                      "context_arc_truncated_paths": sum(
                          bool(path.get("truncated_by_context_arc_cap"))
                          for path in row["paths"]),
                      "hard_retained_component_cells": len(
                          row["all_component_movable_cells"]),
                      } for row in contexts],
        "geometry_domain_filter": geometry_domains,
        "slots": slot_diagnostics,
        "hj_electrical_difference_by_context": [{
            "context": index,
            "held_map": selected_maps.get(f"H{index}", []),
            "joint_map": selected_maps.get(f"J{index}", []),
            "held_host_failure": bool(descriptors[2 * index].get("host_failure")),
            "joint_host_failure": bool(descriptors[2 * index + 1].get("host_failure")),
            "maps_differ": (selected_maps.get(f"H{index}", [])
                            != selected_maps.get(f"J{index}", []))}
            for index in range(4)],
        "solve_limits": solve_limits,
        "solver_mode": options.get("solver_mode", "variable_coloring"),
        "combined_role_state_cap": (2 * solve_limits["states_per_role"]
                                     if options.get("solver_mode")
                                     == "best_of_coloring_and_frontier"
                                     else solve_limits["states_per_role"]),
        "geometry_state_cap_per_slot": (
            geometry_alternatives * geometry_options["state_cap_per_seed"]),
        "geometry_alternatives_per_slot": geometry_alternatives,
        "helper_limits": helper,
        "conservative_memory_envelope_bytes": 19 * 2**30,
        "elapsed_seconds": time.monotonic() - started,
        "hypothetical_model_is_not_native_timing": True,
    }
    return descriptors, diagnostics
