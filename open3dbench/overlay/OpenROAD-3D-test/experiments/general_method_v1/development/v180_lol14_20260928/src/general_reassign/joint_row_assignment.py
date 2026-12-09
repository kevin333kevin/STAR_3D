"""Fresh-B bounded joint assignment of ordinary cells to rows and slots."""
from __future__ import annotations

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
from .inventory import is_hbt, tier
from .placement import manhattan, rect_overlap
from .row_geometry import audit as audit_rows, canonical, choose_orientation, dimensions, orientations
from .spatial_exchange import _capacity_ok, _electrical_regions


def plan_identity(targets, placements):
    pose = {name: {key: deepcopy(record[key]) for key in ("master", "xy", "orient")}
            for name, record in sorted(placements.items())}
    return digest({"targets": dict(sorted(targets.items())), "ordinary_pose": pose})


def _bounded(options, key, default, ceiling):
    value = int(options.get(key, default))
    if value < 1 or value > ceiling:
        raise ValueError(f"{key} must be in [1,{ceiling}]")
    return value


def _fixed(instance, protected):
    return (instance["name"] in protected or instance.get("block")
            or instance.get("sequential") or instance.get("dont_touch")
            or instance.get("status") in {"LOCKED", "FIRM", "COVER"})


def _free_site_ranges(row, width, height, anchor, budget, obstacles):
    pitch = max(1, int(row.get("spacing", 1)))
    origin = int(row.get("origin", [row["box"][0], row["box"][1]])[0])
    y = int(row["box"][1])
    horizontal = budget - abs(y - anchor[1])
    if horizontal < 0:
        return []
    lo = max(int(row["box"][0]), anchor[0] - horizontal)
    hi = min(int(row["box"][2]) - width, anchor[0] + horizontal)
    first = math.ceil((lo - origin) / pitch)
    last = math.floor((hi - origin) / pitch)
    if first > last:
        return []
    blocked = []
    for other in obstacles:
        box = other["box"]
        if y >= box[3] or box[1] >= y + height:
            continue
        # Origin x overlaps [box0,box2) iff box0-width < x < box2.
        left = math.floor((box[0] - width - origin) / pitch) + 1
        right = math.ceil((box[2] - origin) / pitch) - 1
        left, right = max(first, left), min(last, right)
        if left <= right:
            blocked.append((left, right))
    free = []
    cursor = first
    for left, right in sorted(blocked):
        if left > cursor:
            free.append((cursor, left - 1))
        cursor = max(cursor, right + 1)
    if cursor <= last:
        free.append((cursor, last))
    return [(origin + left * pitch, origin + right * pitch, pitch) for left, right in free]


def _sample_range(left, right, pitch, anchor_x, preferred_x=None):
    nearest = min(right, max(left, left + round((anchor_x - left) / pitch) * pitch))
    middle = left + ((right - left) // (2 * pitch)) * pitch
    values = {left, right, nearest, max(left, nearest - pitch),
              min(right, nearest + pitch), middle}
    if preferred_x is not None:
        preferred = min(right, max(left, left + round(
            (preferred_x - left) / pitch) * pitch))
        values.update((preferred, max(left, preferred - pitch),
                       min(right, preferred + pitch)))
    return sorted(values, key=lambda x: (
        abs(x - preferred_x) if preferred_x is not None else abs(x - anchor_x),
        abs(x - anchor_x), x))


def _domains(data, variables, *, suffixes, protected, budget_dbu,
             max_rows, max_slots, row_scan_cap, preferred_origins=None):
    preferred_origins = preferred_origins or {}
    variable_names = set(variables)
    fixed_by_tier = {}
    for name, instance in data["instances"].items():
        if name in variable_names or is_hbt(instance):
            continue
        fixed_by_tier.setdefault(tier(instance["master"], suffixes), []).append(instance)
    compact = []
    truncation = {"row_scan": 0, "row_retention": 0, "slot_retention": 0}
    for name, spec in sorted(variables.items()):
        before = data["instances"][name]
        preferred = preferred_origins.get(name)
        master = data["masters"][spec["master"]]
        destination_tier = tier(spec["master"], suffixes)
        compatible = []
        for row in data["rows"]:
            if row.get("site") != master.get("site"):
                continue
            if spec["kind"] == "collateral":
                orient = before["orient"]
                chosen = (orient if dimensions(master, orient) is not None
                          and canonical(orient) in orientations(master, row) else None)
            else:
                chosen = choose_orientation(master, row, before["orient"], True)
            if chosen is None:
                continue
            width, height = dimensions(master, chosen)
            if row.get("site_height") not in {None, height}:
                continue
            vertical = abs(int(row["box"][1]) - before["xy"][1])
            if vertical > budget_dbu:
                continue
            compatible.append((vertical, row["name"], row, chosen, width, height))
        compatible.sort(key=lambda item: (item[0], item[1]))
        if len(compatible) > row_scan_cap:
            truncation["row_scan"] += len(compatible) - row_scan_cap
            compatible = compatible[:row_scan_cap]
        row_options = []
        obstacles = fixed_by_tier.get(destination_tier, ())
        for vertical, _, row, orient, width, height in compatible:
            ranges = _free_site_ranges(row, width, height, before["xy"], budget_dbu, obstacles)
            candidates = []
            for left, right, pitch in ranges:
                for x in _sample_range(left, right, pitch, before["xy"][0],
                                       preferred[0] if preferred is not None else None):
                    xy = [x, int(row["box"][1])]
                    candidates.append({
                        "xy": xy, "orient": orient, "row": row["name"],
                        "box": [x, xy[1], x + width, xy[1] + height],
                        "tier": destination_tier,
                        "distance_dbu": manhattan(before["xy"], xy),
                        "timing_proxy_dbu": (manhattan(preferred, xy)
                                             if preferred is not None else None),
                    })
            if candidates:
                unique = {(tuple(c["xy"]), c["orient"]): c for c in candidates}
                row_options.append((vertical, -len(unique), row["name"], list(unique.values())))
        # Interleave near rows with rows having the most free sampled sites.
        # Retain fewer rows than slots when possible so the finite domain also
        # contains alternate sites from retained rows.
        nearest_rows = sorted(row_options, key=lambda x: (x[0], x[2]))
        timing_rows = sorted(row_options, key=lambda x: (
            min((candidate["timing_proxy_dbu"] for candidate in x[3]
                 if candidate["timing_proxy_dbu"] is not None), default=math.inf),
            x[0], x[2]))
        roomy_rows = sorted(row_options, key=lambda x: (x[1], x[0], x[2]))
        alternate_slots = max(1, max_slots // 4) if max_slots > 1 else 0
        row_quota = min(max_rows, max_slots - alternate_slots, len(row_options))
        row_quota = max(1, row_quota) if row_options else 0
        ordered_rows = []
        row_queues = ((timing_rows, nearest_rows, roomy_rows)
                      if preferred is not None else (nearest_rows, roomy_rows))
        for index in range(max(map(len, row_queues), default=0)):
            for queue in row_queues:
                if index < len(queue) and queue[index] not in ordered_rows:
                    ordered_rows.append(queue[index])
                    if len(ordered_rows) >= row_quota:
                        break
            if len(ordered_rows) >= row_quota:
                break
        if len(row_options) > len(ordered_rows):
            truncation["row_retention"] += len(row_options) - len(ordered_rows)
        candidates = []
        for rank, item in enumerate(ordered_rows):
            best = min(item[3], key=lambda c: (c["distance_dbu"], c["xy"][0], c["orient"]))
            candidates.append({**best, "row_rank": rank})
        fill = sorted(({**candidate, "row_rank": rank}
                       for rank, item in enumerate(ordered_rows)
                       for candidate in item[3]),
                      key=lambda c: ((c["timing_proxy_dbu"]
                                      if c["timing_proxy_dbu"] is not None else math.inf),
                                     c["distance_dbu"], c["row_rank"],
                                     c["xy"][0], c["orient"]))
        keys = {(tuple(c["xy"]), c["orient"], c["row"]) for c in candidates}
        for candidate in fill:
            key = (tuple(candidate["xy"]), candidate["orient"], candidate["row"])
            if key not in keys:
                candidates.append(candidate)
                keys.add(key)
        if len(candidates) > max_slots:
            truncation["slot_retention"] += len(candidates) - max_slots
        compact.append({"name": name, "kind": spec["kind"], "master": spec["master"],
                        "candidates": candidates[:max_slots]})
    return {"variables": compact}, truncation


def _candidate_conflicts(problem):
    variables = problem["variables"]
    conflicts = 0
    for index, left in enumerate(variables):
        for right in variables[index + 1:]:
            if any(a["tier"] == b["tier"] and rect_overlap(a["box"], b["box"])
                   for a in left["candidates"] for b in right["candidates"]):
                conflicts += 1
    return conflicts


def _evacuation_variables(data, targets, eligible, protected, suffixes,
                          budget_dbu, limit):
    anchors = [data["instances"][name]["xy"] for name in targets]
    destination_tiers = {tier(master, suffixes) for master in targets.values()}
    ranked = []
    for name in sorted(set(eligible) - set(targets) - set(protected)):
        instance = data["instances"].get(name)
        if (not instance or is_hbt(instance) or _fixed(instance, protected)
                or tier(instance["master"], suffixes) not in destination_tiers):
            continue
        distance = min(manhattan(instance["xy"], anchor) for anchor in anchors)
        if distance <= budget_dbu:
            ranked.append((distance, name))
    return [name for _, name in sorted(ranked)[:limit]]


def _run_helper(problem, *, state_cap, solution_cap, wall_seconds,
                memory_mib, cpu_seconds, max_variables=16,
                max_io_bytes=16 * 1024 * 1024):
    if not 1 <= int(max_variables) <= 48:
        raise ValueError("joint-row max_variables must be in [1,48]")
    module_root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="joint_rows_") as directory:
        source = Path(directory) / "input.json"
        destination = Path(directory) / "output.json"
        payload = json.dumps({"problem": problem, "limits": {
            "state_cap": state_cap, "solution_cap": solution_cap,
            "wall_seconds": min(wall_seconds, max(0.1, cpu_seconds)),
            "max_variables": int(max_variables)}})
        if len(payload.encode("utf-8")) > int(max_io_bytes):
            return {"status": "unsupported_geometry", "solutions": [],
                    "states": 0, "backtracks": 0,
                    "state_accounting_known": True,
                    "helper_hard_limits": True,
                    "helper_io_limit_exceeded": "input"}
        source.write_text(payload, encoding="utf-8")

        environment = dict(os.environ)
        environment["PYTHONPATH"] = str(module_root) + os.pathsep + environment.get("PYTHONPATH", "")
        try:
            completed = subprocess.run(
                ["/usr/bin/prlimit", f"--as={memory_mib * 2**20}",
                 f"--cpu={cpu_seconds}:{cpu_seconds + 1}", "--",
                 sys.executable, "-m", "general_reassign.joint_row_solver",
                 str(source), str(destination)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, text=True, env=environment,
                timeout=wall_seconds, check=False)
        except subprocess.TimeoutExpired:
            return {"status": "timeout", "solutions": [], "states": 0,
                    "backtracks": 0, "state_accounting_known": False,
                    "helper_hard_limits": True}
        if completed.returncode == 73:
            return {"status": "memory_limit", "solutions": [],
                    "states": 0, "backtracks": 0,
                    "state_accounting_known": False,
                    "helper_returncode": completed.returncode,
                    "helper_hard_limits": True}
        if completed.returncode < 0 and -completed.returncode in {
                signal.SIGXCPU, signal.SIGKILL}:
            return {"status": "cpu_or_memory_limit", "solutions": [],
                    "states": 0, "backtracks": 0,
                    "state_accounting_known": False,
                    "helper_returncode": completed.returncode,
                    "helper_hard_limits": True}
        if completed.returncode != 0 or not destination.exists():
            detail = (completed.stderr or "").strip()[-2048:]
            raise RuntimeError(
                f"joint-row helper failed rc={completed.returncode}: {detail}")
        if destination.stat().st_size > int(max_io_bytes):
            return {"status": "unsupported_geometry", "solutions": [],
                    "states": state_cap, "backtracks": 0,
                    "state_accounting_known": False,
                    "helper_hard_limits": True,
                    "helper_io_limit_exceeded": "output"}
        result = json.loads(destination.read_text(encoding="utf-8"))
        result["state_accounting_known"] = True
        result["helper_hard_limits"] = True
        return result


def plan_joint_rows(data, targets, *, eligible, protected, suffixes,
                    displacement_cap_um, limits, preferred_origins=None):
    if not targets or len(targets) > int(limits["max_targets"]):
        return {"status": "unsupported_geometry", "plans": [], "states": 0}
    dbu = int(data["dbu"])
    budget = round(float(displacement_cap_um if displacement_cap_um is not None
                         else limits["search_radius_um"]) * dbu)
    target_variables = {name: {"kind": "target", "master": master}
                        for name, master in targets.items()}
    direct, direct_truncation = _domains(
        data, target_variables, suffixes=suffixes, protected=set(protected),
        budget_dbu=budget, max_rows=int(limits["max_rows"]),
        max_slots=int(limits["max_slots"]), row_scan_cap=int(limits["row_scan_cap"]),
        preferred_origins=preferred_origins)
    if preferred_origins:
        direct["candidate_order"] = "timing_proxy"
    zero_domain = [row["name"] for row in direct["variables"] if not row["candidates"]]
    shared_conflicts = _candidate_conflicts(direct)
    mode = "fast_disjoint" if not zero_domain and not shared_conflicts else "joint"
    problem = direct
    evacuation = []
    direct_result = None
    second_result = None
    helper_wall = float(limits["helper_wall_seconds"])
    per_seed_states = int(limits["state_cap_per_seed"])
    direct_grant = max(1, per_seed_states // 2)
    if not zero_domain:
        direct_result = _run_helper(
            direct, state_cap=direct_grant,
            solution_cap=int(limits["solutions_per_seed"]),
            wall_seconds=max(0.1, helper_wall / 2),
            memory_mib=int(limits["helper_memory_mib"]),
            cpu_seconds=int(limits["helper_cpu_seconds"]),
            max_variables=(int(limits["max_targets"])
                           + int(limits["max_collateral"])),
            max_io_bytes=int(limits.get("max_helper_io_bytes", 16 * 1024 * 1024)))
    if direct_result is None or not direct_result.get("solutions"):
        evacuation = _evacuation_variables(
            data, targets, eligible, protected, suffixes, budget,
            int(limits["max_collateral"]))
        if evacuation:
            variables = dict(target_variables)
            variables.update({name: {"kind": "collateral",
                                     "master": data["instances"][name]["master"]}
                              for name in evacuation})
            problem, truncation = _domains(
                data, variables, suffixes=suffixes, protected=set(protected),
                budget_dbu=budget, max_rows=int(limits["max_rows"]),
                max_slots=int(limits["max_slots"]), row_scan_cap=int(limits["row_scan_cap"]),
                preferred_origins=preferred_origins)
            if preferred_origins:
                problem["candidate_order"] = "timing_proxy"
            mode = "same_tier_evacuation"
        else:
            truncation = direct_truncation
    else:
        truncation = direct_truncation
    direct_measured = int((direct_result or {}).get("states", 0))
    direct_charged = (direct_measured if (direct_result or {}).get(
        "state_accounting_known", True) else direct_grant)
    direct_charged = min(direct_grant, max(0, direct_charged))
    if problem is direct and direct_result is not None:
        result = dict(direct_result)
        result["states_measured"] = direct_measured
        result["states_charged"] = direct_charged
    else:
        remaining_states = max(0, per_seed_states - direct_charged)
        if remaining_states:
            second_result = _run_helper(
                problem, state_cap=remaining_states,
                solution_cap=int(limits["solutions_per_seed"]),
                wall_seconds=max(0.1, helper_wall / 2),
                memory_mib=int(limits["helper_memory_mib"]),
                cpu_seconds=int(limits["helper_cpu_seconds"]),
                max_variables=(int(limits["max_targets"])
                               + int(limits["max_collateral"])),
                max_io_bytes=int(limits.get("max_helper_io_bytes", 16 * 1024 * 1024)))
            second_measured = int(second_result.get("states", 0))
            second_charged = (second_measured if second_result.get(
                "state_accounting_known", True) else remaining_states)
            second_charged = min(remaining_states, max(0, second_charged))
            result = dict(second_result)
            result["states"] = direct_measured + second_measured
            result["states_measured"] = direct_measured + second_measured
            result["states_charged"] = direct_charged + second_charged
            result["backtracks"] = (int(second_result.get("backtracks", 0))
                                    + int((direct_result or {}).get("backtracks", 0)))
        else:
            result = dict(direct_result or {
                "status": "bounded_exhaustion", "solutions": [],
                "states": 0, "backtracks": 0})
            result["states_measured"] = direct_measured
            result["states_charged"] = direct_charged
    result.setdefault("states_measured", int(result.get("states", 0)))
    result.setdefault("states_charged", int(result.get("states", 0)))
    plans = []
    variable_rows = {row["name"]: row for row in problem["variables"]}
    for solution in result.get("solutions", []):
        working = {name: dict(instance) for name, instance in data["instances"].items()}
        records = {}
        for name, candidate in sorted(solution.items()):
            spec = variable_rows[name]
            before = data["instances"][name]
            moved = (candidate["xy"] != before["xy"] or
                     candidate["orient"] != before["orient"] or
                     spec["master"] != before["master"])
            if spec["kind"] == "collateral" and not moved:
                continue
            width, height = dimensions(data["masters"][spec["master"]], candidate["orient"])
            working[name].update(master=spec["master"], xy=list(candidate["xy"]),
                                 orient=candidate["orient"],
                                 box=[candidate["xy"][0], candidate["xy"][1],
                                      candidate["xy"][0] + width, candidate["xy"][1] + height],
                                 status="PLACED")
            records[name] = {
                "xy": list(candidate["xy"]), "orient": candidate["orient"],
                "row": candidate["row"], "master": spec["master"],
                "kind": "reassignment" if name in targets else "collateral",
                "before_xy": list(before["xy"]), "before_orient": before["orient"],
                "reference": "fixed_B_origin",
                "reference_displacement_um": manhattan(before["xy"], candidate["xy"]) / dbu,
            }
        if not set(targets) <= set(records):
            continue
        row_check = audit_rows({**data, "instances": working})
        if not row_check["passed"]:
            continue
        plans.append({
            "instances": working, "placements": records,
            "ordinary_repair": {name: {"before_xy": data["instances"][name]["xy"],
                "after_xy": record["xy"], "master": record["master"],
                "orient": record["orient"], "reference": "fixed_B_origin",
                "reference_displacement_um": record["reference_displacement_um"]}
                for name, record in records.items() if name not in targets},
            "repair_steps": [{"target": name, "method": "bounded_joint_row_assignment",
                              "row": records[name]["row"], "mode": mode}
                             for name in sorted(targets)],
            "row_audit": row_check,
        })
    helper_attempts = []
    for phase, row in (("direct", direct_result),
                       ("evacuation", second_result)):
        if row is None:
            continue
        helper_attempts.append({key: value for key, value in {
            "phase": phase, "status": row.get("status"),
            "returncode": row.get("helper_returncode"),
            "io_limit_exceeded": row.get("helper_io_limit_exceeded"),
            "state_accounting_known": row.get("state_accounting_known"),
            "states": row.get("states"),
        }.items() if value is not None})
    return {**result, "plans": plans, "mode": mode,
            "helper_attempts": helper_attempts,
            "features": {"zero_direct_domains": zero_domain,
                         "shared_domain_conflicts": shared_conflicts,
                         "evacuation_variables": evacuation,
                         "domain_truncation": truncation}}


def generate_joint_row_descriptors(data, electrical_descriptors, *, eligible,
        protected, suffixes, capacity_fraction, displacement_cap_um, options):
    max_regions = _bounded(options, "max_regions", 8, 64)
    max_targets = _bounded(options, "max_targets", 12, 16)
    max_collateral = _bounded(options, "max_collateral", 4, 4)
    max_cells = _bounded(options, "max_cells", 16, 16)
    state_cap = _bounded(options, "state_cap", 32768, 131072)
    plan_cap = _bounded(options, "descriptor_cap", 32, 256)
    variants = _bounded(options, "variants_per_region", 4, 16)
    design_wall = float(options.get("design_wall_seconds", 40))
    if not 0 < design_wall <= 120:
        raise ValueError("design_wall_seconds must be in (0,120]")
    limits = {
        "max_targets": max_targets, "max_collateral": max_collateral,
        "max_rows": _bounded(options, "max_rows", 12, 32),
        "max_slots": _bounded(options, "max_slots", 8, 32),
        "row_scan_cap": _bounded(options, "row_scan_cap", 128, 512),
        "state_cap_per_seed": _bounded(options, "state_cap_per_seed", 4096, 32768),
        "solutions_per_seed": _bounded(options, "solutions_per_seed", 2, 4),
        "helper_wall_seconds": float(options.get("helper_wall_seconds", 5)),
        "helper_cpu_seconds": int(options.get("helper_cpu_seconds", 4)),
        "helper_memory_mib": int(options.get("helper_memory_mib", 256)),
        "search_radius_um": float(options.get("search_radius_um", 50)),
    }
    if not (0 < limits["helper_wall_seconds"] <= 10
            and 1 <= limits["helper_cpu_seconds"] <= 8
            and 128 <= limits["helper_memory_mib"] <= 512):
        raise ValueError("invalid isolated helper limits")
    regions = _electrical_regions(data, electrical_descriptors, max_regions,
                                  max_targets, variants)
    started = time.monotonic()
    emitted, seen = [], set()
    states = 0
    measured_states = 0
    failures = {"capacity": 0, "placement": 0, "bounds": 0,
                "timeout": 0, "memory_limit": 0}
    region_counts = {region["component"]: 0 for region in regions}
    feature_rows = []
    for round_index in range(variants):
        for region in regions:
            elapsed = time.monotonic() - started
            # Leave one helper allowance plus a one-second preprocessing
            # margin.  The isolated helper is hard-capped; domain construction
            # remains cooperatively bounded and is measured in this budget.
            if (len(emitted) >= plan_cap or states >= state_cap
                    or elapsed >= design_wall
                    or design_wall - elapsed < limits["helper_wall_seconds"] + 1):
                break
            alternatives = region["alternatives"]
            seed, sources = alternatives[round_index % len(alternatives)]
            targets = dict(seed["targets"])
            if len(targets) > max_targets:
                failures["bounds"] += 1
                continue
            if not _capacity_ok(data, targets, suffixes, capacity_fraction):
                failures["capacity"] += 1
                continue
            call_limits = {**limits, "helper_wall_seconds": min(
                limits["helper_wall_seconds"], max(0.2, design_wall - elapsed - 1)),
                "state_cap_per_seed": min(limits["state_cap_per_seed"],
                                          state_cap - states)}
            result = plan_joint_rows(
                data, targets, eligible=eligible, protected=protected,
                suffixes=suffixes, displacement_cap_um=displacement_cap_um,
                limits=call_limits)
            measured_states += int(result.get("states_measured", result.get("states", 0)))
            charged_states = int(result.get("states_charged", result.get("states", 0)))
            if (result.get("status") in {"timeout", "memory_limit"}
                    and "states_charged" not in result):
                # A killed helper cannot report its last in-memory counter.
                # Charge the complete allocation so later seeds cannot exceed
                # the design-wide state envelope on an unobservable path.
                charged_states = max(charged_states, call_limits["state_cap_per_seed"])
            states += charged_states
            feature_rows.append({"logical_component": region["component"],
                                 "lane": region["lane"], "mode": result.get("mode"),
                                 "status": result.get("status"),
                                 "features": result.get("features", {})})
            if result.get("status") in failures:
                failures[result["status"]] += 1
            if not result.get("plans"):
                failures["placement"] += 1
                continue
            for placement in result["plans"]:
                if len(placement["placements"]) > max_cells:
                    failures["bounds"] += 1
                    continue
                identity = plan_identity(targets, placement["placements"])
                if identity in seen:
                    continue
                seen.add(identity)
                source_components = [row.get("joint_partition_evidence", {}).get(
                    "logical_component") for row in sources]
                evidence = deepcopy(seed.get("joint_partition_evidence", {}))
                evidence.update({
                    "mechanism": "capacity_complete_partition_with_joint_row_assignment",
                    "source_components": source_components,
                    "component_count": len(sources),
                    "electrical_targets": sorted(targets),
                    "explicit_plan_consumption_required": True,
                    "ordinary_plan_identity": identity,
                    "planned_ordinary_cells": len(placement["placements"]),
                    "planned_collateral_cells": len(placement["ordinary_repair"]),
                    "capacity_compensation_pending": False,
                    "complete_native_transaction_required": True,
                    "geometry_policy": result.get("mode"),
                })
                certificate = {
                    "schema": "general_reassign_explicit_ordinary_plan_v1",
                    "reference": "fixed_B", "identity": identity,
                    "placements": deepcopy(placement["placements"]),
                    "repair_steps": deepcopy(placement["repair_steps"]),
                    "solver": {
                        "family": "bounded_joint_row_assignment",
                        "mode": result.get("mode"),
                        "states": result.get("states", 0),
                        "backtracks": result.get("backtracks", 0),
                        "max_states": limits["state_cap_per_seed"],
                        "max_cells": max_cells,
                        "same_tier_collateral_only": True,
                        "cross_tier_donor_enumeration": False,
                        "helper_hard_limits": bool(result.get("helper_hard_limits")),
                        "same_map_different_pose_preserved": True,
                    },
                }
                value = {
                    "family": "joint_partition", "targets": dict(sorted(targets.items())),
                    "lane": seed.get("lane", "wns"),
                    "lane_score": seed.get("lane_score", 0),
                    "source": "current_invocation_native_early_paths_and_fixed_B_geometry",
                    "rationale": "capacity-complete tier partition with certified joint row assignment",
                    "joint_partition_evidence": evidence,
                    "explicit_ordinary_plan": certificate,
                }
                token = digest(value)
                emitted.append({**value, "candidate_id": "c_" + token[:20],
                                "descriptor_digest": token})
                region_counts[region["component"]] += 1
                if len(emitted) >= plan_cap:
                    break
        else:
            continue
        break
    return {
        "schema": "general_reassign_joint_row_generation_v1",
        "descriptors": emitted, "states_expanded": states,
        "states_measured": measured_states,
        "state_cap": state_cap, "plan_cap": plan_cap,
        "elapsed_seconds": time.monotonic() - started,
        "design_wall_seconds_cap": design_wall,
        "helper_memory_mib": limits["helper_memory_mib"],
        "helper_cpu_seconds": limits["helper_cpu_seconds"],
        "helper_wall_seconds": limits["helper_wall_seconds"],
        "failures": failures, "feature_rows": feature_rows,
        "regions_selected": [{"logical_component": region["component"],
                              "lane": region["lane"],
                              "electrical_alternatives": len(region["alternatives"]),
                              "plans_emitted": region_counts[region["component"]]}
                             for region in regions],
        "uses_design_name": False, "uses_routed_metrics": False,
        "capacity_donors_appended_later": False,
    }
