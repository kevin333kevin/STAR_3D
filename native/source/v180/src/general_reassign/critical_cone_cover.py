"""Bounded fresh-B near-critical cone coverage with cumulative tier maps.

The eight maps are registered before native evaluation.  Path incidence only
selects hypotheses; it is never represented as predicted setup improvement.
"""

from __future__ import annotations

from collections import defaultdict
from copy import deepcopy

from .common import digest
from .endpoint_coloring import _filter_geometry_domains
from .native_repair import build_descriptor
from .topology import paired_master


SLOTS = tuple(f"C{index}" for index in range(8))


def _failure(slot, reason, detail=None):
    value = {
        "family": "critical_cone_cover",
        "targets": {},
        "lane": "wns", "lane_score": 0.0,
        "source": "current_invocation_fresh_B_near_critical_paths",
        "rationale": "bounded structural cone hypothesis failed before native work",
        "critical_cone_evidence": {
            "schema": "general_reassign_critical_cone_evidence_v1",
            "slot": slot, "fixed_B_reconstruction": True,
            "structural_coverage_is_not_timing_gain": True,
            "same_invocation_routed_feedback": False,
        },
        "host_failure": {
            "reason": reason, "detail": detail,
            "consumes_attempt": True,
            "bounded_failure_not_impossibility": True,
        },
    }
    token = digest(value)
    return {**value, "candidate_id": "c_" + token[:20],
            "descriptor_digest": token}


def _bounded_int(options, name, default, ceiling):
    value = int(options.get(name, default))
    if not 1 <= value <= ceiling:
        raise ValueError(f"{name} must be in [1,{ceiling}]")
    return value


def _ordinary_movable(data, name, eligible, protected, suffixes):
    if name not in eligible or name in protected or name not in data["instances"]:
        return False
    try:
        paired = paired_master(data["instances"][name]["master"], suffixes)
    except (KeyError, ValueError):
        return False
    return bool(paired and paired in data["masters"])


def _near_paths(baseline_paths, endpoint_slacks, fraction):
    negative = {name: float(slack) for name, slack in endpoint_slacks.items()
                if float(slack) < 0.0}
    if not negative:
        return {}, {}, 0.0
    worst_debt = -min(negative.values())
    threshold = fraction * worst_debt
    near = {name for name, slack in negative.items()
            if -slack >= threshold}
    by_endpoint = defaultdict(list)
    for path in baseline_paths:
        endpoint = path.get("endpoint")
        if endpoint in near:
            by_endpoint[endpoint].append(path)
    return by_endpoint, negative, threshold


def _cover_groups(data, paths_by_endpoint, negative, *, eligible,
                  protected, suffixes, max_groups, max_trunk_cells):
    coverage = defaultdict(set)
    usable = set()
    for alternatives in paths_by_endpoint.values():
        for path in alternatives:
            for name in path.get("cells", ()):
                if name not in usable and _ordinary_movable(
                        data, name, eligible, protected, suffixes):
                    usable.add(name)
    for endpoint, alternatives in paths_by_endpoint.items():
        common = set.intersection(*(set(path.get("cells", ()))
                                    for path in alternatives))
        for name in common & usable:
            coverage[name].add(endpoint)
    covered = set()
    groups = []
    for _ in range(max_groups):
        ranked = sorted(coverage, key=lambda name: (
            -len(coverage[name] - covered),
            -sum(-negative[endpoint] for endpoint in coverage[name] - covered),
            name))
        if not ranked or not (coverage[ranked[0]] - covered):
            break
        anchor = ranked[0]
        assigned = coverage[anchor] - covered
        covered.update(assigned)
        assigned_paths = [path for endpoint in sorted(assigned)
                          for path in paths_by_endpoint[endpoint]]
        common = set.intersection(*(set(path.get("cells", ()))
                                    for path in assigned_paths)) & usable
        representative = min(assigned_paths, key=lambda path: (
            float(path["slack_ns"]), path["endpoint"],
            int(path.get("path_rank", 0))))
        sequence = list(dict.fromkeys(name for name in representative["cells"]
                                      if name in usable))
        anchor_index = sequence.index(anchor)
        lo, hi = anchor_index, anchor_index + 1
        while (lo > 0 and sequence[lo - 1] in common
               and hi - lo < max_trunk_cells):
            lo -= 1
        while (hi < len(sequence) and sequence[hi] in common
               and hi - lo < max_trunk_cells):
            hi += 1
        trunk = sequence[lo:hi]
        groups.append({
            "anchor": anchor, "trunk": trunk,
            "new_endpoint_count": len(assigned),
            "affected_endpoint_count": len(coverage[anchor]),
            "cumulative_covered_endpoints": len(covered),
            "selection_phase": "new_cone_coverage",
            "representative_endpoint": representative["endpoint"],
            "representative_B_slack_ns": float(
                representative["slack_ns"]),
        })
    # A large design can have one shared root for every near-critical path.
    # Spend remaining fixed slots on distinct downstream common segments of
    # that cone.  This keeps the user's several-group hypothesis testable
    # without inventing extra endpoint coverage or changing the slot budget.
    used = set().union(*(set(row["trunk"]) for row in groups))
    while groups and len(groups) < max_groups:
        ranked = sorted((name for name in coverage if name not in used),
                        key=lambda name: (
                            -len(coverage[name]),
                            -sum(-negative[endpoint]
                                 for endpoint in coverage[name]),
                            name))
        if not ranked:
            break
        anchor = ranked[0]
        affected = coverage[anchor]
        assigned_paths = [path for endpoint in sorted(affected)
                          for path in paths_by_endpoint[endpoint]]
        common = set.intersection(*(set(path.get("cells", ()))
                                    for path in assigned_paths)) & usable
        representative = min(assigned_paths, key=lambda path: (
            float(path["slack_ns"]), path["endpoint"],
            int(path.get("path_rank", 0))))
        sequence = list(dict.fromkeys(name for name in representative["cells"]
                                      if name in usable))
        anchor_index = sequence.index(anchor)
        lo, hi = anchor_index, anchor_index + 1
        while (lo > 0 and sequence[lo - 1] in common
               and sequence[lo - 1] not in used
               and hi - lo < max_trunk_cells):
            lo -= 1
        while (hi < len(sequence) and sequence[hi] in common
               and sequence[hi] not in used
               and hi - lo < max_trunk_cells):
            hi += 1
        trunk = [name for name in sequence[lo:hi] if name not in used]
        if not trunk:
            used.add(anchor)
            continue
        used.update(trunk)
        groups.append({
            "anchor": anchor, "trunk": trunk,
            "new_endpoint_count": 0,
            "affected_endpoint_count": len(affected),
            "cumulative_covered_endpoints": len(covered),
            "selection_phase": "shared_subcone_extension",
            "representative_endpoint": representative["endpoint"],
            "representative_B_slack_ns": float(
                representative["slack_ns"]),
        })
    return groups, len(covered), len(coverage)


def propose_critical_cone_maps(data, path_observations, baseline_paths,
        endpoint_slacks, *, library_paths, suffixes, eligible, protected,
        capacity_fraction, displacement_cap_um, capacity_options, options):
    """Return eight fixed-B structural prefixes, capacity-complete if possible.

    The same call signature as endpoint coloring lets the fourth-arm controller
    preserve its immutable eight-opportunity registry and native search gates.
    """
    del path_observations, library_paths
    eligible, protected = set(eligible), set(protected)
    max_groups = _bounded_int(options, "critical_cone_max_groups", 8, 8)
    max_trunk_cells = _bounded_int(options,
                                   "critical_cone_max_trunk_cells", 8, 8)
    max_paths = _bounded_int(options, "max_input_paths", 10000, 10000)
    max_endpoints = _bounded_int(options, "max_endpoint_table", 250000, 250000)
    max_targets = _bounded_int(options, "max_targets", 80, 80)
    max_donors = _bounded_int(options, "critical_cone_max_donors", 48, 64)
    donor_beam = _bounded_int(options, "critical_cone_donor_beam_width", 4, 8)
    donor_branch = _bounded_int(options, "critical_cone_donor_branch_width", 8, 16)
    near_fraction = float(options.get("critical_cone_near_fraction", 0.8))
    if not 0 < near_fraction <= 1:
        raise ValueError("critical_cone_near_fraction must be in (0,1]")
    if len(baseline_paths) > max_paths or len(endpoint_slacks) > max_endpoints:
        detail = {"paths": len(baseline_paths),
                  "endpoints": len(endpoint_slacks),
                  "path_cap": max_paths, "endpoint_cap": max_endpoints}
        return ([_failure(slot, "input bound exceeded", detail)
                 for slot in SLOTS],
                {"schema": "general_reassign_critical_cone_diagnostics_v1",
                 "status": "input_bound_exceeded", "detail": detail,
                 "native_calls": 0, "slots": len(SLOTS)})
    paths_by_endpoint, negative, threshold = _near_paths(
        baseline_paths, endpoint_slacks, near_fraction)
    near_endpoint_count = sum(-slack >= threshold for slack in negative.values())
    groups, covered, available = _cover_groups(
        data, paths_by_endpoint, negative, eligible=eligible,
        protected=protected, suffixes=suffixes,
        max_groups=max_groups, max_trunk_cells=max_trunk_cells)
    all_group_cells = set().union(*(set(row["trunk"]) for row in groups))
    geometry = {"context": 0,
                "variables": [{"name": name} for name in sorted(all_group_cells)],
                "anchors": [], "component_variable_sets": [], "outputs": []}
    _filter_geometry_domains(
        data, [geometry], suffixes=suffixes, protected=protected,
        displacement_cap_um=displacement_cap_um, options=options)
    domains = {row["name"]: row["bounded_geometry_domain_size"]
               for row in geometry["variables"]}
    budget = {**capacity_options,
              "max_donors": max_donors,
              "beam_width": donor_beam,
              "branch_width": donor_branch}
    geometry_options = {
        "defer_geometry_to_native_tier_dpl": True,
        "max_targets": max_targets,
        "max_collateral": _bounded_int(options, "max_collateral", 8, 8),
        "search_radius_um": float(options.get("search_radius_um", 50)),
    }
    descriptors, slot_diagnostics = [], []
    selected, seen = set(), set()
    for index, slot in enumerate(SLOTS):
        reason = None
        if index >= len(groups):
            reason = "no distinct near-critical cone group"
        else:
            group = groups[index]
            selected.update(group["trunk"])
            if group["anchor"] not in domains:
                reason = "shared cone anchor lacks a destination row domain"
            elif not all(name in domains for name in selected):
                reason = "shared trunk cell lacks a destination row domain"
            elif len(selected) > max_targets:
                reason = "cumulative intent exceeds target bound"
            elif frozenset(selected) in seen:
                reason = "cumulative intent duplicates an earlier slot"
        if reason is None:
            seen.add(frozenset(selected))
            intent = {name: paired_master(data["instances"][name]["master"],
                                          suffixes) for name in sorted(selected)}
            evidence = {
                "lane": "wns", "lane_score": 0.0,
                "fixed_B_reconstruction": True,
                "same_invocation_routed_feedback": False,
                "structural_coverage_is_not_timing_gain": True,
                "cone_prefix_count": index + 1,
            }
            descriptor = build_descriptor(
                data, intent, all_group_cells - selected, evidence,
                eligible=eligible, protected=protected,
                suffixes=suffixes, capacity_fraction=capacity_fraction,
                displacement_cap_um=displacement_cap_um,
                capacity_options=budget, options=geometry_options,
                baseline_endpoints=endpoint_slacks,
                baseline_paths=baseline_paths)
            if descriptor.get("host_failure"):
                reason = descriptor["host_failure"]["reason"]
            else:
                original = deepcopy(descriptor)
                descriptor["family"] = "critical_cone_cover"
                descriptor["source"] = (
                    "current_invocation_fresh_B_near_critical_paths")
                descriptor["rationale"] = (
                    "cumulative shared-trunk tier hypothesis; native timing "
                    "and final route determine setup benefit")
                descriptor["critical_cone_evidence"] = {
                    "schema": "general_reassign_critical_cone_evidence_v1",
                    "slot": slot, "cone_prefix_count": index + 1,
                    "new_endpoint_count": group["new_endpoint_count"],
                    "affected_endpoint_count": group[
                        "affected_endpoint_count"],
                    "selection_phase": group["selection_phase"],
                    "cumulative_covered_endpoints": group[
                        "cumulative_covered_endpoints"],
                    "near_threshold_endpoint_count": near_endpoint_count,
                    "near_threshold_reported_endpoint_count": len(paths_by_endpoint),
                    "anchor": group["anchor"],
                    "trunk": group["trunk"],
                    "all_group_cells": sorted(all_group_cells),
                    "bounded_row_domains": {name: domains[name]
                                            for name in sorted(selected)},
                    "fixed_B_reconstruction": True,
                    "structural_coverage_is_not_timing_gain": True,
                    "same_invocation_routed_feedback": False,
                    "source_native_repair_candidate_id": original[
                        "candidate_id"],
                }
                value = {key: deepcopy(item) for key, item
                         in descriptor.items()
                         if key not in {"candidate_id", "descriptor_digest"}}
                token = digest(value)
                descriptor["candidate_id"] = "c_" + token[:20]
                descriptor["descriptor_digest"] = token
        if reason is not None:
            descriptor = _failure(slot, reason, {
                "cone_prefix_count": index + 1,
                "intent_count": len(selected),
                "group_count": len(groups),
            })
        descriptors.append(descriptor)
        slot_diagnostics.append({
            "slot": slot, "host_failure": bool(descriptor.get("host_failure")),
            "reason": reason,
            "intent_count": len(selected),
            "complete_target_count": len(descriptor.get("targets", {})),
            "near_threshold_reported_paths_hit": (
                groups[index]["cumulative_covered_endpoints"]
                if index < len(groups) else covered),
        })
    return descriptors, {
        "schema": "general_reassign_critical_cone_diagnostics_v1",
        "status": "complete", "native_calls": 0,
        "routed_inputs": False, "historical_inputs": False,
        "near_fraction": near_fraction,
        "near_debt_threshold_ns": threshold,
        "negative_endpoint_count": len(negative),
        "near_threshold_endpoint_count": near_endpoint_count,
        "near_threshold_reported_endpoint_count": len(paths_by_endpoint),
        "near_threshold_missing_report_count": (
            near_endpoint_count - len(paths_by_endpoint)),
        "eligible_common_path_cells": available,
        "covered_near_endpoints": covered,
        "groups": groups,
        "capacity_budget": budget,
        "slots": slot_diagnostics,
        "fixed_B_reconstruction": True,
        "structural_coverage_is_not_timing_gain": True,
        "conservative_memory_envelope_bytes": 19 * 2**30,
    }
