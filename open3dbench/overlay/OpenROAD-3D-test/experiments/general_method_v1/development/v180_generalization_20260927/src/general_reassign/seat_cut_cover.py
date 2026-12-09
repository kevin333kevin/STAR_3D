"""Fresh-B occupied-seat exchanges ranked by joint endpoint cut coverage.

The host constructs a bounded domain of reciprocal ordinary-cell exchanges.
Every atom swaps two existing poses while each logical instance receives only
its paired tier master. The optimizer emits four joint maps and four local
controls before the first native measurement.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from .common import digest
from .inventory import component_groups, is_hbt, tier
from .joint_row_assignment import plan_identity
from .placement import manhattan
from .row_geometry import canonical, dimensions, fits, orientations
from .seat_cut_helper import whole_map_cut
from .topology import paired_master


SLOT_CASES = (
    ("wns_geometry", 16),
    ("wns_load", 32),
    ("tns_geometry", 32),
    ("tns_load", 64),
)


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


def _fixed(instance, protected):
    return (instance["name"] in protected or is_hbt(instance)
            or instance.get("block") or instance.get("sequential")
            or instance.get("dont_touch")
            or instance.get("status") in {"LOCKED", "FIRM", "COVER"})


def _origin(master):
    value = master.get("origin", [0, 0])
    return tuple(int(item) for item in value)


def _pin_interface(master):
    return tuple(sorted((name, pin.get("io"))
                        for name, pin in master.get("pins", {}).items()))


def _row_index(data):
    by_y = defaultdict(list)
    for row in data.get("rows", ()):
        by_y[int(row["box"][1])].append(row)
    result = {}
    for name, instance in data["instances"].items():
        if is_hbt(instance) or instance.get("block"):
            continue
        master = data["masters"].get(instance["master"], {})
        matches = [row for row in by_y.get(int(instance["box"][1]), ())
                   if fits(instance, master, row)]
        if len(matches) == 1:
            result[name] = matches[0]
    return result


def _paired_record(data, name, suffixes, eligible, protected, rows):
    instance = data["instances"].get(name)
    if (instance is None or name not in eligible or name not in rows
            or _fixed(instance, protected)):
        return None
    destination = paired_master(instance["master"], suffixes)
    source_model = data["masters"].get(instance["master"])
    target_model = data["masters"].get(destination)
    if destination is None or source_model is None or target_model is None:
        return None
    if (_pin_interface(source_model) != _pin_interface(target_model)
            or _origin(source_model) != _origin(target_model)):
        return None
    current_size = dimensions(source_model, instance["orient"])
    target_size = dimensions(target_model, instance["orient"])
    if current_size is None or target_size is None:
        return None
    return {
        "name": name, "source_master": instance["master"],
        "target_master": destination, "tier": tier(instance["master"], suffixes),
        "destination_tier": tier(destination, suffixes),
        "xy": list(instance["xy"]), "box": list(instance["box"]),
        "orient": instance["orient"], "canonical_orient": canonical(instance["orient"]),
        "row": rows[name], "current_size": current_size,
        "target_size": target_size, "site": source_model.get("site"),
        "target_site": target_model.get("site"), "origin": _origin(source_model),
    }


def _exact_atom(left, right, data, suffixes, displacement_cap_um):
    """Return a reciprocal pose atom, or None if either complete pose is invalid."""
    if (left["name"] == right["name"] or left["tier"] == right["tier"]
            or left["canonical_orient"] != right["canonical_orient"]):
        return None
    # Both target models must occupy exactly the other tier's vacated box.
    if (tuple(left["target_size"]) != tuple(right["current_size"])
            or tuple(right["target_size"]) != tuple(left["current_size"])
            or left["target_site"] != right["row"].get("site")
            or right["target_site"] != left["row"].get("site")
            or left["origin"] != right["origin"]):
        return None
    if (left["canonical_orient"] not in orientations(
            data["masters"][left["target_master"]], right["row"])
            or right["canonical_orient"] not in orientations(
                data["masters"][right["target_master"]], left["row"])):
        return None
    left_box = [right["xy"][0], right["xy"][1],
                right["xy"][0] + left["target_size"][0],
                right["xy"][1] + left["target_size"][1]]
    right_box = [left["xy"][0], left["xy"][1],
                 left["xy"][0] + right["target_size"][0],
                 left["xy"][1] + right["target_size"][1]]
    if left_box != right["box"] or right_box != left["box"]:
        return None
    distance = manhattan(left["xy"], right["xy"])
    distance_um = distance / int(data["dbu"])
    if (displacement_cap_um is not None
            and distance_um > float(displacement_cap_um) + 1e-9):
        return None
    names = sorted((left["name"], right["name"]))
    members = {left["name"]: left, right["name"]: right}
    token = digest({"members": names,
                    "targets": {name: members[name]["target_master"] for name in names},
                    "poses": {left["name"]: right["xy"], right["name"]: left["xy"]}})
    return {
        "atom_id": "a_" + token[:20], "members": names,
        "targets": {name: members[name]["target_master"] for name in names},
        "poses": {
            left["name"]: {"xy": list(right["xy"]), "row": right["row"]["name"],
                           "orient": left["orient"], "box": left_box},
            right["name"]: {"xy": list(left["xy"]), "row": left["row"]["name"],
                            "orient": right["orient"], "box": right_box},
        },
        "distance_dbu": distance, "distance_um": distance_um,
        "occupancy_rectangles_preserved": True,
        "per_tier_ordinary_area_preserved": True,
    }


def _path_support(paths, endpoint_slacks, eligible, max_paths, max_stages):
    selected, stages = [], 0
    ordered = sorted((path for path in paths
                      if path.get("mode") == "max"
                      and path.get("endpoint") in endpoint_slacks
                      and math.isfinite(float(endpoint_slacks[path["endpoint"]]))
                      and float(endpoint_slacks[path["endpoint"]]) < 0),
                     key=lambda path: (float(endpoint_slacks[path["endpoint"]]),
                                       int(path.get("path_rank", 0)),
                                       path.get("endpoint", "")))
    for path in ordered:
        names = [name for name in path.get("cells", ()) if name in eligible]
        if not names or len(selected) >= max_paths or stages + len(names) > max_stages:
            continue
        selected.append(path)
        stages += len(names)
    support = defaultdict(dict)
    delay = defaultdict(float)
    endpoint_groups = {}
    for path in selected:
        endpoint = path["endpoint"]
        debt = max(0.0, -float(endpoint_slacks[endpoint]))
        endpoint_groups[endpoint] = path.get("startpoint", "")
        for name in path.get("cells", ()):
            if name in eligible:
                support[name][endpoint] = max(support[name].get(endpoint, 0.0), debt)
        for arc in path.get("arcs", ()):
            if arc.get("instance") in eligible:
                delay[arc["instance"]] = max(delay[arc["instance"]],
                                              max(0.0, float(arc.get("delay_ns", 0.0))))
    return selected, support, delay, endpoint_groups, {
        "input_negative_paths": len(ordered), "retained_paths": len(selected),
        "retained_stages": stages, "path_cap": max_paths,
        "stage_cap": max_stages, "truncated": len(selected) < len(ordered),
    }


def _component_support(data, direct_support, eligible, terminal_cap, suffixes,
                       component_cap, terminal_total_cap):
    cell_groups = defaultdict(set)
    group_rows = {}
    unsupported = 0
    unsupported_cells = set()
    groups = component_groups(data)
    if len(groups) > component_cap:
        raise HostBudgetExceeded("logical_component_count", len(groups),
                                 component_cap)
    terminal_total = sum(len(group["endpoints"]) for group in groups)
    if terminal_total > terminal_total_cap:
        raise HostBudgetExceeded("logical_component_terminal_total",
                                 terminal_total, terminal_total_cap)
    for group in groups:
        ordinary = sorted({row["name"] for row in group["endpoints"]
                           if row["kind"] == "I" and row["name"] in data["instances"]
                           and not is_hbt(data["instances"][row["name"]])})
        if len(group["endpoints"]) > terminal_cap:
            unsupported += 1
            unsupported_cells.update(ordinary)
            continue
        for name in ordinary:
            cell_groups[name].add(group["key"])
        support = {}
        for name in ordinary:
            for endpoint, debt in direct_support.get(name, {}).items():
                support[endpoint] = max(support.get(endpoint, 0.0), debt)
        endpoints = []
        for pin in group["endpoints"]:
            before_tier = None
            if pin["kind"] == "I" and pin["name"] in data["instances"]:
                before_tier = tier(data["instances"][pin["name"]]["master"],
                                   suffixes)
            endpoints.append({
                "kind": pin["kind"], "name": pin["name"],
                "pin": pin.get("pin", ""), "io": pin.get("io"),
                "before_tier": before_tier,
            })
        group_rows[group["key"]] = {
            "ordinary": ordinary,
            "drivers": sorted({row["name"] for row in group["endpoints"]
                               if row["kind"] == "I" and row.get("io") == "OUTPUT"}),
            "receivers": sorted({row["name"] for row in group["endpoints"]
                                 if row["kind"] == "I" and row.get("io") == "INPUT"}),
            "terminals": len(group["endpoints"]), "support": support,
            "endpoints": endpoints,
            "physical_nets": list(group["nets"]),
            "fixed_B_hbts": [{"name": name,
                                "master": data["instances"][name]["master"]}
                               for name in group["hbts"]],
        }
    inherited = defaultdict(dict)
    roles = defaultdict(set)
    for key, row in group_rows.items():
        if not row["support"]:
            for name in row["ordinary"]:
                roles[name].add("unobserved_component_context")
            continue
        direct_driver = any(name in direct_support for name in row["drivers"])
        for name in row["ordinary"]:
            if name not in eligible:
                continue
            for endpoint, debt in row["support"].items():
                inherited[name][endpoint] = max(inherited[name].get(endpoint, 0.0), debt)
            if name in row["drivers"]:
                roles[name].add("driver")
            elif direct_driver and name in row["receivers"]:
                roles[name].add("receiver_only_fallback")
            else:
                roles[name].add("component_context")
    return (cell_groups, group_rows, inherited, roles, unsupported,
            unsupported_cells)


def build_seat_domains(data, paths, endpoint_slacks, *, suffixes, eligible,
                       protected, displacement_cap_um, options):
    """Build compact reciprocal atoms solely from current fixed-B inputs."""
    max_paths = _bounded(options, "max_representative_paths", 256, 1024)
    max_stages = _bounded(options, "max_path_stages", 16384, 65536)
    max_variables = _bounded(options, "max_variables", 256, 1024)
    max_partners = _bounded(options, "partners_per_variable", 16, 64)
    max_atoms = _bounded(options, "max_atoms", 4096, 16384)
    terminal_cap = _bounded(options, "component_terminal_cap", 4096, 16384)
    instance_cap = _bounded(options, "max_inventory_instances", 250000, 2000000)
    component_cap = _bounded(options, "max_component_groups", 250000, 2000000)
    terminal_total_cap = _bounded(
        options, "max_component_terminals_total", 1000000, 8000000)
    endpoint_cap = _bounded(options, "max_endpoint_table", 250000, 2000000)
    input_path_cap = _bounded(options, "max_input_paths", 10000, 100000)
    row_cap = _bounded(options, "max_rows", 250000, 2000000)
    net_cap = _bounded(options, "max_nets", 250000, 2000000)
    net_pin_cap = _bounded(options, "max_net_pins", 1000000, 8000000)
    partner_bucket_cap = _bounded(
        options, "max_partner_bucket", 100000, 1000000)
    if len(data.get("instances", {})) > instance_cap:
        raise HostBudgetExceeded("inventory_instances",
                                 len(data.get("instances", {})), instance_cap)
    if len(data.get("rows", ())) > row_cap:
        raise HostBudgetExceeded("rows", len(data.get("rows", ())), row_cap)
    if len(data.get("nets", {})) > net_cap:
        raise HostBudgetExceeded("nets", len(data.get("nets", {})), net_cap)
    net_pin_total = sum(len(net.get("pins", ()))
                        for net in data.get("nets", {}).values())
    if net_pin_total > net_pin_cap:
        raise HostBudgetExceeded("net_pins", net_pin_total, net_pin_cap)
    if len(endpoint_slacks) > endpoint_cap:
        raise HostBudgetExceeded("endpoint_table", len(endpoint_slacks),
                                 endpoint_cap)
    if len(paths) > input_path_cap:
        raise HostBudgetExceeded("input_paths", len(paths), input_path_cap)
    selected, direct, delays, launch_groups, path_bounds = _path_support(
        paths, endpoint_slacks, eligible, max_paths, max_stages)
    (cell_groups, groups, inherited, roles, unsupported,
     unsupported_cells) = _component_support(
        data, direct, eligible, terminal_cap, suffixes, component_cap,
        terminal_total_cap)
    support = defaultdict(dict)
    for name in set(direct) | set(inherited):
        for endpoint, debt in {**inherited.get(name, {}), **direct.get(name, {})}.items():
            support[name][endpoint] = debt
    # Preserve direct stage delay, direct debt, and receiver-only fallback as
    # separate lanes.  A large fanout must not lexically crowd every observed
    # stage out of the fixed variable grant.
    direct_by_debt = sorted(direct, key=lambda name: (
        -sum(direct[name].values()), -len(direct[name]),
        -delays.get(name, 0.0), name))
    direct_by_delay = sorted(direct, key=lambda name: (
        -delays.get(name, 0.0), -sum(direct[name].values()), name))
    receiver_only = sorted((name for name in inherited if name not in direct),
        key=lambda name: (-sum(inherited[name].values()),
                          -len(inherited[name]), name))
    ranked_variables = []
    queues = (direct_by_debt, direct_by_delay, receiver_only)
    for index in range(max(map(len, queues), default=0)):
        for queue in queues:
            if (index < len(queue) and queue[index] not in ranked_variables):
                ranked_variables.append(queue[index])
                if len(ranked_variables) >= max_variables:
                    break
        if len(ranked_variables) >= max_variables:
            break
    rows = _row_index(data)
    records = {}
    for name in eligible:
        record = _paired_record(data, name, suffixes, eligible, protected, rows)
        if record is not None:
            records[name] = record
    buckets = defaultdict(list)
    for name, record in records.items():
        key = (record["tier"], tuple(record["current_size"]),
               record["canonical_orient"])
        buckets[key].append(name)
    if any(len(bucket) > partner_bucket_cap for bucket in buckets.values()):
        largest = max(map(len, buckets.values()), default=0)
        raise HostBudgetExceeded("compatible_seat_bucket", largest,
                                 partner_bucket_cap)
    atoms, seen = [], set()
    seatless = 0
    incomplete_component_rejections = 0
    for name in ranked_variables:
        left = records.get(name)
        if left is None or name in unsupported_cells:
            seatless += 1
            continue
        key = (left["destination_tier"], tuple(left["target_size"]),
               left["canonical_orient"])
        candidates = []
        for other_name in buckets.get(key, ()):
            if other_name == name:
                continue
            right = records[other_name]
            if other_name in unsupported_cells:
                incomplete_component_rejections += 1
                continue
            distance = manhattan(left["xy"], right["xy"])
            if (displacement_cap_um is not None and
                    distance > float(displacement_cap_um) * int(data["dbu"]) + 1e-6):
                continue
            atom = _exact_atom(left, right, data, suffixes,
                               displacement_cap_um)
            if atom is None:
                continue
            atom["supported_endpoints"] = dict(sorted({
                **support.get(left["name"], {}),
                **support.get(right["name"], {})}.items()))
            atom["direct_supported_endpoints"] = dict(sorted({
                **direct.get(left["name"], {}),
                **direct.get(right["name"], {})}.items()))
            atom["groups"] = sorted(cell_groups.get(left["name"], set())
                                    | cell_groups.get(right["name"], set()))
            atom["after_tiers"] = {
                left["name"]: left["destination_tier"],
                right["name"]: right["destination_tier"],
            }
            atom["roles"] = {member: sorted(roles.get(member, {"unobserved_donor"}))
                             for member in atom["members"]}
            atom["unknown_donor_path_count"] = sum(
                member not in direct for member in atom["members"])
            atom["max_stage_delay_ns"] = max(delays.get(member, 0.0)
                                              for member in atom["members"])
            risk = sum(direct.get(right["name"], {}).values())
            candidates.append((distance, risk, atom["atom_id"], atom))
        # Alternate nearest geometry and low observed donor risk before cutoff.
        by_distance = sorted(candidates, key=lambda item: (item[0], item[1], item[2]))
        by_risk = sorted(candidates, key=lambda item: (item[1], item[0], item[2]))
        retained = []
        for index in range(max(len(by_distance), len(by_risk))):
            for queue in (by_distance, by_risk):
                if index < len(queue) and queue[index][3]["atom_id"] not in {
                        item["atom_id"] for item in retained}:
                    retained.append(queue[index][3])
                    if len(retained) >= max_partners:
                        break
            if len(retained) >= max_partners:
                break
        if not retained:
            seatless += 1
        for atom in retained:
            if atom["atom_id"] not in seen:
                seen.add(atom["atom_id"])
                atoms.append(atom)
                if len(atoms) >= max_atoms:
                    break
        if len(atoms) >= max_atoms:
            break
    endpoint_payload = {
        endpoint: {"slack_ns": float(slack),
                   "debt_ns": max(0.0, -float(slack)),
                   "launch_group": launch_groups.get(endpoint, "")}
        for endpoint, slack in sorted(endpoint_slacks.items())
        if slack is not None and math.isfinite(float(slack)) and float(slack) < 0
    }
    affected_group_keys = {key for atom in atoms for key in atom["groups"]}
    compact_groups = {key: {
        "ordinary": row["ordinary"], "drivers": row["drivers"],
        "receivers": row["receivers"], "terminals": row["terminals"],
        "endpoints": row["endpoints"],
        "physical_nets": row["physical_nets"],
        "fixed_B_hbts": row["fixed_B_hbts"]}
        for key, row in groups.items() if key in affected_group_keys}
    diagnostics = {
        "schema": "general_reassign_seat_domain_v1",
        "path_bounds": path_bounds, "variables_considered": len(ranked_variables),
        "variables_without_complete_seat": seatless,
        "reciprocal_atoms": len(atoms), "atom_cap": max_atoms,
        "component_terminal_cap": terminal_cap,
        "unsupported_oversize_components": unsupported,
        "atoms_rejected_for_incomplete_components": incomplete_component_rejections,
        "all_accepted_atom_incident_components_complete": True,
        "complete_endpoint_table_retained": True,
        "historical_inputs": False, "routed_inputs": False,
        "receiver_only_fallback_variables": sum(
            "receiver_only_fallback" in roles.get(name, ()) for name in ranked_variables),
        "resource_caps": {
            "inventory_instances": instance_cap, "rows": row_cap,
            "nets": net_cap, "net_pins": net_pin_cap,
            "component_groups": component_cap,
            "component_terminals_total": terminal_total_cap,
            "component_terminals_each": terminal_cap,
            "endpoint_table": endpoint_cap, "input_paths": input_path_cap,
            "partner_bucket": partner_bucket_cap,
        },
    }
    return {"atoms": atoms, "endpoints": endpoint_payload,
            "groups": compact_groups, "diagnostics": diagnostics}


def _run_helper(problem, options):
    helper = Path(__file__).with_name("seat_cut_helper.py")
    memory_mib = _bounded(options, "helper_memory_mib", 1024, 2048)
    cpu_seconds = _bounded(options, "helper_cpu_seconds", 60, 120)
    wall_seconds = _bounded(options, "helper_wall_seconds", 80, 180)
    max_io = _bounded(options, "max_helper_io_bytes", 64 * 1024 * 1024,
                      128 * 1024 * 1024)
    payload = json.dumps(problem, sort_keys=True, separators=(",", ":"))
    if len(payload.encode()) > max_io:
        return {"status": "helper_input_too_large", "cases": [],
                "input_bytes": len(payload.encode())}
    with tempfile.TemporaryDirectory(prefix="seat_cut_") as directory:
        source, destination = Path(directory) / "input.json", Path(directory) / "output.json"
        source.write_text(payload)

        command = ["/usr/bin/prlimit", f"--as={memory_mib * 2**20}",
                   f"--cpu={cpu_seconds}:{cpu_seconds + 2}", "--",
                   sys.executable, "-B", str(helper), str(source), str(destination)]
        try:
            completed = subprocess.run(command, check=False, timeout=wall_seconds,
                                       stdin=subprocess.DEVNULL,
                                       capture_output=True, text=True,
                                       env=dict(os.environ))
        except subprocess.TimeoutExpired:
            return {"status": "helper_timeout", "cases": []}
        if completed.returncode != 0 or not destination.exists():
            return {"status": "helper_failed", "cases": [],
                    "returncode": completed.returncode,
                    "stderr": completed.stderr[-2000:]}
        if destination.stat().st_size > max_io:
            return {"status": "helper_output_too_large", "cases": []}
        return json.loads(destination.read_text())


def _placement_record(data, name, target, pose):
    before = data["instances"][name]
    return {
        "kind": "reassignment", "master": target,
        "before_xy": list(before["xy"]),
        "before_orient": before["orient"],
        "xy": list(pose["xy"]), "orient": pose["orient"],
        "box": list(pose["box"]), "row": pose["row"],
        "distance_um": manhattan(before["xy"], pose["xy"]) / int(data["dbu"]),
    }


def certify_occupied_seat_map(data, atoms, *, slot, case, role,
                              suffixes=None):
    suffixes = suffixes or {"bottom": "_bottom", "upper": "_upper"}
    targets, placements, members = {}, {}, set()
    source_rectangles, target_rectangles = defaultdict(list), defaultdict(list)
    for atom in atoms:
        if members & set(atom["members"]):
            raise ValueError("occupied-seat map contains a shared member")
        members.update(atom["members"])
        for name in atom["members"]:
            target = atom["targets"][name]
            targets[name] = target
            placements[name] = _placement_record(data, name, target, atom["poses"][name])
            source = data["instances"][name]
            source_rectangles[tier(source["master"], suffixes)].append(tuple(source["box"]))
            target_rectangles[tier(target, suffixes)].append(tuple(atom["poses"][name]["box"]))
    if not targets:
        raise ValueError("occupied-seat map is empty")
    if {key: sorted(value) for key, value in source_rectangles.items()} != {
            key: sorted(value) for key, value in target_rectangles.items()}:
        raise ValueError("occupied-seat map does not preserve per-tier rectangles")
    identity = plan_identity(targets, placements)
    certificate = {
        "schema": "general_reassign_explicit_ordinary_plan_v1",
        "reference": "fixed_B", "identity": identity,
        "placements": placements, "repair_steps": [],
        "solver": {
            "family": "occupied_seat_reciprocal_exchange",
            "slot": slot, "case": case, "role": role,
            "atom_count": len(atoms), "max_atoms": dict(SLOT_CASES)[case],
            "ordinary_occupancy_rectangles_exact": True,
            "per_tier_ordinary_area_exact": True,
            "undeclared_cells_fixed": True,
            "capacity_expansion_forbidden": True,
            "collateral_row_packing_forbidden": True,
        },
    }
    return targets, certificate, identity


def _failure(slot, case, role, reason, diagnostics):
    value = {
        "family": "seat_cut_cover", "targets": {}, "lane": case[:3],
        "lane_score": 0.0,
        "source": "current_invocation_fixed_B_paths_endpoints_and_geometry",
        "rationale": "charged occupied-seat host failure",
        "host_failure": {"reason": reason, "native_attempted": False},
        "seat_cut_evidence": {
            "slot": slot, "case": case, "role": role,
            "host_failure_consumes_registered_slot": True,
            "same_invocation_routed_feedback": False,
            "predicted_relief_ns": None,
            "domain_diagnostics": diagnostics,
        },
    }
    token = digest(value)
    return {**value, "candidate_id": "host_" + token[:20],
            "descriptor_digest": token}


def propose_seat_cut_maps(data, paths, endpoint_slacks, *, suffixes, eligible,
                          protected, displacement_cap_um, options):
    """Return exactly C0,J0,...,C3,J3, all bound before native execution."""
    try:
        domain = build_seat_domains(
            data, paths, endpoint_slacks, suffixes=suffixes,
            eligible=set(eligible), protected=set(protected),
            displacement_cap_um=displacement_cap_um, options=options)
    except HostBudgetExceeded as exc:
        diagnostics = {
            "schema": "general_reassign_seat_domain_v1",
            "host_budget_exceeded": True,
            "resource": exc.resource, "observed": exc.observed,
            "cap": exc.cap, "native_calls": 0,
            "complete_endpoint_table_retained": False,
            "historical_inputs": False, "routed_inputs": False,
        }
        descriptors = []
        slot_index = 0
        for case, _cap in SLOT_CASES:
            for role in ("control", "joint"):
                slot = f"{'C' if role == 'control' else 'J'}{slot_index // 2}"
                descriptors.append(_failure(
                    slot, case, role, "host_budget_exceeded: " + str(exc),
                    diagnostics))
                slot_index += 1
        return descriptors, {**diagnostics, "slots": [
            {"slot": row["seat_cut_evidence"]["slot"],
             "candidate_id": row["candidate_id"], "host_failure": True,
             "targets": 0} for row in descriptors]}
    problem = {
        "schema": "general_reassign_seat_cut_problem_v1",
        "atoms": [{key: atom[key] for key in (
            "atom_id", "members", "supported_endpoints",
            "direct_supported_endpoints", "groups", "distance_dbu",
            "after_tiers", "unknown_donor_path_count", "max_stage_delay_ns")}
                  for atom in domain["atoms"]],
        "endpoints": domain["endpoints"], "groups": domain["groups"],
        "cases": [{"name": name, "max_atoms": cap} for name, cap in SLOT_CASES],
        "limits": {
            "beam_width": _bounded(options, "beam_width", 16, 64),
            "children_per_state": _bounded(options, "children_per_state", 16, 64),
            "states_per_case": _bounded(options, "states_per_case", 16384, 65536),
            "control_atoms": _bounded(options, "control_atoms", 4, 8),
        },
    }
    helper = _run_helper(problem, options) if domain["atoms"] else {
        "status": "unsupported_empty_domain", "cases": []}
    by_id = {atom["atom_id"]: atom for atom in domain["atoms"]}
    cases = {row["name"]: row for row in helper.get("cases", ())}
    descriptors, identities = [], set()
    slot_index = 0
    for case, cap in SLOT_CASES:
        row = cases.get(case, {})
        for role, key in (("control", "control_atom_ids"),
                          ("joint", "joint_atom_ids")):
            slot = f"{'C' if role == 'control' else 'J'}{slot_index // 2}"
            ids = row.get(key, ())
            reason = None
            if helper.get("status") != "complete":
                reason = helper.get("status", "helper_failed")
            elif not ids:
                reason = row.get("failure_reason", "unsupported_empty_case")
            elif len(ids) > (4 if role == "control" else cap):
                reason = "helper_atom_cap_violation"
            elif any(atom_id not in by_id for atom_id in ids):
                reason = "helper_unknown_atom"
            if reason is not None:
                descriptors.append(_failure(slot, case, role, reason,
                                            domain["diagnostics"]))
                slot_index += 1
                continue
            atoms = [by_id[atom_id] for atom_id in ids]
            cut = whole_map_cut(atoms, domain["groups"], details=True)
            try:
                targets, certificate, identity = certify_occupied_seat_map(
                    data, atoms, slot=slot, case=case, role=role,
                    suffixes=suffixes)
            except ValueError as exc:
                descriptors.append(_failure(slot, case, role,
                    "certificate: " + str(exc), domain["diagnostics"]))
                slot_index += 1
                continue
            if identity in identities:
                descriptors.append(_failure(slot, case, role,
                    "duplicate_registered_map", domain["diagnostics"]))
                slot_index += 1
                continue
            identities.add(identity)
            endpoints = sorted({endpoint for atom in atoms
                                for endpoint in atom["supported_endpoints"]})
            value = {
                "family": "seat_cut_cover", "targets": dict(sorted(targets.items())),
                "lane": "wns" if case.startswith("wns") else "tns",
                "lane_score": sum(domain["endpoints"][endpoint]["debt_ns"]
                                  for endpoint in endpoints),
                "source": "current_invocation_fixed_B_paths_endpoints_and_geometry",
                "rationale": "joint endpoint cut coverage with certified reciprocal occupied seats",
                "explicit_ordinary_plan": certificate,
                "seat_cut_evidence": {
                    "slot": slot, "case": case, "role": role,
                    "atom_ids": list(ids), "atom_count": len(ids),
                    "changed_ordinary_cells": len(targets),
                    "supported_endpoints": len(endpoints),
                    "supported_endpoint_debt_ns": sum(
                        domain["endpoints"][endpoint]["debt_ns"] for endpoint in endpoints),
                    "affected_complete_components": cut[
                        "affected_complete_components"],
                    "changed_cut_components": cut["changed_cut_components"],
                    "changed_receiver_relation_pins": cut[
                        "changed_receiver_relation_pins"],
                    "direct_pin_classification_changes": cut[
                        "direct_pin_classification_changes"],
                    "whole_map_structural_cut": cut,
                    "unknown_donor_path_count": sum(
                        atom["unknown_donor_path_count"] for atom in atoms),
                    "predicted_relief_ns": None,
                    "ranking_proxy_is_not_timing_prediction": True,
                    "fresh_native_measurement_required": True,
                    "same_invocation_routed_feedback": False,
                    "ordinary_occupancy_rectangles_exact": True,
                    "per_tier_ordinary_area_exact": True,
                    "domain_diagnostics": domain["diagnostics"],
                    "helper_case": deepcopy(row),
                },
            }
            token = digest(value)
            descriptors.append({**value, "candidate_id": "c_" + token[:20],
                                "descriptor_digest": token})
            slot_index += 1
    if len(descriptors) != 8:
        raise ValueError("seat-cut policy did not bind exactly eight slots")
    diagnostics = {**domain["diagnostics"],
                   "helper_status": helper.get("status"),
                   "helper": {key: value for key, value in helper.items()
                              if key != "cases"},
                   "slots": [{"slot": d["seat_cut_evidence"]["slot"],
                              "candidate_id": d["candidate_id"],
                              "host_failure": bool(d.get("host_failure")),
                              "targets": len(d["targets"])} for d in descriptors]}
    return descriptors, diagnostics
