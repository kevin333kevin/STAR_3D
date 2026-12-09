"""Broader complete first-run groups packed into eight fixed opportunities."""

from __future__ import annotations

from copy import deepcopy

from .common import digest
from .critical_cone_cover import SLOTS, _near_paths
from .native_repair import build_descriptor
from .prefix_component_cover import (
    _endpoint_completion_counts, _prefix_components, _row_domains,
    propose_featured_cone_maps)
from .topology import paired_master


def _group_bundles(component_count):
    """Pack the least incident tail groups in pairs, preserving early slots."""
    if not 9 <= component_count <= 12:
        raise ValueError("extended prefix needs 9..12 components")
    singles = 16 - component_count
    bundles = [[index] for index in range(singles)]
    bundles.extend([index, index + 1]
                   for index in range(singles, component_count, 2))
    assert len(bundles) == len(SLOTS)
    return bundles


def propose_featured_extended_prefix_maps(data, path_observations,
        baseline_paths, endpoint_slacks, *, library_paths, suffixes,
        eligible, protected, capacity_fraction, displacement_cap_um,
        capacity_options, options):
    """Try broader current-B first-run coverage, then the prior selector."""
    eligible, protected = set(eligible), set(protected)

    def fallback(reason):
        descriptors, diagnostics = propose_featured_cone_maps(
            data, path_observations, baseline_paths, endpoint_slacks,
            library_paths=library_paths, suffixes=suffixes,
            eligible=eligible, protected=protected,
            capacity_fraction=capacity_fraction,
            displacement_cap_um=displacement_cap_um,
            capacity_options=capacity_options, options=options)
        return descriptors, {**diagnostics,
            "extended_prefix_selector_reason": reason,
            "extended_prefix_selector_selected": False}

    if (len(baseline_paths) > int(options.get("max_input_paths", 10000))
            or len(endpoint_slacks) > int(options.get(
                "max_endpoint_table", 250000))):
        return fallback("input evidence exceeds extended-prefix bounds")
    near_fraction = float(options.get("extended_prefix_near_fraction", .5))
    min_endpoints = int(options.get("extended_prefix_min_endpoints", 200))
    max_components = int(options.get("extended_prefix_max_components", 12))
    max_group_cells = int(options.get("extended_prefix_max_group_cells", 16))
    max_intent = int(options.get("extended_prefix_max_intent", 80))
    max_targets = int(options.get("extended_prefix_max_targets", 160))
    max_donors = int(options.get("extended_prefix_max_donors", 128))
    if not (0 < near_fraction <= 1 and 1 <= min_endpoints <= 1000
            and 9 <= max_components <= 12 and 1 <= max_group_cells <= 32
            and 1 <= max_intent <= 80 and 1 <= max_targets <= 160
            and 1 <= max_donors <= 128):
        raise ValueError("extended-prefix bounds exceed declared limits")
    by_endpoint, negative, threshold = _near_paths(
        baseline_paths, endpoint_slacks, near_fraction)
    near_endpoint_count = sum(-slack >= threshold for slack in negative.values())
    if len(by_endpoint) != near_endpoint_count:
        return fallback("near-critical endpoint path evidence is incomplete")
    if near_endpoint_count < min_endpoints:
        return fallback("too few near-critical endpoints for broad prefix")
    groups, reason = _prefix_components(
        data, by_endpoint, eligible=eligible, protected=protected,
        suffixes=suffixes, max_components=max_components,
        max_group_cells=max_group_cells, max_intent=max_intent)
    if reason:
        return fallback(reason)
    if not 9 <= len(groups) <= 12:
        return fallback("extended prefix component count outside selector")
    bundles = _group_bundles(len(groups))
    all_cells = set(name for group in groups for name in group["cells"])
    domains = _row_domains(
        data, all_cells, suffixes=suffixes, protected=protected,
        displacement_cap_um=displacement_cap_um, options=options)
    if len(domains) != len(all_cells):
        return fallback("extended prefix lacks a destination row domain")
    touched, completed = _endpoint_completion_counts(groups)
    budget = {**capacity_options, "max_donors": max_donors,
              "beam_width": int(options.get(
                  "extended_prefix_donor_beam_width", 4)),
              "branch_width": int(options.get(
                  "extended_prefix_donor_branch_width", 8))}
    geometry_options = {
        "defer_geometry_to_native_tier_dpl": True,
        "max_targets": max_targets,
        "max_collateral": int(options.get("max_collateral", 8)),
        "search_radius_um": float(options.get("search_radius_um", 50)),
    }
    selected, descriptors, slots, seen_targets = set(), [], [], set()
    for slot, bundle in enumerate(bundles):
        for index in bundle:
            selected.update(groups[index]["cells"])
        intent = {name: paired_master(
            data["instances"][name]["master"], suffixes)
            for name in sorted(selected)}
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
            return fallback("extended prefix capacity completion failed at "
                            + SLOTS[slot])
        targets = descriptor["targets"]
        target_digest = digest(dict(sorted(targets.items())))
        if target_digest in seen_targets:
            return fallback("extended prefix target map duplicates a slot")
        seen_targets.add(target_digest)
        complete_domains = _row_domains(
            data, targets, suffixes=suffixes, protected=protected,
            displacement_cap_um=displacement_cap_um, options=options)
        if len(complete_domains) != len(targets):
            return fallback("extended prefix donor lacks a destination row domain")
        original_id = descriptor["candidate_id"]
        descriptor["family"] = "critical_extended_prefix_components"
        descriptor["source"] = (
            "current_invocation_fresh_B_complete_extended_path_prefixes")
        descriptor["rationale"] = (
            "cumulative broad complete path-prefix groups; native timing "
            "and final route determine setup benefit")
        descriptor["critical_extended_prefix_evidence"] = {
            "schema": "general_reassign_critical_extended_prefix_evidence_v1",
            "slot": SLOTS[slot],
            "component_count": len(groups),
            "bundle_component_indices": bundle,
            "added_group_cells": sorted(name for index in bundle
                                        for name in groups[index]["cells"]),
            "cumulative_intent_count": len(selected),
            "cumulative_touched_reported_endpoint_count":
                touched[bundle[-1]],
            "cumulative_reported_endpoint_count":
                completed[bundle[-1]],
            "near_threshold_endpoint_count": near_endpoint_count,
            "source_native_repair_candidate_id": original_id,
            "fixed_B_reconstruction": True,
            "same_invocation_routed_feedback": False,
            "structural_coverage_is_not_timing_gain": True,
            "temporary_overlap_allowed_on_both_dies": True,
        }
        value = {key: deepcopy(item) for key, item in descriptor.items()
                 if key not in {"candidate_id", "descriptor_digest"}}
        token = digest(value)
        descriptor["candidate_id"] = "c_" + token[:20]
        descriptor["descriptor_digest"] = token
        descriptors.append(descriptor)
        slots.append({"slot": SLOTS[slot],
                      "bundle_component_indices": bundle,
                      "intent_count": len(selected),
                      "target_count": len(targets),
                      "donor_count": len(descriptor[
                          "native_repair_evidence"]["capacity_donors"])})
    return descriptors, {
        "schema": "general_reassign_critical_extended_prefix_diagnostics_v1",
        "status": "complete",
        "selected_mechanism": "critical_extended_prefix_components",
        "extended_prefix_selector_selected": True,
        "fixed_B_reconstruction": True,
        "same_invocation_routed_feedback": False,
        "structural_coverage_is_not_timing_gain": True,
        "native_calls": 0, "near_fraction": near_fraction,
        "near_threshold_endpoint_count": near_endpoint_count,
        "component_count": len(groups),
        "component_sizes": [len(group["cells"]) for group in groups],
        "component_endpoint_counts": [group["endpoint_count"]
                                      for group in groups],
        "touched_reported_endpoint_counts": [touched[bundle[-1]]
                                             for bundle in bundles],
        "all_alternatives_completed_endpoint_counts": [
            completed[bundle[-1]] for bundle in bundles],
        "slots": slots, "capacity_budget": budget,
        "conservative_memory_envelope_bytes": 19 * 2**30,
    }
