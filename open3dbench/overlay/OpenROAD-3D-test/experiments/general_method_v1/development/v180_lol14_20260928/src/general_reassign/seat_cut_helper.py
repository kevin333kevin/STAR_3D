"""Bounded sparse beam for reciprocal-seat endpoint coverage (subprocess)."""
import json
from functools import lru_cache
import heapq
import sys
import time


def _pin_id(pin):
    return ("I:" + pin["name"] + "/" + pin.get("pin", "")
            if pin["kind"] == "I" else "B:" + pin["name"])


def _partition_signature(group, after_tiers):
    drivers = [pin for pin in group["endpoints"]
               if ((pin["kind"] == "I" and pin.get("io") == "OUTPUT")
                   or (pin["kind"] == "B" and pin.get("io") == "INPUT"))]
    receivers = [pin for pin in group["endpoints"]
                 if ((pin["kind"] == "I" and pin.get("io") == "INPUT")
                     or (pin["kind"] == "B" and pin.get("io") == "OUTPUT"))]
    unsupported = [pin for pin in group["endpoints"]
                   if pin not in drivers and pin not in receivers]
    if len(drivers) != 1 or drivers[0]["kind"] != "I" or unsupported:
        return {
            "status": "unknown_driver_or_pin_direction",
            "driver_pins": [_pin_id(pin) for pin in drivers],
            "unsupported_pins": [_pin_id(pin) for pin in unsupported],
            "receiver_relations": {}, "driver_tier": None,
            "near_receiver_pins": [], "remote_receiver_pins": [],
            "unknown_receiver_pins": [], "direct_pin_receiver_pins": [],
            "hbt_direction": "unknown", "crossing": "unknown",
        }
    driver = drivers[0]
    driver_tier = after_tiers.get(driver["name"], driver.get("before_tier"))
    relations = {}
    for pin in receivers:
        receiver_tier = (after_tiers.get(pin["name"], pin.get("before_tier"))
                         if pin["kind"] == "I" else None)
        relation = ("unknown" if driver_tier is None or receiver_tier is None
                    else "near" if receiver_tier == driver_tier else "remote")
        relations[_pin_id(pin)] = relation
    near = sorted(name for name, relation in relations.items()
                  if relation == "near")
    remote = sorted(name for name, relation in relations.items()
                    if relation == "remote")
    unknown = sorted(name for name, relation in relations.items()
                     if relation == "unknown")
    if unknown or driver_tier not in {"bottom", "upper"}:
        direction = "unknown"
    elif remote:
        direction = driver_tier + "_to_" + (
            "upper" if driver_tier == "bottom" else "bottom")
    else:
        direction = "absent"
    direct = list(near)
    if remote:
        direct.append("HBT_INPUT:" + direction)
    return {
        "status": "known" if not unknown else "unknown_receiver_tier",
        "driver_pin": _pin_id(driver), "driver_tier": driver_tier,
        "receiver_relations": dict(sorted(relations.items())),
        "near_receiver_pins": near, "remote_receiver_pins": remote,
        "unknown_receiver_pins": unknown,
        "direct_pin_receiver_pins": sorted(direct),
        "hbt_direction": direction,
        "crossing": "unknown" if unknown else "retained" if remote else "absent",
    }


def whole_map_cut(atoms, groups, details=True):
    """Recompute every affected logical component for the complete atom map."""
    after_tiers = {}
    affected = set()
    for atom in atoms:
        for name, target_tier in atom.get("after_tiers", {}).items():
            prior = after_tiers.setdefault(name, target_tier)
            if prior != target_tier:
                raise ValueError("whole-map cut has conflicting member tiers")
        affected.update(atom.get("groups", ()))
    rows = []
    changed_components = changed_receiver_pins = 0
    direct_pin_changes = unknown_components = 0
    for key in sorted(affected):
        group = groups.get(key)
        if group is None:
            unknown_components += 1
            rows.append({"component": key, "status": "missing_complete_component"})
            continue
        before = _partition_signature(group, {})
        after = _partition_signature(group, after_tiers)
        receiver_names = set(before["receiver_relations"]) | set(after["receiver_relations"])
        changed = sorted(name for name in receiver_names
                         if before["receiver_relations"].get(name)
                         != after["receiver_relations"].get(name))
        direct_changed = (before["direct_pin_receiver_pins"]
                          != after["direct_pin_receiver_pins"])
        cut_changed = bool(changed or direct_changed
                           or before["driver_tier"] != after["driver_tier"]
                           or before["hbt_direction"] != after["hbt_direction"])
        changed_components += int(cut_changed)
        changed_receiver_pins += len(changed)
        direct_pin_changes += int(direct_changed)
        known = before["status"] == after["status"] == "known"
        unknown_components += int(not known)
        if details:
            rows.append({
                "component": key, "status": "known" if known else "unknown",
                "complete_terminal_count": len(group["endpoints"]),
                "before": before, "after": after,
                "changed_receiver_relation_pins": changed,
                "direct_pin_classification_changed": direct_changed,
                "cut_changed": cut_changed,
                "capacitance_model": "unavailable_structural_cut_only",
            })
    return {
        "schema": "general_reassign_whole_map_structural_cut_v1",
        "affected_complete_components": len(affected),
        "known_components": len(affected) - unknown_components,
        "unknown_components": unknown_components,
        "changed_cut_components": changed_components,
        "changed_receiver_relation_pins": changed_receiver_pins,
        "direct_pin_classification_changes": direct_pin_changes,
        "capacitance_prediction_available": False,
        "structural_cut_is_not_timing_prediction": True,
        "rows": rows if details else [],
    }


def _compile_groups(groups):
    compiled = {}
    for key, group in groups.items():
        drivers = [pin for pin in group["endpoints"]
                   if ((pin["kind"] == "I" and pin.get("io") == "OUTPUT")
                       or (pin["kind"] == "B" and pin.get("io") == "INPUT"))]
        unsupported = [pin for pin in group["endpoints"]
                       if not ((pin["kind"] == "I" and pin.get("io") in {"INPUT", "OUTPUT"})
                               or (pin["kind"] == "B" and pin.get("io") in {"INPUT", "OUTPUT"}))]
        receiver_instances = {}
        tier_counts = {"bottom": 0, "upper": 0, None: 0}
        for pin in group["endpoints"]:
            if not ((pin["kind"] == "I" and pin.get("io") == "INPUT")
                    or (pin["kind"] == "B" and pin.get("io") == "OUTPUT")):
                continue
            before_tier = pin.get("before_tier") if pin["kind"] == "I" else None
            tier_counts[before_tier] = tier_counts.get(before_tier, 0) + 1
            if pin["kind"] == "I":
                receiver_instances.setdefault(pin["name"], []).append(before_tier)
        driver = drivers[0] if len(drivers) == 1 and drivers[0]["kind"] == "I" else None
        compiled[key] = {
            "known_driver": driver is not None and not unsupported,
            "driver": driver["name"] if driver else None,
            "driver_tier": driver.get("before_tier") if driver else None,
            "receiver_instances": receiver_instances,
            "tier_counts": tier_counts,
            "unknown_receiver_pins": tier_counts.get(None, 0),
        }
    return compiled


def _quick_whole_map_cut(chosen, compiled_groups):
    after_tiers = {}
    affected = set()
    for atom in chosen:
        after_tiers.update(atom.get("after_tiers", {}))
        affected.update(atom.get("groups", ()))
    changed_components = changed_pins = direct_changes = unknown = 0
    for key in affected:
        group = compiled_groups.get(key)
        if group is None or not group["known_driver"]:
            unknown += 1
            continue
        before_driver = group["driver_tier"]
        after_driver = after_tiers.get(group["driver"], before_driver)
        if before_driver not in {"bottom", "upper"} or after_driver not in {"bottom", "upper"}:
            unknown += 1
            continue
        counts = dict(group["tier_counts"])
        moved_receiver_pins = 0
        for name, target_tier in after_tiers.items():
            for before_tier in group["receiver_instances"].get(name, ()):
                if before_tier in {"bottom", "upper"} and target_tier in {"bottom", "upper"}:
                    counts[before_tier] -= 1
                    counts[target_tier] = counts.get(target_tier, 0) + 1
                    moved_receiver_pins += 1
        known_receivers = (group["tier_counts"].get("bottom", 0)
                           + group["tier_counts"].get("upper", 0))
        driver_moved = after_driver != before_driver
        relation_changes = (known_receivers - moved_receiver_pins
                            if driver_moved else moved_receiver_pins)
        before_remote = group["tier_counts"].get(
            "upper" if before_driver == "bottom" else "bottom", 0)
        after_remote = counts.get(
            "upper" if after_driver == "bottom" else "bottom", 0)
        before_direction = (before_driver if before_remote else "absent")
        after_direction = (after_driver if after_remote else "absent")
        direct_changed = bool(relation_changes
                              or before_direction != after_direction)
        cut_changed = bool(driver_moved or direct_changed)
        changed_components += int(cut_changed)
        changed_pins += relation_changes
        direct_changes += int(direct_changed)
        unknown += int(group["unknown_receiver_pins"] > 0)
    return {
        "affected_complete_components": len(affected),
        "changed_cut_components": changed_components,
        "changed_receiver_relation_pins": changed_pins,
        "direct_pin_classification_changes": direct_changes,
        "unknown_components": unknown,
    }


def score(state, atoms, endpoints, compiled_groups, case):
    chosen = [atoms[index] for index in state]
    cut = _quick_whole_map_cut(chosen, compiled_groups)
    coverage = {}
    groups = set()
    distance = 0
    unknown = 0
    for atom in chosen:
        distance += int(atom["distance_dbu"])
        unknown += int(atom.get("unknown_donor_path_count", 0))
        groups.update(atom.get("groups", ()))
        for endpoint, debt in atom.get("supported_endpoints", {}).items():
            coverage[endpoint] = coverage.get(endpoint, 0) + 1
    debt = sum(float(endpoints[name]["debt_ns"]) for name in coverage)
    # Multiplicity is a topology/exposure ordering only.  Receiver-only cuts
    # on a shared component must remain distinguishable after endpoint-union
    # coverage saturates; it is never reported as recoverable ns.
    multi = sum(count * float(endpoints[name]["debt_ns"])
                for name, count in coverage.items())
    launch = len({endpoints[name].get("launch_group", "") for name in coverage})
    if case.startswith("wns"):
        worst = min((float(row["slack_ns"]) for row in endpoints.values()), default=0.0)
        demanded = {name for name, row in endpoints.items()
                    if float(row["slack_ns"]) < 0.8 * worst}
        covered_worst = len(demanded & set(coverage))
        primary = (covered_worst, cut["changed_cut_components"],
                   cut["changed_receiver_relation_pins"], multi, debt, launch)
    else:
        primary = (debt, cut["changed_cut_components"],
                   cut["changed_receiver_relation_pins"], multi,
                   len(coverage), launch)
    if case.endswith("geometry"):
        tie = (-max((int(atom["distance_dbu"]) for atom in chosen), default=0),
               -distance, len(groups), -unknown)
    else:
        tie = (len(groups), len(coverage), -unknown, -distance)
    return primary + tie + (len(state), tuple(-index for index in state))


def connected_control(state, atoms, endpoints, case, limit, seed_offset,
                      score_state, reserved_atom_ids):
    if not state:
        return []
    ranked = sorted((index for index in state
                     if atoms[index]["atom_id"] not in reserved_atom_ids),
                    key=lambda index: score_state((index,)), reverse=True)
    if not ranked:
        return []
    selected = [ranked.pop(min(seed_offset, len(ranked) - 1))]
    while ranked and len(selected) < limit:
        current_endpoints = {name for index in selected
                             for name in atoms[index].get("supported_endpoints", {})}
        current_groups = {name for index in selected for name in atoms[index].get("groups", ())}
        connected = [index for index in ranked
                     if atoms[index]["atom_id"] not in reserved_atom_ids
                     if current_endpoints & set(atoms[index].get("supported_endpoints", {}))
                     or current_groups & set(atoms[index].get("groups", ()))]
        if not connected:
            break
        best = max(connected, key=lambda index: score_state(
            tuple(sorted(selected + [index]))))
        selected.append(best)
        ranked.remove(best)
    return sorted(selected)


def solve_case(atoms, endpoints, groups, case, cap, limits, case_index,
               reserved_control_atom_ids, reserved_joint_atom_ids):
    beam_width = int(limits["beam_width"])
    children = int(limits["children_per_state"])
    state_cap = int(limits["states_per_case"])
    compiled_groups = _compile_groups(groups)

    @lru_cache(maxsize=None)
    def score_state(state):
        return score(state, atoms, endpoints, compiled_groups, case)

    ordered = sorted((index for index in range(len(atoms))
                      if atoms[index]["atom_id"] not in reserved_joint_atom_ids),
                     key=lambda index: score_state((index,)), reverse=True)
    order_rank = {index: rank for rank, index in enumerate(ordered)}
    atom_members = [set(atom["members"]) for atom in atoms]
    atom_endpoints = [set(atom.get("supported_endpoints", {})) for atom in atoms]
    endpoint_debt = {name: float(row["debt_ns"])
                     for name, row in endpoints.items()}
    beam = [tuple()]
    seen = {tuple()}
    charged = 0
    best = tuple()
    started = time.monotonic()
    for _depth in range(cap):
        expanded = []
        for state in beam:
            used = {member for index in state for member in atoms[index]["members"]}
            uncovered = set(endpoints) - {name for index in state
                                         for name in atoms[index].get("supported_endpoints", {})}
            # Select the best compatible top-k directly.  Sorting every atom
            # for every beam state was O(states * atoms log atoms) and could
            # lose the entire fixed schedule to RLIMIT_CPU on a large design.
            # Filtering conflicts before top-k also avoids the old starvation
            # failure where all initially ranked choices reused one seat.
            candidates = heapq.nsmallest(children, (
                index for index in ordered
                if index not in state and not used & atom_members[index]),
                key=lambda index: (
                    -sum(endpoint_debt[name]
                         for name in atom_endpoints[index] & uncovered),
                    order_rank[index]))
            for index in candidates:
                child = tuple(sorted(state + (index,)))
                if child in seen:
                    continue
                seen.add(child); expanded.append(child); charged += 1
                if charged >= state_cap:
                    break
            # Replacement transition: remove the weakest member, then the
            # same bounded candidate queue may add a different atom.
            if state and charged < state_cap:
                weakest = min(state, key=lambda index: score_state((index,)))
                reduced = tuple(index for index in state if index != weakest)
                reduced_used = {member for index in reduced for member in atoms[index]["members"]}
                for index in candidates[:max(1, children // 4)]:
                    child = tuple(sorted(reduced + (index,)))
                    if (index in reduced or reduced_used & atom_members[index]
                            or child in seen):
                        continue
                    seen.add(child); expanded.append(child); charged += 1
                    if charged >= state_cap:
                        break
            if charged >= state_cap:
                break
        if not expanded:
            break
        beam = sorted(expanded, key=score_state, reverse=True)[:beam_width]
        if score_state(beam[0]) > score_state(best):
            best = beam[0]
        if charged >= state_cap:
            break
    control = connected_control(best, atoms, endpoints, case,
                                int(limits["control_atoms"]), case_index,
                                score_state, reserved_control_atom_ids)
    control_cut = whole_map_cut([atoms[index] for index in control], groups)
    joint_cut = whole_map_cut([atoms[index] for index in best], groups)
    return {
        "name": case, "joint_atom_ids": [atoms[index]["atom_id"] for index in best],
        "control_atom_ids": [atoms[index]["atom_id"] for index in control],
        "states_charged": charged, "state_cap": state_cap,
        "state_cap_reached": charged >= state_cap,
        "elapsed_seconds": time.monotonic() - started,
        "predicted_relief_ns": None,
        "ranking_proxy_is_not_timing_prediction": True,
        "control_whole_map_cut": control_cut,
        "joint_whole_map_cut": joint_cut,
        "failure_reason": None if best else "unsupported_empty_case",
    }


def main():
    source, destination = map(__import__("pathlib").Path, sys.argv[1:3])
    problem = json.loads(source.read_text())
    if problem.get("schema") != "general_reassign_seat_cut_problem_v1":
        raise ValueError("seat-cut helper schema mismatch")
    atoms = problem["atoms"]
    endpoints = problem["endpoints"]
    groups = problem["groups"]
    cases = []
    reserved_control_atom_ids = set()
    reserved_joint_atom_ids = set()
    for index, row in enumerate(problem["cases"]):
        result = solve_case(atoms, endpoints, groups, row["name"],
                            int(row["max_atoms"]), problem["limits"], index,
                            reserved_control_atom_ids, reserved_joint_atom_ids)
        cases.append(result)
        reserved_control_atom_ids.update(result["control_atom_ids"])
        reserved_joint_atom_ids.update(result["joint_atom_ids"])
    destination.write_text(json.dumps({"status": "complete", "cases": cases},
                                      sort_keys=True))


if __name__ == "__main__":
    main()
