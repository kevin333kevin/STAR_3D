"""Bounded A/B/A+B experiments over fresh-B timing-path blocks."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import math
import time

from .common import digest
from .inventory import component_groups
from .joint_row_assignment import plan_identity, plan_joint_rows
from .spatial_exchange import _capacity_ok
from .topology import paired_master


MEMBERS = ("A", "B", "AB")


def _bounded(options, key, default, ceiling):
    value = int(options.get(key, default))
    if value < 1 or value > ceiling:
        raise ValueError(f"{key} must be in [1,{ceiling}]")
    return value


def _target_map(data, cells, suffixes):
    targets = {}
    for name in cells:
        instance = data["instances"].get(name)
        if not instance:
            return {}
        target = paired_master(instance["master"], suffixes)
        if not target or target not in data["masters"] or target == instance["master"]:
            return {}
        targets[name] = target
    return targets


def _component_index(data):
    result = defaultdict(set)
    for group in component_groups(data):
        for endpoint in group["endpoints"]:
            if endpoint["kind"] == "I":
                result[endpoint["name"]].add(group["key"])
    return result


def _path_runs(path, movable):
    runs, current = [], []
    for name in path.get("cells", ()):
        if name in movable:
            if not current or current[-1] != name:
                current.append(name)
        else:
            if len(current) >= 2:
                runs.append(current)
            current = []
    if len(current) >= 2:
        runs.append(current)
    return runs


def _arc_delays(path):
    result = defaultdict(float)
    for arc in path.get("arcs", ()):
        name = arc.get("instance")
        if name:
            result[name] = max(result[name], float(arc.get("delay_ns", 0)))
    return result


def _covered_endpoints(paths, cells, endpoint_slacks):
    names = set(cells)
    covered = {}
    for path in paths:
        endpoint = path.get("endpoint")
        if endpoint in endpoint_slacks and names.intersection(path.get("cells", ())):
            value = float(endpoint_slacks[endpoint])
            if math.isfinite(value):
                covered[endpoint] = min(value, covered.get(endpoint, float("inf")))
    return dict(sorted(covered.items(), key=lambda item: (item[1], item[0])))


def make_interaction_pairs(data, paths, endpoint_slacks, *, eligible, protected,
                           suffixes, options):
    """Create finite adjacent-stage block pairs using only fresh-B evidence."""
    max_blocks = _bounded(options, "max_blocks", 16, 32)
    max_pairs = _bounded(options, "max_pairs", 8, 32)
    max_block_cells = _bounded(options, "max_block_cells", 3, 3)
    neighborhood_cap = _bounded(options, "max_endpoint_neighborhoods", 8, 32)
    state_cap = _bounded(options, "pair_build_state_cap", 4096, 4096)
    wall_seconds = float(options.get("pair_build_wall_seconds", 15))
    if wall_seconds <= 0 or wall_seconds > 15:
        raise ValueError("pair_build_wall_seconds must be in (0,15]")
    movable = set(eligible) - set(protected)
    index = _component_index(data)
    rows = []
    considered, seen_endpoints = [], set()
    for path in paths:
        endpoint = path.get("endpoint")
        if (path.get("mode") != "max" or endpoint not in endpoint_slacks
                or float(endpoint_slacks[endpoint]) >= 0
                or endpoint in seen_endpoints):
            continue
        considered.append(path)
        seen_endpoints.add(endpoint)
        if len(considered) >= neighborhood_cap:
            break
    endpoint_by_cell = defaultdict(dict)
    for path in considered:
        endpoint = path["endpoint"]
        slack = float(endpoint_slacks[endpoint])
        for name in set(path.get("cells", ())):
            endpoint_by_cell[name][endpoint] = slack
    started, states, bounded = time.monotonic(), 0, False
    for path in considered:
        delays = _arc_delays(path)
        for run in _path_runs(path, movable):
            for split in range(len(run) - 1):
                if states >= state_cap or time.monotonic() - started >= wall_seconds:
                    bounded = True
                    break
                states += 1
                left = run[max(0, split - max_block_cells + 2):split + 1]
                right = run[split + 1:min(len(run), split + 1 + max_block_cells)]
                if not left or not right:
                    continue
                left, right = tuple(left[-max_block_cells:]), tuple(right[:max_block_cells])
                ta, tb = _target_map(data, left, suffixes), _target_map(data, right, suffixes)
                if not ta or not tb or set(ta) & set(tb):
                    continue
                covered = {}
                for name in set(ta) | set(tb):
                    for endpoint, slack in endpoint_by_cell.get(name, {}).items():
                        covered[endpoint] = min(slack, covered.get(endpoint, float("inf")))
                covered = dict(sorted(covered.items(), key=lambda item: (item[1], item[0])))
                debt = sum(max(0.0, -value) for value in covered.values())
                common = set.intersection(*(index.get(name, set()) for name in set(ta) | set(tb))) \
                    if ta and tb else set()
                component = sorted(common)[0] if common else "path:" + digest({
                    "endpoint": path["endpoint"], "a": sorted(ta), "b": sorted(tb)})[:16]
                position = [i for i, name in enumerate(path.get("cells", ()))
                            if name in set(ta) | set(tb)]
                lo, hi = min(position), max(position)
                context = [name for name in path.get("cells", ())[max(0, lo - 1):hi + 2]
                           if name in movable and name not in ta and name not in tb]
                value = {
                    "block_a": {"cells": list(ta), "targets": ta},
                    "block_b": {"cells": list(tb), "targets": tb},
                    "representative_endpoint": path["endpoint"],
                    "representative_path_rank": path.get("path_rank"),
                    "logical_component": component,
                    "covered_endpoints": covered,
                    "retained_context_cells": sorted(set(context)),
                    "stage_delay_ns": sum(delays.get(name, 0) for name in set(ta) | set(tb)),
                    "debt_ns": debt,
                }
                value["pair_id"] = "pair_" + digest(value)[:20]
                rows.append(value)
            if bounded:
                break
        if bounded:
            break
    unique = {}
    for row in rows:
        key = (tuple(sorted(row["block_a"]["targets"].items())),
               tuple(sorted(row["block_b"]["targets"].items())))
        rank = (float(endpoint_slacks[row["representative_endpoint"]]),
                -row["debt_ns"], -row["stage_delay_ns"], row["pair_id"])
        if key not in unique or rank < unique[key][0]:
            unique[key] = (rank, row)
    ordered = [row for _, row in sorted(unique.values(), key=lambda item: item[0])]
    fractions = options.get("tier_capacity")
    if fractions:
        probe_cap = _bounded(options, "capacity_probe_cap", 32, 64)
        per_endpoint_cap = _bounded(options, "capacity_probes_per_endpoint", 4, 8)
        endpoint_probes = defaultdict(int)
        probes = 0
        for row in ordered:
            endpoint = row["representative_endpoint"]
            if probes >= probe_cap:
                break
            if endpoint_probes[endpoint] >= per_endpoint_cap:
                continue
            ta, tb = row["block_a"]["targets"], row["block_b"]["targets"]
            member_maps = (ta, tb, {**ta, **tb})
            legal = [_capacity_ok(data, target_map, suffixes, fractions)
                     for target_map in member_maps]
            row["raw_capacity_legal_members"] = dict(zip(MEMBERS, legal))
            row["raw_capacity_failure_count"] = sum(not flag for flag in legal)
            endpoint_probes[endpoint] += 1
            probes += 1
    selected, endpoints, components, blocks = [], set(), set(), set()

    def admit(row, lane):
        block_keys = {tuple(sorted(row[name]["targets"].items()))
                      for name in ("block_a", "block_b")}
        if len(blocks | block_keys) > max_blocks:
            return False
        selected.append(row)
        row["selection_lane"] = lane
        endpoints.add(row["representative_endpoint"])
        components.add(row["logical_component"])
        blocks.update(block_keys)
        return True

    wns_order = sorted(ordered, key=lambda row: (
        row.get("raw_capacity_failure_count", len(MEMBERS) + 1),
        float(endpoint_slacks[row["representative_endpoint"]]),
        -row["debt_ns"], row["pair_id"]))
    if wns_order:
        admit(wns_order[0], "wns")
    coverage_order = sorted(ordered, key=lambda row: (
        row.get("raw_capacity_failure_count", len(MEMBERS) + 1), -row["debt_ns"],
        -len(row["covered_endpoints"]),
        float(endpoint_slacks[row["representative_endpoint"]]), row["pair_id"]))
    for row in coverage_order:
        if len(selected) >= max_pairs:
            break
        if row in selected or row["representative_endpoint"] in endpoints:
            continue
        if admit(row, "coverage"):
            break
    for novelty in ("endpoint", "component", "fill"):
        for row in ordered:
            if row in selected:
                continue
            if novelty == "endpoint" and row["representative_endpoint"] in endpoints:
                continue
            if novelty == "component" and row["logical_component"] in components:
                continue
            lane = "wns" if len(selected) % 2 == 0 else "coverage"
            if not admit(row, lane):
                continue
            if len(selected) >= max_pairs:
                break
        if len(selected) >= max_pairs:
            break
    for rank, row in enumerate(selected):
        row["pair_rank"] = rank
    return selected


def _descriptor(pair, member, *, phase="triplet", continuation=None):
    active = ("block_a",) if member == "A" else (("block_b",) if member == "B"
             else ("block_a", "block_b"))
    targets = {}
    for key in active:
        targets.update(pair[key]["targets"])
    inactive = set(pair["block_a"]["cells"] + pair["block_b"]["cells"]) - set(targets)
    evidence = {
        "schema": "general_reassign_paired_interaction_v1",
        "phase": phase, "pair_id": pair["pair_id"], "pair_rank": pair["pair_rank"],
        "member": member, "active_blocks": [key[-1].upper() for key in active],
        "block_a": deepcopy(pair["block_a"]), "block_b": deepcopy(pair["block_b"]),
        "disabled_block_cells": sorted(inactive),
        "retained_context_cells": pair["retained_context_cells"],
        "representative_endpoint": pair["representative_endpoint"],
        "covered_endpoints": pair["covered_endpoints"],
        "logical_component": pair["logical_component"],
        "selection_lane": pair["selection_lane"],
        "complete_same_stage_measurement_required": True,
        "negative_singleton_does_not_suppress_union": True,
        "fixed_B_reconstruction": True,
        "continuation": continuation,
    }
    value = {
        "family": "paired_interaction_search", "targets": dict(sorted(targets.items())),
        "lane": "wns" if pair["selection_lane"] == "wns" else "tns",
        "lane_score": pair["debt_ns"],
        "source": "current_invocation_fresh_B_paths_and_complete_endpoints",
        "rationale": "bounded matched A/B/A+B timing interaction experiment",
        "paired_interaction_evidence": evidence,
    }
    token = digest(value)
    return {**value, "candidate_id": "c_" + token[:20], "descriptor_digest": token}


def _member_targets(pair, member):
    if member == "A":
        return dict(pair["block_a"]["targets"])
    if member == "B":
        return dict(pair["block_b"]["targets"])
    if member == "AB":
        return {**pair["block_a"]["targets"], **pair["block_b"]["targets"]}
    raise ValueError(f"unknown interaction member: {member}")


def generate_interaction_descriptors(data, paths, endpoint_slacks, *, eligible,
                                     protected, suffixes, options):
    pairs = make_interaction_pairs(data, paths, endpoint_slacks, eligible=eligible,
                                   protected=protected, suffixes=suffixes, options=options)
    descriptors = [_descriptor(pair, member) for pair in pairs for member in MEMBERS]
    continuation_cap = _bounded(options, "continuation_pool_cap", 16, 32)
    continuations = []
    # A continuation is a composition of two already scheduled experimental
    # members.  Generate a finite pool before native timing; complete measured
    # endpoint responses later choose at most two members of this pool.  The
    # first nine maps cover every cross-member composition of the two scheduled
    # triplets.  Remaining maps alternate scheduled bases against backup pairs,
    # so one geometry-failed primary pair cannot remove all continuations.
    specs = []
    if len(pairs) >= 2:
        for base_member in ("AB", "A", "B"):
            for added_member in ("AB", "A", "B"):
                specs.append((pairs[0], base_member, pairs[1], added_member))
    primary = list(reversed(pairs[:2]))
    for added in pairs[2:]:
        for base in primary:
            for base_member, added_member in (("AB", "A"), ("A", "A"), ("B", "A")):
                specs.append((base, base_member, added, added_member))

    seen_maps = set()
    for base, base_member, added, added_member in specs:
        targets = _member_targets(base, base_member)
        added_targets = _member_targets(added, added_member)
        if set(targets) & set(added_targets):
            continue
        targets.update(added_targets)
        target_key = tuple(sorted(targets.items()))
        experiment_key = (base["pair_id"], base_member,
                          added["pair_id"], added_member, target_key)
        if experiment_key in seen_maps or len(targets) > int(options.get("max_targets", 12)):
            continue
        seen_maps.add(experiment_key)
        combined = deepcopy(base)
        combined["pair_id"] = "continuation_" + digest({
            "base": base["pair_id"], "base_member": base_member,
            "added": added["pair_id"], "added_member": added_member,
            "targets": targets})[:20]
        experiment_cells = set(base["block_a"]["cells"] + base["block_b"]["cells"]
                               + added["block_a"]["cells"]
                               + added["block_b"]["cells"])
        # Keep every unselected cell from both parent experiments disabled.
        # Otherwise capacity compensation could silently turn an A+A response
        # projection into AB+AB by recruiting the two inactive B blocks.
        combined["block_a"] = {"cells": sorted(experiment_cells),
                               "targets": targets}
        combined["block_b"] = {"cells": [], "targets": {}}
        combined["covered_endpoints"] = dict(sorted({
            **base["covered_endpoints"], **added["covered_endpoints"]}.items()))
        combined["retained_context_cells"] = sorted(set(
            base["retained_context_cells"] + added["retained_context_cells"])
            - set(targets))
        continuation = {
            "operation": "compose_measured_members",
            "base_pair_id": base["pair_id"],
            "base_member": base_member,
            "added_pair_id": added["pair_id"],
            "added_member": added_member,
            "response_endpoints": sorted(combined["covered_endpoints"]),
        }
        desc = _descriptor(combined, "A", phase="continuation",
                           continuation=continuation)
        desc["paired_interaction_evidence"].update({
            "base_pair_id": base["pair_id"],
            "base_member": base_member,
            "added_pair_id": added["pair_id"],
            "added_member": added_member,
            "response_endpoints": sorted(combined["covered_endpoints"]),
        })
        token = digest({k: v for k, v in desc.items()
                        if k not in {"candidate_id", "descriptor_digest"}})
        continuations.append({**desc, "candidate_id": "c_" + token[:20],
                              "descriptor_digest": token})
        if len(continuations) >= continuation_cap:
            break
    return {"schema": "general_reassign_paired_interaction_generation_v1",
            "pairs": pairs, "descriptors": descriptors + continuations,
            "triplet_descriptors": len(descriptors),
            "continuation_descriptors": len(continuations),
            "construction_bounds": {
                "max_endpoint_neighborhoods": int(options.get(
                    "max_endpoint_neighborhoods", 8)),
                "pair_build_state_cap": int(options.get(
                    "pair_build_state_cap", 4096)),
                "pair_build_wall_seconds": float(options.get(
                    "pair_build_wall_seconds", 15)),
                "capacity_probe_cap": int(options.get("capacity_probe_cap", 32)),
                "capacity_probes_per_endpoint": int(options.get(
                    "capacity_probes_per_endpoint", 4))},
            "uses_design_name": False, "uses_routed_metrics": False}


def certify_interaction_descriptors(data, capacity_descriptors, *, eligible,
        protected, suffixes, capacity_fraction, displacement_cap_um, options):
    """Bind each electrical map to at most one explicit bounded row plan."""
    max_targets = _bounded(options, "max_targets", 12, 12)
    max_cells = _bounded(options, "max_cells", 16, 16)
    state_cap = _bounded(options, "state_cap", 32768, 131072)
    plan_cap = _bounded(options, "descriptor_cap", 32, 64)
    wall_cap = float(options.get("design_wall_seconds", 60))
    member_wall_cap = float(options.get("member_wall_seconds", 8))
    if member_wall_cap <= 0 or member_wall_cap > 15:
        raise ValueError("member_wall_seconds must be in (0,15]")
    variant_cap = _bounded(options, "capacity_variants_per_member", 2, 4)
    limits = {
        "max_targets": max_targets,
        "max_collateral": _bounded(options, "max_collateral", 4, 4),
        "max_rows": _bounded(options, "max_rows", 12, 32),
        "max_slots": _bounded(options, "max_slots", 8, 32),
        "row_scan_cap": _bounded(options, "row_scan_cap", 128, 512),
        "state_cap_per_seed": _bounded(options, "state_cap_per_seed", 4096, 32768),
        "solutions_per_seed": 1,
        "helper_wall_seconds": float(options.get("helper_wall_seconds", 5)),
        "helper_cpu_seconds": int(options.get("helper_cpu_seconds", 4)),
        "helper_memory_mib": int(options.get("helper_memory_mib", 256)),
        "search_radius_um": float(options.get("search_radius_um", 50)),
    }
    started = time.monotonic()
    output, attempted, failures = [], set(), defaultdict(int)
    failure_by_key = {}
    member_started, member_variants = {}, defaultdict(int)
    charged = measured = 0
    member_rank = {member: rank for rank, member in enumerate(MEMBERS)}
    primary_pair_count = _bounded(options, "scheduled_pair_count", 2, 8)

    def planning_priority(seed):
        evidence = seed.get("paired_interaction_evidence", {})
        phase = evidence.get("phase")
        primary = int(evidence.get("pair_rank", 10**9)) < primary_pair_count
        # The native protocol consumes the first two complete triplets, then
        # at most two continuations.  Certify those maps before spending the
        # cooperative planning allowance on unused backup pairs.
        group = (0 if phase == "triplet" and primary else
                 1 if phase == "continuation" and primary else
                 2 if phase == "triplet" else 3)
        pair_rank = evidence.get("pair_rank", 10**9)
        # The coverage pair is the capacity-safer member of the primary
        # rotation.  Plan its pre-generated continuations first so a difficult
        # WNS triplet cannot starve all response-selected work.
        within_group_rank = -pair_rank if group == 1 else pair_rank
        return (group, within_group_rank,
                member_rank.get(evidence.get("member"), 10**9),
                seed.get("capacity_variant", 0), seed.get("candidate_id", ""))

    ordered_seeds = sorted(capacity_descriptors, key=planning_priority)
    representatives = {}
    for seed in ordered_seeds:
        evidence = seed.get("paired_interaction_evidence")
        if evidence:
            key = (evidence["pair_id"], evidence["phase"], evidence["member"],
                   (evidence.get("base_pair_id") or ""))
            representatives.setdefault(key, seed)
    selected_keys = list(representatives)[:plan_cap]
    selected_key_set = set(selected_keys)
    for seed in ordered_seeds:
        evidence = seed.get("paired_interaction_evidence")
        if not evidence:
            continue
        seed_key = (evidence["pair_id"], evidence["phase"], evidence["member"],
                    (evidence.get("base_pair_id") or ""))
        if seed_key not in selected_key_set or seed_key in attempted:
            continue
        member_started.setdefault(seed_key, time.monotonic())
        member_elapsed = time.monotonic() - member_started[seed_key]
        if (member_variants[seed_key] >= variant_cap
                or member_elapsed >= member_wall_cap):
            failure_by_key.setdefault(seed_key, "member_variant_or_wall_cap")
            continue
        if time.monotonic() - started >= wall_cap or charged >= state_cap:
            failures["bounds"] += 1
            failure_by_key.setdefault(seed_key, "planning_bounds_exhausted")
            break
        targets = dict(seed["targets"])
        if (not targets or len(targets) > max_targets
                or set(targets) & set(evidence.get("disabled_block_cells", ()))
                or set(targets) & set(evidence.get("retained_context_cells", ()))):
            failures["mask"] += 1
            failure_by_key[seed_key] = "interaction_mask_invalid"
            continue
        if not _capacity_ok(data, targets, suffixes, capacity_fraction):
            failures["capacity"] += 1
            failure_by_key[seed_key] = "capacity_unavailable"
            continue
        call_limits = {**limits, "state_cap_per_seed": min(
            limits["state_cap_per_seed"], state_cap - charged),
            "helper_wall_seconds": min(limits["helper_wall_seconds"],
                                       max(0.2, member_wall_cap - member_elapsed),
                                       max(0.2, wall_cap - (time.monotonic() - started)))}
        member_variants[seed_key] += 1
        result = plan_joint_rows(
            data, targets, eligible=eligible, protected=protected, suffixes=suffixes,
            displacement_cap_um=displacement_cap_um, limits=call_limits)
        charged += int(result.get("states_charged", result.get("states", 0)))
        measured += int(result.get("states_measured", result.get("states", 0)))
        if not result.get("plans"):
            failures[result.get("status", "placement")] += 1
            failure_by_key[seed_key] = result.get("status", "placement_unavailable")
            continue
        placement = result["plans"][0]
        if len(placement["placements"]) > max_cells:
            failures["bounds"] += 1
            failure_by_key[seed_key] = "placement_cell_cap_exceeded"
            continue
        identity = plan_identity(targets, placement["placements"])
        interaction = deepcopy(evidence)
        interaction.update({
            "capacity_compensation_pending": False,
            "capacity_donors": sorted(set(targets) - set(
                interaction["block_a"]["targets"]) - set(interaction["block_b"]["targets"])),
            "explicit_plan_consumption_required": True,
            "ordinary_plan_identity": identity,
            "planned_ordinary_cells": len(placement["placements"]),
            "planned_collateral_cells": len(placement["ordinary_repair"]),
            "geometry_policy": result.get("mode"),
        })
        certificate = {
            "schema": "general_reassign_explicit_ordinary_plan_v1",
            "reference": "fixed_B", "identity": identity,
            "placements": deepcopy(placement["placements"]),
            "repair_steps": deepcopy(placement["repair_steps"]),
            "solver": {"family": "bounded_joint_row_assignment",
                       "mode": result.get("mode"), "states": result.get("states", 0),
                       "states_charged": result.get("states_charged", result.get("states", 0)),
                       "backtracks": result.get("backtracks", 0),
                       "max_states": call_limits["state_cap_per_seed"],
                       "max_cells": max_cells, "helper_hard_limits": True,
                       "same_tier_collateral_only": True,
                       "same_map_different_pose_preserved": True},
        }
        value = {
            "family": "paired_interaction_search", "targets": dict(sorted(targets.items())),
            "lane": seed.get("lane", "wns"), "lane_score": seed.get("lane_score", 0),
            "source": "current_invocation_fresh_B_interaction_and_fixed_B_geometry",
            "rationale": "capacity-complete matched interaction member with certified joint rows",
            "paired_interaction_evidence": interaction,
            "explicit_ordinary_plan": certificate,
        }
        token = digest(value)
        output.append({**value, "candidate_id": "c_" + token[:20],
                       "descriptor_digest": token})
        attempted.add(seed_key)
    for seed_key in selected_keys:
        seed = representatives[seed_key]
        if seed_key in attempted:
            continue
        evidence = deepcopy(seed["paired_interaction_evidence"])
        reason = failure_by_key.get(seed_key, "planning_bounds_exhausted")
        evidence.update({
            "capacity_compensation_pending": False,
            "explicit_plan_consumption_required": False,
            "host_failure_consumes_arm_attempt": True,
            "host_failure_reason": reason,
        })
        value = {
            "family": "paired_interaction_search",
            "targets": dict(sorted(seed.get("targets", {}).items())),
            "lane": seed.get("lane", "wns"),
            "lane_score": seed.get("lane_score", 0),
            "source": "current_invocation_fresh_B_interaction_host_failure",
            "rationale": "bounded interaction member unavailable before native timing",
            "paired_interaction_evidence": evidence,
            "host_failure": {"stage": "capacity_or_joint_geometry",
                             "reason": reason, "consumes_attempt": True},
        }
        token = digest(value)
        output.append({**value, "candidate_id": "c_" + token[:20],
                       "descriptor_digest": token})
    return {"schema": "general_reassign_paired_interaction_certification_v1",
            "descriptors": output, "states_expanded": charged,
            "states_measured": measured, "state_cap": state_cap,
            "capacity_variants_per_member": variant_cap,
            "member_wall_seconds": member_wall_cap,
            "elapsed_seconds": time.monotonic() - started,
            "failures": dict(failures), "uses_native": False,
            "uses_routed_metrics": False}


def complete_triplet_schedule(descriptors, pair_count=2):
    groups = defaultdict(dict)
    ranks = {}
    for descriptor in descriptors:
        evidence = descriptor.get("paired_interaction_evidence", {})
        if evidence.get("phase") != "triplet":
            continue
        groups[evidence.get("pair_id")][evidence.get("member")] = descriptor
        ranks[evidence.get("pair_id")] = evidence.get("pair_rank", 10**9)
    complete = sorted((pair for pair, members in groups.items()
                       if all(member in members for member in MEMBERS)),
                      key=lambda pair: (ranks[pair], pair))[:pair_count]
    return [groups[pair][member] for pair in complete for member in MEMBERS]


def endpoint_contrasts(records, endpoint_tables, baseline):
    groups = defaultdict(dict)
    for record in records:
        evidence = record.get("descriptor", {}).get("paired_interaction_evidence", {})
        if evidence.get("phase") == "triplet":
            groups[evidence.get("pair_id")][evidence.get("member")] = record
    rows = []
    for pair_id, members in sorted(groups.items()):
        complete = all(
            member in members and members[member].get("status") == "complete"
            and members[member].get("candidate_id") in endpoint_tables
            and set(endpoint_tables[members[member]["candidate_id"]]) == set(baseline)
            for member in MEMBERS)
        row = {"pair_id": pair_id, "complete": complete,
               "members": {member: members.get(member, {}).get("candidate_id")
                           for member in MEMBERS}}
        if complete:
            tables = {member: endpoint_tables[members[member]["candidate_id"]]
                      for member in MEMBERS}
            endpoints = sorted(baseline)
            interaction = {endpoint: tables["AB"][endpoint] - tables["A"][endpoint]
                           - tables["B"][endpoint] + baseline[endpoint]
                           for endpoint in endpoints}
            row.update({"endpoint_count": len(endpoints),
                        "positive_interaction_endpoints": sum(value > 1e-12 for value in interaction.values()),
                        "negative_interaction_endpoints": sum(value < -1e-12 for value in interaction.values()),
                        "interaction_min_ns": min(interaction.values(), default=None),
                        "interaction_max_ns": max(interaction.values(), default=None)})
        rows.append(row)
    return rows


def choose_continuation(pending, records, endpoint_tables, baseline,
                        already_selected=()):
    """Choose a composition from complete measured triplet-member responses."""
    excluded = set(already_selected)
    candidates = [descriptor for descriptor in pending
                  if descriptor.get("paired_interaction_evidence", {}).get("phase") == "continuation"
                  and descriptor.get("candidate_id") not in excluded
                  and not descriptor.get("host_failure")]
    measured = [record for record in records if record.get("status") == "complete"
                and record.get("candidate_id") in endpoint_tables
                and set(endpoint_tables[record["candidate_id"]]) == set(baseline)]
    if not candidates or not measured:
        return None, {"selected": False, "reason": "no_complete_response_or_continuation"}

    measured_by_pair_member = {}
    scheduled_groups = defaultdict(dict)
    scheduled_ranks = {}
    for record in measured:
        evidence = record.get("descriptor", {}).get("paired_interaction_evidence", {})
        if evidence.get("phase") == "triplet" and evidence.get("member") in MEMBERS:
            measured_by_pair_member[(evidence.get("pair_id"), evidence.get("member"))] = record
    for record in records:
        evidence = record.get("descriptor", {}).get("paired_interaction_evidence", {})
        if evidence.get("phase") != "triplet" or evidence.get("member") not in MEMBERS:
            continue
        pair_id = evidence.get("pair_id")
        scheduled_groups[pair_id][evidence.get("member")] = record
        scheduled_ranks[pair_id] = evidence.get("pair_rank", 10**9)
    scheduled_pairs = sorted(scheduled_groups,
        key=lambda pair_id: (scheduled_ranks[pair_id], pair_id))[:2]
    primary_complete = len(scheduled_pairs) == 2 and all(
        member in scheduled_groups[pair_id]
        and scheduled_groups[pair_id][member].get("status") == "complete"
        and scheduled_groups[pair_id][member].get("candidate_id") in endpoint_tables
        and set(endpoint_tables[scheduled_groups[pair_id][member]["candidate_id"]])
            == set(baseline)
        for pair_id in scheduled_pairs for member in MEMBERS)

    baseline_tns = sum(min(0.0, float(value)) for value in baseline.values())
    baseline_wns = min((float(value) for value in baseline.values()), default=0.0)

    def fraction(delta, reference):
        return delta / abs(reference) if reference < 0 else delta

    def score(descriptor):
        evidence = descriptor["paired_interaction_evidence"]
        base_key = (evidence.get("base_pair_id"), evidence.get("base_member", "AB"))
        added_pair = evidence.get("added_pair_id")
        added_member = evidence.get("added_member", "A")
        base_parent = measured_by_pair_member.get(base_key)
        added_parent = measured_by_pair_member.get((added_pair, added_member))

        def one_sided(parent):
            observed = endpoint_tables[parent["candidate_id"]]
            endpoints = evidence.get("response_endpoints", ())
            unresolved = [endpoint for endpoint in endpoints
                          if endpoint in baseline and endpoint in observed
                          and baseline[endpoint] < 0
                          and observed[endpoint] <= baseline[endpoint] + 1e-12]
            regressed = [endpoint for endpoint in endpoints
                         if endpoint in baseline and endpoint in observed
                         and observed[endpoint] < baseline[endpoint] - 1e-12]
            debt = sum(-baseline[endpoint] for endpoint in unresolved)
            regression = sum(baseline[endpoint] - observed[endpoint]
                             for endpoint in regressed)
            # Complete two-parent projections always rank ahead of this
            # resilience path.  It retains v1.5.8 behavior when geometry made
            # only one scheduled triplet measurable.
            return (2, -debt, -len(unresolved), -regression, 0, 0,
                    descriptor["candidate_id"], parent, None, None)

        if added_pair is None:
            return None
        if base_parent is None and added_parent is None:
            return None
        if base_parent is None or added_parent is None:
            if primary_complete:
                return None
            return one_sided(base_parent or added_parent)
        left = endpoint_tables[base_parent["candidate_id"]]
        right = endpoint_tables[added_parent["candidate_id"]]
        if set(left) != set(baseline) or set(right) != set(baseline):
            return None
        projected = {endpoint: float(left[endpoint]) + float(right[endpoint])
                     - float(baseline[endpoint]) for endpoint in baseline}
        projected_tns = sum(min(0.0, value) for value in projected.values())
        projected_wns = min(projected.values(), default=0.0)
        tns_gain = fraction(projected_tns - baseline_tns, baseline_tns)
        wns_gain = fraction(projected_wns - baseline_wns, baseline_wns)
        other_gain, primary_gain = min(tns_gain, wns_gain), max(tns_gain, wns_gain)
        nonregressing = other_gain >= -1e-12
        response_distance = sum(abs((left[endpoint] - baseline[endpoint])
                                    - (right[endpoint] - baseline[endpoint]))
                                for endpoint in baseline)
        projected_metrics = {
            "setup_tns": projected_tns, "setup_wns": projected_wns,
            "setup_tns_gain_fraction": tns_gain,
            "setup_wns_gain_fraction": wns_gain,
            "response_distance_l1_ns": response_distance,
        }
        return (0 if nonregressing else 1, -primary_gain, -other_gain,
                -response_distance, 0, 0, descriptor["candidate_id"],
                base_parent, added_parent, projected_metrics)

    supported = [(descriptor, score(descriptor)) for descriptor in candidates]
    supported = [(descriptor, value) for descriptor, value in supported if value is not None]
    if not supported:
        return None, {"selected": False,
                      "reason": "no_supported_complete_response_composition"}
    chosen, chosen_score = min(supported, key=lambda item: item[1][:7])
    base_parent, added_parent, projected_metrics = chosen_score[-3:]
    return chosen, {"selected": True,
                    "reason": ("measured_composed_endpoint_response" if added_parent
                               else "measured_unhelped_endpoint_debt"),
                    "parent_candidate_id": base_parent["candidate_id"],
                    "base_parent_candidate_id": base_parent["candidate_id"],
                    "added_parent_candidate_id": (added_parent or {}).get("candidate_id"),
                    "selected_candidate_id": chosen["candidate_id"],
                    "score": list(chosen_score[:7]),
                    "projected_metrics": projected_metrics}


def next_interaction_descriptor(pending, records, state, *, endpoint_tables=None,
                                baseline=None, pair_count=2,
                                continuation_cap=2):
    """Pop the next paired evaluation and update restartable state.

    The initial schedule is fixed before observing results, so failed or
    regressing singletons cannot suppress their matching AB experiment.
    """
    if "triplet_schedule" not in state:
        state.update({
            "schema": "general_reassign_paired_interaction_dispatch_v1",
            "triplet_schedule": [descriptor["candidate_id"] for descriptor in
                                 complete_triplet_schedule(pending, pair_count)],
            "triplet_cursor": 0,
            "continuation_selected": [],
            "dispatched_ids": [],
            "dispatch_count": 0,
        })
    attempted = {record.get("candidate_id") for record in records}
    by_id = {descriptor.get("candidate_id"): descriptor for descriptor in pending}
    schedule = state["triplet_schedule"]
    cursor = int(state.get("triplet_cursor", 0))
    while cursor < len(schedule) and schedule[cursor] in attempted:
        cursor += 1
    state["triplet_cursor"] = cursor
    if cursor < len(schedule):
        candidate_id = schedule[cursor]
        descriptor = by_id.get(candidate_id)
        if descriptor is None:
            raise ValueError("scheduled paired-interaction descriptor is missing")
        pending.remove(descriptor)
        state["triplet_cursor"] = cursor + 1
        state["dispatch_count"] = int(state.get("dispatch_count", 0)) + 1
        state.setdefault("dispatched_ids", []).append(candidate_id)
        return descriptor, {"selected": True, "phase": "triplet",
                            "candidate_id": candidate_id,
                            "schedule_index": cursor}
    selected = list(state.get("continuation_selected", ()))
    if len(selected) >= continuation_cap:
        return None, {"selected": False, "reason": "continuation_cap_reached"}
    if endpoint_tables is None or baseline is None:
        return None, {"selected": False, "reason": "response_tables_pending"}
    descriptor, event = choose_continuation(
        pending, records, endpoint_tables, baseline, already_selected=selected)
    if descriptor is None:
        return None, event
    pending.remove(descriptor)
    selected.append(descriptor["candidate_id"])
    state["continuation_selected"] = selected
    state["dispatch_count"] = int(state.get("dispatch_count", 0)) + 1
    state.setdefault("dispatched_ids", []).append(descriptor["candidate_id"])
    return descriptor, {**event, "phase": "continuation",
                        "continuation_index": len(selected) - 1}
