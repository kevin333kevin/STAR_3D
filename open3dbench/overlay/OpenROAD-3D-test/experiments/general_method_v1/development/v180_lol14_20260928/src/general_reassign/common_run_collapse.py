"""Feature-selected common path-run alignment from the current fixed B.

Several complete, shared ordinary path runs are cumulatively aligned to one
die. This forms structural migration hypotheses, never a timing prediction.
"""

from __future__ import annotations

from copy import deepcopy
from math import ceil

from .common import digest
from .critical_cone_cover import SLOTS, _near_paths, _ordinary_movable
from .inventory import tier
from .native_repair import build_descriptor
from .extended_prefix_cover import propose_featured_extended_prefix_maps
from .prefix_component_cover import _row_domains
from .topology import paired_master


def _complete_shared_runs(data, paths_by_endpoint, *, suffixes,
                          eligible, protected):
    """Return only complete tier runs in an ordered prefix shared by all paths."""
    sequences = []
    for endpoint in sorted(paths_by_endpoint):
        for path in paths_by_endpoint[endpoint]:
            names = path.get("cells", ())
            if len(names) < 3 or any(name not in data["instances"]
                                      for name in names):
                return None, "reported path lacks a complete ordinary sequence"
            sequences.append(names)
    if not sequences:
        return None, "no near-critical path sequence"
    common = []
    for column in zip(*sequences):
        if len(set(column)) != 1:
            break
        common.append(column[0])
    if len(common) < 3:
        return None, "no shared ordered ordinary prefix"
    if any(not _ordinary_movable(data, name, eligible, protected, suffixes)
           for name in common[1:]):
        return None, "shared run contains a nonmovable ordinary cell"
    runs = []
    for name in common[1:]:
        value = tier(data["instances"][name]["master"], suffixes)
        if value is None:
            return None, "shared run has no ordinary tier"
        if not runs or runs[-1]["tier"] != value:
            runs.append({"tier": value, "cells": []})
        runs[-1]["cells"].append(name)
    next_index = len(common)
    last_tier = runs[-1]["tier"]
    complete_last = all(len(names) > next_index
        and tier(data["instances"][names[next_index]]["master"],
                 suffixes) != last_tier for names in sequences)
    if not complete_last:
        runs.pop()
    return runs, None


def propose_featured_common_run_maps(data, path_observations,
        baseline_paths, endpoint_slacks, *, library_paths, suffixes,
        eligible, protected, capacity_fraction, displacement_cap_um,
        capacity_options, options):
    """Use eight common-run hypotheses when current-B features support them.

    A failed or unsupported eight-slot probe selects the existing featured
    prefix/cone selector before any native attempt, keeping grants unchanged.
    """
    eligible, protected = set(eligible), set(protected)

    def fallback(reason):
        descriptors, diagnostics = propose_featured_extended_prefix_maps(
            data, path_observations, baseline_paths, endpoint_slacks,
            library_paths=library_paths, suffixes=suffixes,
            eligible=eligible, protected=protected,
            capacity_fraction=capacity_fraction,
            displacement_cap_um=displacement_cap_um,
            capacity_options=capacity_options, options=options)
        return descriptors, {**diagnostics,
            "common_run_selector_reason": reason,
            "common_run_selector_selected": False}

    if (len(baseline_paths) > int(options.get("max_input_paths", 10000))
            or len(endpoint_slacks) > int(options.get(
                "max_endpoint_table", 250000))):
        return fallback("input evidence exceeds common-run selector bounds")
    near_fraction = float(options.get("critical_cone_near_fraction", .8))
    if not 0 < near_fraction <= 1:
        raise ValueError("critical_cone_near_fraction must be in (0,1]")
    paths_by_endpoint, negative, threshold = _near_paths(
        baseline_paths, endpoint_slacks, near_fraction)
    near_endpoint_count = sum(-slack >= threshold for slack in negative.values())
    if len(paths_by_endpoint) != near_endpoint_count:
        return fallback("near-critical endpoint path evidence is incomplete")
    min_endpoints = int(options.get("common_run_min_endpoints", 100))
    min_runs = int(options.get("common_run_min_runs", 8))
    min_cells = int(options.get("common_run_min_cells", 32))
    max_runs = int(options.get("common_run_max_runs", 24))
    max_cells = int(options.get("common_run_max_cells", 96))
    max_targets = int(options.get("common_run_max_targets", 160))
    max_donors = int(options.get("common_run_max_donors", 128))
    if not (1 <= min_endpoints <= 1000 and 2 <= min_runs <= max_runs <= 24
            and 2 <= min_cells <= max_cells <= 96
            and 1 <= max_targets <= 160 and 1 <= max_donors <= 128):
        raise ValueError("common-run bounds exceed declared limits")
    if near_endpoint_count < min_endpoints:
        return fallback("too few near-critical endpoints share a run")
    runs, reason = _complete_shared_runs(
        data, paths_by_endpoint, suffixes=suffixes,
        eligible=eligible, protected=protected)
    if reason:
        return fallback(reason)
    common_cells = set(name for run in runs for name in run["cells"])
    if not (min_runs <= len(runs) <= max_runs
            and min_cells <= len(common_cells) <= max_cells):
        return fallback("complete common-run size outside selector bounds")
    counts = [ceil(len(runs) * index / 4) for index in range(1, 5)]
    if len(set(counts)) != 4:
        return fallback("common-run quartiles are not distinct")
    requests = [(destination, count) for destination in ("upper", "bottom")
                for count in counts]
    selected_maps = []
    for destination, count in requests:
        prefix = (name for run in runs[:count] for name in run["cells"])
        selected = {name for name in prefix
                    if tier(data["instances"][name]["master"], suffixes)
                    != destination}
        if not selected or any(selected == old for old in selected_maps):
            return fallback("common-run hypothesis duplicates another slot")
        selected_maps.append(selected)
    domains = _row_domains(
        data, set().union(*selected_maps), suffixes=suffixes,
        protected=protected, displacement_cap_um=displacement_cap_um,
        options=options)
    if len(domains) != len(set().union(*selected_maps)):
        return fallback("common-run intent lacks a destination row domain")

    budget = {**capacity_options, "max_donors": max_donors,
              "beam_width": int(options.get(
                  "common_run_donor_beam_width", 4)),
              "branch_width": int(options.get(
                  "common_run_donor_branch_width", 8))}
    geometry_options = {
        "defer_geometry_to_native_tier_dpl": True,
        "max_targets": max_targets,
        "max_collateral": int(options.get("max_collateral", 8)),
        "search_radius_um": float(options.get("search_radius_um", 50)),
    }
    descriptors, slots, seen_targets = [], [], set()
    for index, ((destination, count), selected) in enumerate(
            zip(requests, selected_maps)):
        intent = {name: paired_master(
            data["instances"][name]["master"], suffixes)
            for name in sorted(selected)}
        descriptor = build_descriptor(
            data, intent, common_cells - selected,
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
            return fallback("common-run capacity completion failed at "
                            + SLOTS[index])
        targets = descriptor["targets"]
        token = digest(dict(sorted(targets.items())))
        if token in seen_targets:
            return fallback("completed common-run target map duplicates a slot")
        seen_targets.add(token)
        completed_domains = _row_domains(
            data, targets, suffixes=suffixes, protected=protected,
            displacement_cap_um=displacement_cap_um, options=options)
        if len(completed_domains) != len(targets):
            return fallback("common-run donor lacks a destination row domain")
        source_id = descriptor["candidate_id"]
        descriptor["family"] = "critical_common_run_collapse"
        descriptor["source"] = "current_invocation_fresh_B_shared_path_runs"
        descriptor["rationale"] = (
            "cumulative complete shared path-run alignment; native timing "
            "and final route determine setup benefit")
        descriptor["critical_common_run_evidence"] = {
            "schema": "general_reassign_critical_common_run_evidence_v1",
            "slot": SLOTS[index], "destination_tier": destination,
            "complete_run_count": count,
            "complete_shared_run_count": len(runs),
            "complete_shared_cell_count": len(common_cells),
            "near_threshold_endpoint_count": near_endpoint_count,
            "intent_count": len(selected),
            "source_native_repair_candidate_id": source_id,
            "fixed_B_reconstruction": True,
            "same_invocation_routed_feedback": False,
            "structural_coverage_is_not_timing_gain": True,
            "temporary_overlap_allowed_on_both_dies": True,
        }
        value = {key: deepcopy(item) for key, item in descriptor.items()
                 if key not in {"candidate_id", "descriptor_digest"}}
        descriptor_token = digest(value)
        descriptor["candidate_id"] = "c_" + descriptor_token[:20]
        descriptor["descriptor_digest"] = descriptor_token
        descriptors.append(descriptor)
        slots.append({"slot": SLOTS[index],
                      "destination_tier": destination,
                      "complete_run_count": count,
                      "intent_count": len(selected),
                      "target_count": len(targets),
                      "donor_count": len(descriptor[
                          "native_repair_evidence"]["capacity_donors"])})
    return descriptors, {
        "schema": "general_reassign_critical_common_run_diagnostics_v1",
        "status": "complete", "selected_mechanism":
            "critical_common_run_collapse",
        "common_run_selector_selected": True,
        "fixed_B_reconstruction": True,
        "same_invocation_routed_feedback": False,
        "structural_coverage_is_not_timing_gain": True,
        "native_calls": 0,
        "near_fraction": near_fraction,
        "near_threshold_endpoint_count": near_endpoint_count,
        "complete_shared_run_count": len(runs),
        "complete_shared_run_lengths": [len(run["cells"]) for run in runs],
        "complete_shared_cell_count": len(common_cells),
        "slots": slots, "capacity_budget": budget,
        "conservative_memory_envelope_bytes": 19 * 2**30,
    }
