"""Feature-selected complete path-prefix groups from the current fixed B.

An overlapping prefix is selected as a whole so the selected reported paths
do not acquire a new tier transition merely because a shared trunk was cut
midway.  This is structural candidate generation, never a timing prediction.
"""

from __future__ import annotations

from collections import defaultdict
from copy import deepcopy

from .common import digest
from .critical_cone_cover import (
    SLOTS, _near_paths, _ordinary_movable, propose_critical_cone_maps)
from .endpoint_coloring import _filter_geometry_domains
from .inventory import tier
from .native_repair import build_descriptor
from .topology import paired_master


def _prefix_components(data, paths_by_endpoint, *, eligible, protected,
                       suffixes, max_components, max_group_cells, max_intent):
    """Partition first same-tier path runs by shared ordinary cells."""
    parents = {}
    prefixes = []
    destinations = defaultdict(set)

    def find(name):
        while parents[name] != name:
            parents[name] = parents[parents[name]]
            name = parents[name]
        return name

    for endpoint in sorted(paths_by_endpoint):
        for path in paths_by_endpoint[endpoint]:
            names = path.get("cells", ())
            if len(names) < 3 or any(name not in data["instances"]
                                      for name in names):
                return None, "near-critical path lacks a complete cell sequence"
            tiers = [tier(data["instances"][name]["master"], suffixes)
                     for name in names]
            source = tiers[1]
            if source is None or tiers[0] != source:
                return None, "path does not start with a same-tier ordinary run"
            boundary = 2
            while boundary < len(names) and tiers[boundary] == source:
                boundary += 1
            if boundary == len(names) or tiers[boundary] is None:
                return None, "first ordinary run lacks a destination tier"
            target_tier = tiers[boundary]
            segment = list(dict.fromkeys(names[1:boundary]))
            if not segment or any(not _ordinary_movable(
                    data, name, eligible, protected, suffixes)
                    for name in segment):
                return None, "first ordinary run is not fully movable"
            if any(tier(paired_master(data["instances"][name]["master"],
                                    suffixes), suffixes) != target_tier
                   for name in segment):
                return None, "first ordinary run has no paired destination"
            for name in segment:
                parents.setdefault(name, name)
                destinations[name].add(target_tier)
            anchor = segment[0]
            for name in segment[1:]:
                parents[find(name)] = find(anchor)
            prefixes.append({"endpoint": endpoint, "cells": segment,
                             "target_tier": target_tier})
    if any(len(value) != 1 for value in destinations.values()):
        return None, "shared prefix cell requests conflicting destinations"
    groups = defaultdict(lambda: {"cells": set(), "endpoints": set(),
                                  "path_count": 0, "destination_tiers": set()})
    for prefix in prefixes:
        group = groups[find(prefix["cells"][0])]
        group["cells"].update(prefix["cells"])
        group["endpoints"].add(prefix["endpoint"])
        group["path_count"] += 1
        group["destination_tiers"].add(prefix["target_tier"])
    ordered = [{"cells": sorted(group["cells"]),
                "endpoints": sorted(group["endpoints"]),
                "endpoint_count": len(group["endpoints"]),
                "path_count": group["path_count"],
                "destination_tiers": sorted(group["destination_tiers"])}
               for group in groups.values()]
    ordered.sort(key=lambda row: (-row["endpoint_count"],
                                  -len(row["cells"]), row["cells"][0]))
    if not (2 <= len(ordered) <= max_components):
        return None, "path-prefix component count outside bounded selector"
    if (sum(len(row["cells"]) for row in ordered) > max_intent
            or any(len(row["cells"]) > max_group_cells for row in ordered)):
        return None, "path-prefix component size outside bounded selector"
    return ordered, None


def _endpoint_completion_counts(groups):
    """Count endpoints only after every reported alternative group is chosen."""
    required = defaultdict(set)
    for index, group in enumerate(groups):
        for endpoint in group["endpoints"]:
            required[endpoint].add(index)
    touched, completed = [], []
    for index in range(len(groups)):
        selected = set(range(index + 1))
        touched.append(sum(bool(needed & selected)
                           for needed in required.values()))
        completed.append(sum(needed <= selected
                             for needed in required.values()))
    return touched, completed


def _row_domains(data, names, *, suffixes, protected,
                 displacement_cap_um, options):
    if not names:
        return {}
    context = {"context": 0,
               "variables": [{"name": name} for name in sorted(names)],
               "anchors": [], "component_variable_sets": [], "outputs": []}
    _filter_geometry_domains(
        data, [context], suffixes=suffixes, protected=protected,
        displacement_cap_um=displacement_cap_um, options=options)
    return {row["name"]: row["bounded_geometry_domain_size"]
            for row in context["variables"]}


def propose_featured_cone_maps(data, path_observations, baseline_paths,
        endpoint_slacks, *, library_paths, suffixes, eligible, protected,
        capacity_fraction, displacement_cap_um, capacity_options, options):
    """Choose complete prefix components when the fixed-B feature warrants it.

    Every outcome is an eight-slot registry.  A structural or capacity failure
    selects the existing bounded shared-cone policy before any native call.
    """
    eligible, protected = set(eligible), set(protected)

    def fallback(reason):
        descriptors, diagnostics = propose_critical_cone_maps(
            data, path_observations, baseline_paths, endpoint_slacks,
            library_paths=library_paths, suffixes=suffixes,
            eligible=eligible, protected=protected,
            capacity_fraction=capacity_fraction,
            displacement_cap_um=displacement_cap_um,
            capacity_options=capacity_options, options=options)
        return descriptors, {**diagnostics,
            "selected_mechanism": "critical_cone_cover",
            "prefix_selector_reason": reason}

    if (len(baseline_paths) > int(options.get("max_input_paths", 10000))
            or len(endpoint_slacks) > int(options.get(
                "max_endpoint_table", 250000))):
        return fallback("input evidence exceeds prefix selector bounds")
    near_fraction = float(options.get("critical_cone_near_fraction", 0.8))
    if not 0 < near_fraction <= 1:
        raise ValueError("critical_cone_near_fraction must be in (0,1]")
    paths_by_endpoint, negative, threshold = _near_paths(
        baseline_paths, endpoint_slacks, near_fraction)
    near_endpoint_count = sum(-slack >= threshold for slack in negative.values())
    if len(paths_by_endpoint) != near_endpoint_count or not paths_by_endpoint:
        return fallback("near-critical endpoint path evidence is incomplete")
    max_components = int(options.get("critical_prefix_max_components", 8))
    max_group_cells = int(options.get("critical_prefix_max_group_cells", 16))
    max_intent = int(options.get("critical_prefix_max_intent", 64))
    max_targets = int(options.get("critical_prefix_max_targets", 160))
    max_donors = int(options.get("critical_prefix_max_donors", 128))
    if not (2 <= max_components <= 8 and 1 <= max_group_cells <= 32
            and 1 <= max_intent <= 80 and 1 <= max_targets <= 160
            and 1 <= max_donors <= 128):
        raise ValueError("critical-prefix bounds exceed declared limits")
    groups, reason = _prefix_components(
        data, paths_by_endpoint, eligible=eligible, protected=protected,
        suffixes=suffixes, max_components=max_components,
        max_group_cells=max_group_cells, max_intent=max_intent)
    if reason:
        return fallback(reason)
    if len(groups) != len(SLOTS):
        return fallback("prefix groups do not fill the fixed eight slots")
    touched_counts, completed_counts = _endpoint_completion_counts(groups)
    all_cells = set(name for group in groups for name in group["cells"])
    domains = _row_domains(
        data, all_cells, suffixes=suffixes, protected=protected,
        displacement_cap_um=displacement_cap_um, options=options)
    if len(domains) != len(all_cells):
        return fallback("a complete prefix lacks a destination row domain")

    budget = {**capacity_options, "max_donors": max_donors,
              "beam_width": int(options.get(
                  "critical_prefix_donor_beam_width", 4)),
              "branch_width": int(options.get(
                  "critical_prefix_donor_branch_width", 8))}
    geometry_options = {
        "defer_geometry_to_native_tier_dpl": True,
        "max_targets": max_targets,
        "max_collateral": int(options.get("max_collateral", 8)),
        "search_radius_um": float(options.get("search_radius_um", 50)),
    }
    selected, descriptors, slots = set(), [], []
    for index, group in enumerate(groups):
        selected.update(group["cells"])
        intent = {name: paired_master(data["instances"][name]["master"],
                                      suffixes) for name in sorted(selected)}
        descriptor = build_descriptor(
            data, intent, all_cells - selected,
            {"lane": "wns", "lane_score": 0.0,
             "fixed_B_reconstruction": True,
             "same_invocation_routed_feedback": False,
             "structural_coverage_is_not_timing_gain": True},
            eligible=eligible, protected=protected, suffixes=suffixes,
            capacity_fraction=capacity_fraction,
            displacement_cap_um=displacement_cap_um,
            capacity_options=budget, options=geometry_options,
            baseline_endpoints=endpoint_slacks,
            baseline_paths=baseline_paths)
        if descriptor.get("host_failure"):
            return fallback("prefix capacity completion failed at " + SLOTS[index])
        completed_domains = _row_domains(
            data, descriptor["targets"], suffixes=suffixes,
            protected=protected,
            displacement_cap_um=displacement_cap_um, options=options)
        if len(completed_domains) != len(descriptor["targets"]):
            return fallback("prefix capacity donor lacks a destination row domain")
        source_id = descriptor["candidate_id"]
        descriptor["family"] = "critical_prefix_components"
        descriptor["source"] = "current_invocation_fresh_B_complete_path_prefixes"
        descriptor["rationale"] = (
            "cumulative complete same-tier path-prefix groups; native timing "
            "and final route determine setup benefit")
        descriptor["critical_prefix_evidence"] = {
            "schema": "general_reassign_critical_prefix_evidence_v1",
            "slot": SLOTS[index], "component_count": len(groups),
            "added_group_cells": group["cells"],
            "added_group_endpoint_count": group["endpoint_count"],
            "cumulative_intent_count": len(selected),
            "cumulative_touched_reported_endpoint_count":
                touched_counts[index],
            "cumulative_reported_endpoint_count": completed_counts[index],
            "near_threshold_endpoint_count": near_endpoint_count,
            "source_native_repair_candidate_id": source_id,
            "fixed_B_reconstruction": True,
            "structural_coverage_is_not_timing_gain": True,
            "temporary_overlap_allowed_on_both_dies": True,
            "same_invocation_routed_feedback": False,
        }
        value = {key: deepcopy(item) for key, item in descriptor.items()
                 if key not in {"candidate_id", "descriptor_digest"}}
        token = digest(value)
        descriptor["candidate_id"] = "c_" + token[:20]
        descriptor["descriptor_digest"] = token
        descriptors.append(descriptor)
        slots.append({"slot": SLOTS[index],
                      "target_count": len(descriptor["targets"]),
                      "donor_count": len(descriptor["native_repair_evidence"][
                          "capacity_donors"]),
                      "cumulative_intent_count": len(selected)})
    return descriptors, {
        "schema": "general_reassign_critical_prefix_diagnostics_v1",
        "status": "complete", "selected_mechanism": "critical_prefix_components",
        "fixed_B_reconstruction": True,
        "same_invocation_routed_feedback": False,
        "structural_coverage_is_not_timing_gain": True,
        "native_calls": 0, "near_fraction": near_fraction,
        "near_threshold_endpoint_count": near_endpoint_count,
        "component_count": len(groups),
        "component_sizes": [len(group["cells"]) for group in groups],
        "component_endpoint_counts": [group["endpoint_count"]
                                      for group in groups],
        "touched_reported_endpoint_counts": touched_counts,
        "all_alternatives_completed_endpoint_counts": completed_counts,
        "slots": slots, "capacity_budget": budget,
        "conservative_memory_envelope_bytes": 19 * 2**30,
    }
