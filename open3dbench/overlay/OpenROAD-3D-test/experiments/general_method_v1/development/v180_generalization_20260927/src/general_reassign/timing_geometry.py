"""Matched legal-pose competition driven only by fresh-B exact-pin paths."""
from __future__ import annotations

from copy import deepcopy
import math
import time

from .common import digest
from .electrical.geometry_inputs import placed_pin_xy
from .inventory import component_groups, tier
from .joint_row_assignment import plan_identity, plan_joint_rows
from .spatial_exchange import _capacity_ok, _electrical_regions
from .terminal_anchor import first_anchor


def _bounded(options, key, default, ceiling):
    value = int(options.get(key, default))
    if value < 1 or value > ceiling:
        raise ValueError(f"{key} must be in [1,{ceiling}]")
    return value


def _hpwl(points):
    if not points:
        raise ValueError("empty physical-net point set")
    return ((max(p[0] for p in points) - min(p[0] for p in points))
            + (max(p[1] for p in points) - min(p[1] for p in points)))


def _pin_xy(geometry, name, pin, *, master, xy, orient):
    model = geometry["masters"].get(master)
    if (model is None or model.get("pin_geometry_complete") is False
            or pin not in model.get("pins", {})):
        raise ValueError(f"unsupported exact pin geometry: {name}/{pin} {master}")
    return placed_pin_xy(model, pin, xy, orient)


def _fresh_pin_xy(geometry, data, fullname):
    native = geometry.get("pins", {}).get(fullname)
    if native is not None:
        if not native.get("valid"):
            raise ValueError("invalid fresh-B pin: " + fullname)
        return list(native["xy_dbu"])
    name, pin = fullname.rsplit("/", 1)
    inst = data["instances"][name]
    return _pin_xy(geometry, name, pin, master=inst["master"],
                   xy=inst["xy"], orient=inst["orient"])


def _path_groups(data, paths, *, max_paths, max_segments):
    groups = {group["key"]: group for group in component_groups(data)}
    pin_to_group = {}
    for key, group in groups.items():
        # Map every exact physical-net terminal, including both pins of an
        # explicit HBT.  A native path crosses bottom/HBT and HBT/upper arcs;
        # dropping those terminals would silently remove the complete
        # cross-tier component from the geometric objective.
        for net_name in group["nets"]:
            for endpoint in data["nets"][net_name]["pins"]:
                if endpoint["kind"] == "I":
                    fullname = endpoint["name"] + "/" + endpoint["pin"]
                    previous = pin_to_group.setdefault(fullname, key)
                    if previous != key:
                        raise ValueError("physical pin belongs to multiple components")
    selected, segments = [], 0
    ordered = sorted((path for path in paths if float(path.get("slack_ns", 0)) < 0),
                     key=lambda path: (float(path["slack_ns"]),
                                       int(path.get("path_rank", 0)),
                                       path.get("endpoint", "")))
    for path in ordered:
        keys = []
        arcs = path.get("arcs", ())
        for left, right in zip(arcs, arcs[1:]):
            if left.get("instance") == right.get("instance"):
                continue
            a, b = left.get("pin_name"), right.get("pin_name")
            key = pin_to_group.get(a)
            if key is not None and key == pin_to_group.get(b) and key not in keys:
                keys.append(key)
                segments += 1
                if segments > max_segments:
                    return selected, groups, {"segment_cap_reached": True,
                                              "retained_segments": max_segments}
        if keys:
            selected.append({"endpoint": path.get("endpoint"),
                             "slack_ns": float(path["slack_ns"]),
                             "weight": -float(path["slack_ns"]),
                             "groups": keys, "arcs": deepcopy(arcs)})
        if len(selected) >= max_paths:
            break
    return selected, groups, {"segment_cap_reached": False,
                              "retained_segments": segments}


def _group_cost(data, geometry, group, targets, placements, suffixes):
    by_tier = {}
    for endpoint in group["endpoints"]:
        if endpoint["kind"] != "I":
            raise ValueError("port-bearing component is unsupported for pose scoring")
        name, pin = endpoint["name"], endpoint["pin"]
        inst = data["instances"][name]
        record = placements.get(name, {})
        master = targets.get(name, inst["master"])
        side = tier(master, suffixes)
        if side not in {"bottom", "upper"}:
            raise ValueError("ordinary endpoint has unknown target tier")
        point = _pin_xy(geometry, name, pin, master=master,
                        xy=record.get("xy", inst["xy"]),
                        orient=record.get("orient", inst["orient"]))
        by_tier.setdefault(side, []).append(point)
    if not by_tier or len(by_tier) > 2:
        raise ValueError("unsupported prospective tier partition")
    if len(by_tier) == 1:
        return _hpwl(next(iter(by_tier.values())))
    drivers = [p for p in group["endpoints"]
               if p["kind"] == "I" and p["io"] == "OUTPUT"]
    if len(drivers) != 1:
        raise ValueError("component lacks exactly one ordinary driver")
    driver = drivers[0]
    driver_master = targets.get(driver["name"],
                                data["instances"][driver["name"]]["master"])
    driver_tier = tier(driver_master, suffixes)
    hbt_master = "HBT_BOTIN" if driver_tier == "bottom" else "HBT_TOPIN"
    if len(group.get("hbts", ())) > 1:
        raise ValueError("multi-HBT component is unsupported")
    if group.get("hbts"):
        hbt = data["instances"][group["hbts"][0]]
        hbt_xy, hbt_orient = list(hbt["xy"]), hbt.get("orient", "R0")
    else:
        anchor = first_anchor(data, group, targets, suffixes=suffixes,
                              hbt_master=hbt_master, geometry=geometry)
        if anchor.get("status") != "terminal_hpwl_first_anchor":
            raise ValueError("unsupported prospective HBT anchor: "
                             + str(anchor.get("reason", anchor.get("status"))))
        hbt_xy, hbt_orient = list(anchor["xy"]), "R0"
    by_tier["bottom"].append(_pin_xy(
        geometry, "prospective_hbt", "BOT", master=hbt_master,
        xy=hbt_xy, orient=hbt_orient))
    by_tier["upper"].append(_pin_xy(
        geometry, "prospective_hbt", "TOP", master=hbt_master,
        xy=hbt_xy, orient=hbt_orient))
    return sum(_hpwl(points) for points in by_tier.values())


def score_pose(data, geometry, targets, placements, suffixes, representatives,
               groups):
    """Return a two-objective geometric score; no value is interpreted as ns."""
    pitch = max(1, min((int(row.get("spacing", 1)) for row in data["rows"]),
                       default=1))
    current, baseline = {}, {}
    rows = []
    for path in representatives:
        after = 0
        before = 0
        for key in path["groups"]:
            if key not in current:
                current[key] = _group_cost(data, geometry, groups[key], targets,
                                           placements, suffixes)
                baseline[key] = _group_cost(data, geometry, groups[key], {}, {}, suffixes)
            after += current[key]
            before += baseline[key]
        rows.append({"endpoint": path["endpoint"], "weight": path["weight"],
                     "normalized_cost": after / (before + pitch),
                     "prospective_dbu": after, "fixed_B_dbu": before})
    if not rows or sum(row["weight"] for row in rows) <= 0:
        raise ValueError("no supported negative representative path")
    worst = max(row["normalized_cost"] for row in rows)
    weight = sum(row["weight"] for row in rows)
    mean = sum(row["weight"] * row["normalized_cost"] for row in rows) / weight
    return {"worst_normalized_geometric_cost": worst,
            "debt_weighted_mean_normalized_geometric_cost": mean,
            "representatives": rows,
            "proxy_is_not_timing_or_rc_prediction": True}


def _weighted_median(rows):
    rows = sorted(rows)
    total = sum(weight for _, weight in rows)
    running = 0.0
    for value, weight in rows:
        running += weight
        if running * 2 >= total:
            return int(value)
    return int(rows[-1][0])


def preferred_origins(data, geometry, targets, representatives):
    """Project exact critical pin neighbours into target-master origin space."""
    values = {name: [[], []] for name in targets}
    for path in representatives:
        weight = path["weight"]
        for left, right in zip(path["arcs"], path["arcs"][1:]):
            if left.get("instance") == right.get("instance"):
                continue
            for here, other in ((left, right), (right, left)):
                name = here.get("instance")
                fullname = here.get("pin_name")
                if name not in targets or not fullname or "/" not in fullname:
                    continue
                try:
                    other_xy = _fresh_pin_xy(geometry, data, other["pin_name"])
                    pin = fullname.rsplit("/", 1)[1]
                    inst = data["instances"][name]
                    offset = _pin_xy(geometry, name, pin, master=targets[name],
                                     xy=[0, 0], orient=inst["orient"])
                except (KeyError, TypeError, ValueError):
                    continue
                for axis in (0, 1):
                    values[name][axis].append((other_xy[axis] - offset[axis], weight))
    return {name: [_weighted_median(axes[0]), _weighted_median(axes[1])]
            for name, axes in values.items() if axes[0] and axes[1]}


def _certificate(targets, placement, identity, role, result, max_cells):
    return {
        "schema": "general_reassign_explicit_ordinary_plan_v1",
        "reference": "fixed_B", "identity": identity,
        "placements": deepcopy(placement["placements"]),
        "repair_steps": deepcopy(placement["repair_steps"]),
        "solver": {
            "family": "bounded_timing_geometry_competition",
            "role": role, "mode": result.get("mode"),
            "states": result.get("states", 0),
            "backtracks": result.get("backtracks", 0),
            "max_states": result.get("state_cap_per_seed"),
            "max_cells": max_cells, "same_tier_collateral_only": True,
            "cross_tier_donor_enumeration": False,
            "helper_hard_limits": bool(result.get("helper_hard_limits")),
            "same_map_different_pose_preserved": True,
        },
    }


def _descriptor(seed, placement, result, role, pair_id, proxy, max_cells,
                pair_index=0, member_index=0):
    targets = dict(seed["targets"])
    identity = plan_identity(targets, placement["placements"])
    value = deepcopy(seed)
    for key in ("candidate_id", "descriptor_digest", "explicit_ordinary_plan"):
        value.pop(key, None)
    value.update({
        "family": "timing_geometry", "targets": dict(sorted(targets.items())),
        "source": "current_invocation_fresh_B_exact_pin_paths_and_geometry",
        "rationale": "matched capacity-complete tier map with certified legal pose competition",
        "explicit_ordinary_plan": _certificate(
            targets, placement, identity, role, result, max_cells),
        "timing_geometry_evidence": {
            "pair_id": pair_id, "pair_index": pair_index,
            "member_index": member_index, "role": role,
            "capacity_seed_id": seed.get("capacity_seed_id", seed.get("candidate_id")),
            "target_map_sha256": digest(dict(sorted(targets.items()))),
            "ordinary_plan_identity": identity,
            "planned_ordinary_cells": len(placement["placements"]),
            "planned_collateral_cells": len(placement["ordinary_repair"]),
            "proxy": deepcopy(proxy), "fresh_native_measurement_required": True,
            "same_invocation_routed_feedback": False,
        },
    })
    token = digest(value)
    return {**value, "candidate_id": "c_" + token[:20],
            "descriptor_digest": token}


def _failure_descriptor(seed, role, pair_id, reason, pair_index, member_index):
    value = deepcopy(seed)
    for key in ("candidate_id", "descriptor_digest", "explicit_ordinary_plan"):
        value.pop(key, None)
    targets = dict(sorted(seed["targets"].items()))
    value.update({
        "family": "timing_geometry", "targets": targets,
        "source": "current_invocation_fresh_B_exact_pin_paths_and_geometry",
        "rationale": "charged matched-pose host failure",
        "host_failure": {"reason": reason, "native_attempted": False},
        "timing_geometry_evidence": {
            "pair_id": pair_id, "pair_index": pair_index,
            "member_index": member_index, "role": role,
            "capacity_seed_id": seed.get("capacity_seed_id", seed.get("candidate_id")),
            "target_map_sha256": digest(targets),
            "ordinary_plan_identity": None,
            "proxy": {"status": "unavailable", "reason": reason,
                      "proxy_is_not_timing_or_rc_prediction": True},
            "fresh_native_measurement_required": False,
            "same_invocation_routed_feedback": False,
        },
    })
    token = digest(value)
    return {**value, "candidate_id": "host_" + token[:20],
            "descriptor_digest": token}


def next_timing_geometry_descriptor(pending, state):
    """Dispatch the preregistered pair sequence without measured feedback."""
    dispatched = set(state.get("dispatched_ids", ()))
    pool = [row for row in pending if row.get("family") == "timing_geometry"
            and row.get("candidate_id") not in dispatched]
    if not pool:
        return None
    descriptor = min(pool, key=lambda row: (
        row.get("timing_geometry_evidence", {}).get("pair_index", math.inf),
        row.get("timing_geometry_evidence", {}).get("member_index", math.inf),
        row["candidate_id"]))
    pending.remove(descriptor)
    state.setdefault("dispatched_ids", []).append(descriptor["candidate_id"])
    state["dispatch_count"] = int(state.get("dispatch_count", 0)) + 1
    return descriptor


def generate_timing_geometry_descriptors(data, electrical_descriptors, paths,
        endpoint_slacks, geometry, *, eligible, protected, suffixes,
        capacity_fraction, displacement_cap_um, options):
    """Emit at most four matched pose pairs under fixed early/native budgets."""
    max_seeds = _bounded(options, "max_seeds", 4, 8)
    max_targets = _bounded(options, "max_targets", 12, 16)
    max_cells = _bounded(options, "max_cells", 16, 16)
    descriptor_cap = _bounded(options, "descriptor_cap", 8, 16)
    seed_states = _bounded(options, "state_cap_per_seed", 4096, 8192)
    state_cap = _bounded(options, "state_cap", 16384, 32768)
    max_paths = _bounded(options, "max_representative_paths", 64, 128)
    max_segments = _bounded(options, "max_path_segments", 4096, 8192)
    design_wall = float(options.get("design_wall_seconds", 60))
    if not 0 < design_wall <= 120:
        raise ValueError("design_wall_seconds must be in (0,120]")
    representatives, groups, path_bounds = _path_groups(
        data, paths, max_paths=max_paths, max_segments=max_segments)
    regions = _electrical_regions(data, electrical_descriptors, max_seeds,
                                  max_targets, 4)
    common_limits = {
        "max_targets": max_targets,
        "max_collateral": _bounded(options, "max_collateral", 4, 4),
        "max_rows": _bounded(options, "max_rows", 12, 32),
        "max_slots": _bounded(options, "max_slots", 8, 32),
        "row_scan_cap": _bounded(options, "row_scan_cap", 128, 512),
        "state_cap_per_seed": max(1, seed_states // 2),
        "solutions_per_seed": _bounded(options, "solutions_per_seed", 2, 4),
        "helper_wall_seconds": float(options.get("helper_wall_seconds", 5)),
        "helper_cpu_seconds": int(options.get("helper_cpu_seconds", 4)),
        "helper_memory_mib": int(options.get("helper_memory_mib", 256)),
        "search_radius_um": float(options.get("search_radius_um", 50)),
    }
    if not (0 < common_limits["helper_wall_seconds"] <= 10
            and 1 <= common_limits["helper_cpu_seconds"] <= 8
            and 128 <= common_limits["helper_memory_mib"] <= 512):
        raise ValueError("invalid isolated helper limits")
    emitted, seen = [], set()
    started = time.monotonic()
    charged_states = measured_states = 0
    features = []
    failures = {"capacity": 0, "placement": 0, "proxy": 0,
                "indistinct": 0, "bounds": 0}
    supported_debt = sum(path["weight"] for path in representatives)
    qualifying = 0
    for pair_index, region in enumerate(regions):
        seed, sources = region["alternatives"][0]
        targets = dict(seed["targets"])
        pair_id = "pose_pair_" + digest({
            "component": region["component"],
            "targets": dict(sorted(targets.items())),
            "source_ids": [row.get("candidate_id") for row in sources]})[:20]
        pair_failure = None
        if not targets or len(targets) > max_targets:
            failures["bounds"] += 1
            pair_failure = "target_map_outside_timing_geometry_bounds"
        elif not _capacity_ok(data, targets, suffixes, capacity_fraction):
            failures["capacity"] += 1
            pair_failure = "capacity_complete_map_failed_recheck"
        elif (charged_states >= state_cap
              or time.monotonic() - started >= design_wall):
            failures["bounds"] += 1
            pair_failure = "host_planning_budget_exhausted"
        if pair_failure:
            pair = [_failure_descriptor(seed, "control", pair_id, pair_failure,
                                        pair_index, 0),
                    _failure_descriptor(seed, "timing", pair_id, pair_failure,
                                        pair_index, 1)]
            emitted.extend(pair[:max(0, descriptor_cap - len(emitted))])
            features.append({"component": region["component"],
                             "pair_id": pair_id, "targets": len(targets),
                             "qualified_timing_pair": False,
                             "emitted_roles": ["control", "timing"],
                             "status": pair_failure})
            continue
        origins = preferred_origins(data, geometry, targets, representatives)
        per_call = min(max(1, seed_states // 2), state_cap - charged_states)
        if per_call < 1:
            break
        limits = {**common_limits, "state_cap_per_seed": per_call}
        control = plan_joint_rows(
            data, targets, eligible=eligible, protected=protected,
            suffixes=suffixes, displacement_cap_um=displacement_cap_um,
            limits=limits)
        control["state_cap_per_seed"] = per_call
        c_measured = int(control.get("states_measured", control.get("states", 0)))
        c_charged = int(control.get("states_charged", control.get("states", 0)))
        measured_states += c_measured
        charged_states += min(per_call, max(0, c_charged))
        remaining_seed = max(0, seed_states - min(per_call, max(0, c_charged)))
        remaining_global = max(0, state_cap - charged_states)
        timing = {"plans": [], "states": 0, "states_measured": 0,
                  "states_charged": 0, "status": "unsupported_geometry"}
        if origins and remaining_seed and remaining_global:
            timing_grant = min(remaining_seed, remaining_global)
            timing = plan_joint_rows(
                data, targets, eligible=eligible, protected=protected,
                suffixes=suffixes, displacement_cap_um=displacement_cap_um,
                limits={**common_limits, "state_cap_per_seed": timing_grant},
                preferred_origins=origins)
            timing["state_cap_per_seed"] = timing_grant
            measured_states += int(timing.get("states_measured", timing.get("states", 0)))
            charged_states += min(timing_grant, max(0, int(
                timing.get("states_charged", timing.get("states", 0)))))
        if not control.get("plans"):
            failures["placement"] += 1
        candidates = []
        proxy_error = None
        for role, result in (("control", control), ("timing", timing)):
            for placement in result.get("plans", ()):
                if len(placement["placements"]) > max_cells:
                    failures["bounds"] += 1
                    continue
                identity = plan_identity(targets, placement["placements"])
                proxy = {"status": "unsupported",
                         "proxy_is_not_timing_or_rc_prediction": True}
                try:
                    proxy = score_pose(data, geometry, targets,
                                       placement["placements"], suffixes,
                                       representatives, groups)
                except (KeyError, TypeError, ValueError) as exc:
                    proxy_error = str(exc)
                candidates.append((role, identity, proxy, placement, result))
        controls = [row for row in candidates if row[0] == "control"]
        timings = [row for row in candidates if row[0] == "timing"]
        scored_controls = [row for row in controls
                           if "worst_normalized_geometric_cost" in row[2]]
        scored_timings = [row for row in timings
                          if "worst_normalized_geometric_cost" in row[2]]
        if candidates and not scored_controls and not scored_timings:
            failures["proxy"] += 1
        control_row = scored_controls[0] if scored_controls else (
            controls[0] if controls else None)
        scored_timings.sort(key=lambda row: (
            row[2]["worst_normalized_geometric_cost"],
            row[2]["debt_weighted_mean_normalized_geometric_cost"],
            sum(record["reference_displacement_um"]
                for record in row[3]["placements"].values()), row[1]))
        timing_row = next((row for row in scored_timings
            if scored_controls and row[1] != control_row[1]
            and row[2]["worst_normalized_geometric_cost"]
                <= control_row[2]["worst_normalized_geometric_cost"]
            and row[2]["debt_weighted_mean_normalized_geometric_cost"]
                <= control_row[2]["debt_weighted_mean_normalized_geometric_cost"]
            and (row[2]["worst_normalized_geometric_cost"]
                 < control_row[2]["worst_normalized_geometric_cost"]
                 or row[2]["debt_weighted_mean_normalized_geometric_cost"]
                 < control_row[2]["debt_weighted_mean_normalized_geometric_cost"])), None)
        qualified = timing_row is not None
        if qualified:
            qualifying += 1
            selected = [control_row, timing_row]
        elif controls:
            # Unsupported/tied/non-Pareto timing geometry falls back to two
            # ordinary legal control poses without changing the tier map.
            selected = controls[:2]
        else:
            # A failed control is a charged slot but cannot suppress a legal
            # timing pose.  Its mate remains independently measurable.
            selected = timings[:1]
        if len(selected) < 2:
            failures["indistinct"] += 1
        emitted_roles = []
        pair_descriptors = []
        for index, row in enumerate(selected[:2]):
            if qualified:
                role = row[0]
            elif controls:
                role = "control" if index == 0 else "control_alternate"
            else:
                role = "timing_unmatched"
            member_index = 0 if role == "control" else 1
            descriptor = _descriptor(seed, row[3], row[4], role, pair_id,
                                     row[2], max_cells, pair_index, member_index)
            physical = descriptor["explicit_ordinary_plan"]["identity"]
            if physical in seen:
                descriptor = _failure_descriptor(
                    seed, role, pair_id, "duplicate_legal_pose_identity",
                    pair_index, member_index)
            else:
                seen.add(physical)
            pair_descriptors.append(descriptor)
            emitted_roles.append(role)
        if not controls:
            pair_descriptors.insert(0, _failure_descriptor(
                seed, "control", pair_id, "control_placement_failed",
                pair_index, 0))
            emitted_roles.insert(0, "control")
        while len(pair_descriptors) < 2:
            member_index = len(pair_descriptors)
            role = "timing" if member_index else "control"
            reason = ("timing_pose_unavailable" if member_index
                      else "control_pose_unavailable")
            pair_descriptors.append(_failure_descriptor(
                seed, role, pair_id, reason, pair_index, member_index))
            emitted_roles.append(role)
        # Normalize the fixed order regardless of which member was legal.
        pair_descriptors.sort(key=lambda row: row["timing_geometry_evidence"]["member_index"])
        emitted.extend(pair_descriptors[:max(0, descriptor_cap - len(emitted))])
        features.append({
            "component": region["component"], "pair_id": pair_id,
            "targets": len(targets), "preferred_origins": len(origins),
            "qualified_timing_pair": qualified, "emitted_roles": emitted_roles,
            "control_status": control.get("status"),
            "timing_status": timing.get("status"),
            "proxy_error": proxy_error,
        })
    return {
        "schema": "general_reassign_timing_geometry_generation_v1",
        "descriptors": emitted, "features": features,
        "feature_gate": {
            "qualified_seed_fraction": qualifying / max(1, len(regions)),
            "supported_representative_debt": supported_debt,
            "enabled": qualifying > 0 and supported_debt > 0,
            "uses_design_name": False, "uses_routed_metrics": False,
        },
        "resource_accounting": {
            "states_measured": measured_states,
            "states_charged": charged_states, "state_cap": state_cap,
            "state_cap_per_seed": seed_states,
            "helper_memory_mib": common_limits["helper_memory_mib"],
            "helper_cpu_seconds": common_limits["helper_cpu_seconds"],
            "helper_wall_seconds": common_limits["helper_wall_seconds"],
            "elapsed_seconds": time.monotonic() - started,
        },
        "path_bounds": path_bounds, "representative_paths": len(representatives),
        "failures": failures, "same_map_matched_native_measurement": True,
        "proxy_is_not_timing_or_rc_prediction": True,
    }
