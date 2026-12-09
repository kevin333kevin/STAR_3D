"""Bounded, native-measured delete/replace trajectories rebuilt from fixed B.

The policy owns exactly two four-step trajectories.  A descriptor is bound to
its slot before a native call.  Later descriptors may use only complete setup
endpoint/path observations produced by earlier slots in the same invocation;
every electrical map and every ordinary placement certificate is rebuilt from
fixed B.
"""
from __future__ import annotations

from copy import deepcopy
from collections import defaultdict
import math

from .capacity import CapacityCompensator
from .common import digest
from .inventory import tier
from .joint_row_assignment import plan_identity, plan_joint_rows
from .spatial_exchange import _capacity_ok
from .topology import paired_master


PHASES = ("seed", "deletion", "replacement", "repair")
TRAJECTORIES = 2
FIXED_ATTEMPTS = len(PHASES) * TRAJECTORIES


def _finite(value):
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def complete_response(baseline, measured):
    """Join complete max-setup endpoint vectors; missing values are unknown."""
    if set(baseline) != set(measured):
        raise ValueError("native repair requires identical complete endpoint keys")
    rows = {}
    for endpoint in sorted(baseline):
        b, m = baseline[endpoint], measured[endpoint]
        if not _finite(b) or not _finite(m):
            raise ValueError("native repair endpoint table contains a non-finite value")
        before_debt = max(0.0, -float(b))
        measured_debt = max(0.0, -float(m))
        rows[endpoint] = {
            "baseline_slack_ns": float(b),
            "measured_slack_ns": float(m),
            "recovered_debt_ns": max(0.0, before_debt - measured_debt),
            "added_debt_ns": max(0.0, measured_debt - before_debt),
            "remaining_debt_ns": measured_debt,
        }
    return rows


def bound_path_evidence(paths, *, max_representatives=64,
                        max_stages=4096, max_pin_records=8192):
    """Bound current-M/B path support without truncating endpoint vectors."""
    limits = (int(max_representatives), int(max_stages), int(max_pin_records))
    if any(value < 1 for value in limits):
        raise ValueError("native repair path-evidence limits must be positive")
    ordered = sorted(
        (path for path in paths if path.get("mode") == "max"
         and _finite(path.get("slack_ns")) and float(path["slack_ns"]) < 0),
        key=lambda path: (float(path["slack_ns"]),
                          int(path.get("path_rank", 0)),
                          path.get("endpoint", "")))
    retained, stages, pins = [], 0, 0
    for path in ordered:
        path_stages = len(path.get("cells", ()))
        path_pins = len(path.get("arcs", ()))
        if (len(retained) >= limits[0]
                or stages + path_stages > limits[1]
                or pins + path_pins > limits[2]):
            continue
        retained.append(path)
        stages += path_stages
        pins += path_pins
    return retained, {
        "input_paths": len(paths), "eligible_negative_max_paths": len(ordered),
        "retained_paths": len(retained), "retained_stages": stages,
        "retained_pin_records": pins,
        "limits": {"representatives": limits[0], "stages": limits[1],
                   "pin_records": limits[2]},
        "truncated": len(retained) < len(ordered),
        "complete_endpoint_vectors_untruncated": True,
    }


def observation_candidate_ids(records, baseline_metrics, *, per_trajectory=4):
    """Choose the bounded records whose full M evidence will be loaded."""
    selected = []
    for trajectory in range(TRAJECTORIES):
        candidates = []
        for record in records:
            evidence = record.get("descriptor", {}).get(
                "native_repair_evidence", {})
            metrics = record.get("metrics", {})
            if (evidence.get("trajectory") != trajectory
                    or record.get("status") != "complete"
                    or not record.get("physical_passed")
                    or not record.get("timing_passed")
                    or any(not _finite(metrics.get(key))
                           for key in ("setup_tns_ns", "setup_wns_ns"))):
                continue
            candidates.append(record)
        frontier = []
        for record in candidates:
            metrics = record["metrics"]
            if not any(
                    other is not record
                    and other["metrics"]["setup_tns_ns"] >= metrics["setup_tns_ns"]
                    and other["metrics"]["setup_wns_ns"] >= metrics["setup_wns_ns"]
                    and (other["metrics"]["setup_tns_ns"] > metrics["setup_tns_ns"]
                         or other["metrics"]["setup_wns_ns"] > metrics["setup_wns_ns"])
                    for other in candidates):
                frontier.append(record)

        def key(record):
            gains, nonregressing = [], True
            for metric in ("setup_tns_ns", "setup_wns_ns"):
                b, m = float(baseline_metrics[metric]), float(record["metrics"][metric])
                nonregressing &= min(m, 0.0) >= min(b, 0.0)
                gains.append((m - b) / abs(b) if b < 0 else m - b)
            phase = int(record["descriptor"]["native_repair_evidence"].get(
                "phase_index", 0))
            return (not nonregressing, -min(gains), -max(gains), -phase,
                    record["candidate_id"])

        selected.extend(record["candidate_id"] for record in
                        sorted(frontier, key=key)[:int(per_trajectory)])
    return set(selected)


def _path_cells_by_endpoint(paths):
    result = defaultdict(set)
    for path in paths:
        if path.get("mode") != "max" or not path.get("endpoint"):
            continue
        result[path["endpoint"]].update(path.get("cells", ()))
    return result


def choose_deletion_block(intent, response, paths, *, max_cells=3):
    """Choose an observed adverse block, or the least-supported active block."""
    if len(intent) <= 1:
        return []
    incidence = _path_cells_by_endpoint(paths)
    scored = []
    for name in sorted(intent):
        adverse = recovery = remaining = 0.0
        supported = 0
        for endpoint, cells in incidence.items():
            if name not in cells or endpoint not in response:
                continue
            supported += 1
            adverse += response[endpoint]["added_debt_ns"]
            recovery += response[endpoint]["recovered_debt_ns"]
            remaining += response[endpoint]["remaining_debt_ns"]
        # Adverse incidence is the first hypothesis.  With no adverse debt,
        # remove the active cell with the weakest measured recovery support.
        scored.append((name, adverse, recovery, remaining, supported))
    adverse = [row for row in scored if row[1] > 0]
    if adverse:
        ordered = sorted(adverse, key=lambda row: (-row[1], row[2], -row[3], row[0]))
    else:
        ordered = sorted(scored, key=lambda row: (row[2], row[4], -row[3], row[0]))
    count = min(max_cells, max(1, len(intent) // 4), len(intent) - 1)
    return [row[0] for row in ordered[:count]]


def choose_replacement_block(data, eligible, intent, retained, response, paths,
                             suffixes, *, max_cells=3):
    """Select new B cells only from validated unresolved/current-M paths."""
    incidence = _path_cells_by_endpoint(paths)
    scores = defaultdict(lambda: [0.0, 0.0, 0])
    forbidden = set(intent) | set(retained)
    for endpoint, cells in incidence.items():
        row = response.get(endpoint)
        if row is None:
            continue
        debt = row["added_debt_ns"] * 2.0 + row["remaining_debt_ns"]
        if debt <= 0:
            continue
        for name in cells:
            if name in forbidden or name not in eligible or name not in data["instances"]:
                continue
            try:
                destination = paired_master(data["instances"][name]["master"], suffixes)
            except (KeyError, ValueError):
                continue
            if not destination or destination not in data["masters"]:
                continue
            scores[name][0] += debt
            scores[name][1] += row["added_debt_ns"]
            scores[name][2] += 1
    ordered = sorted(scores, key=lambda name: (
        -scores[name][0], -scores[name][1], -scores[name][2], name))
    return ordered[:max_cells]


def pareto_archive(records, baseline_metrics, observations, trajectory, limit=4):
    """Return a small same-stage archive; only native measurements enter it."""
    candidates = []
    for record in records:
        evidence = record.get("descriptor", {}).get("native_repair_evidence", {})
        metrics = record.get("metrics", {})
        if (evidence.get("trajectory") != trajectory
                or record.get("status") != "complete"
                or not record.get("physical_passed")
                or not record.get("timing_passed")
                or record.get("candidate_id") not in observations
                or any(not _finite(metrics.get(key))
                       for key in ("setup_tns_ns", "setup_wns_ns"))):
            continue
        candidates.append(record)
    frontier = []
    for record in candidates:
        metrics = record["metrics"]
        dominated = any(
            other is not record
            and other["metrics"]["setup_tns_ns"] >= metrics["setup_tns_ns"]
            and other["metrics"]["setup_wns_ns"] >= metrics["setup_wns_ns"]
            and (other["metrics"]["setup_tns_ns"] > metrics["setup_tns_ns"]
                 or other["metrics"]["setup_wns_ns"] > metrics["setup_wns_ns"])
            for other in candidates)
        if not dominated:
            frontier.append(record)

    def key(record):
        gains = []
        nonregressing = True
        for metric in ("setup_tns_ns", "setup_wns_ns"):
            b, m = float(baseline_metrics[metric]), float(record["metrics"][metric])
            nonregressing &= min(m, 0.0) >= min(b, 0.0)
            gains.append((m - b) / abs(b) if b < 0 else m - b)
        evidence = record["descriptor"]["native_repair_evidence"]
        return (not nonregressing, -min(gains), -max(gains),
                -int(evidence.get("phase_index", 0)), record["candidate_id"])

    return sorted(frontier, key=key)[:limit]


def _electrical_intent(descriptor):
    evidence = descriptor.get("native_repair_evidence", {})
    if evidence.get("electrical_intent"):
        return dict(evidence["electrical_intent"])
    donors = set(descriptor.get("capacity_compensation", {}).get("donors", ()))
    return {name: master for name, master in descriptor.get("targets", {}).items()
            if name not in donors}


def _source(descriptor):
    intent = _electrical_intent(descriptor)
    return {
        "source_candidate_id": descriptor.get("candidate_id"),
        "lane": descriptor.get("lane", "wns"),
        "lane_score": float(descriptor.get("lane_score", 0.0)),
        "targets": dict(sorted(intent.items())),
        "source_family": descriptor.get("family"),
        "source_is_fresh_B_generated": True,
    }


def initialize_state(pending, state, *, max_targets=12):
    """Predeclare two seeds and bounded B-generated fallbacks."""
    if state.get("schema"):
        if state.get("schema") != "general_reassign_native_repair_dispatch_v1":
            raise ValueError("native repair dispatch schema mismatch")
        return state
    candidates = []
    seen = set()
    for descriptor in pending:
        if descriptor.get("host_failure") or descriptor.get("explicit_ordinary_plan"):
            continue
        source = _source(descriptor)
        key = tuple(sorted(source["targets"].items()))
        if not key or len(key) > max_targets or key in seen:
            continue
        seen.add(key)
        candidates.append(source)
    if not candidates:
        raise ValueError("native repair has no bounded fresh-B seed")

    def choose(lane, excluded=()):
        excluded = {tuple(sorted(row["targets"].items())) for row in excluded}
        pool = [row for row in candidates
                if tuple(sorted(row["targets"].items())) not in excluded]
        if not pool:
            return None
        return min(pool, key=lambda row: (
            row["lane"] != lane, len(row["targets"]),
            -row["lane_score"], tuple(row["targets"])))

    seeds = []
    for lane in ("wns", "tns"):
        row = choose(lane, seeds)
        if row is None:
            row = choose(lane)
        seeds.append(deepcopy(row))
    seed_keys = {tuple(sorted(row["targets"].items())) for row in seeds}
    fallbacks = [deepcopy(row) for row in sorted(candidates, key=lambda row: (
        len(row["targets"]), row["lane"] != "tns", -row["lane_score"],
        tuple(row["targets"])))
        if tuple(sorted(row["targets"].items())) not in seed_keys][:FIXED_ATTEMPTS]
    binding = deepcopy(state.get("binding"))
    state.clear()
    state.update({
        "schema": "general_reassign_native_repair_dispatch_v1",
        "binding": binding,
        "fixed_attempts": FIXED_ATTEMPTS,
        "slot_order": [{"slot_index": index, "trajectory": index % TRAJECTORIES,
                        "phase_index": index // TRAJECTORIES,
                        "phase": PHASES[index // TRAJECTORIES]}
                       for index in range(FIXED_ATTEMPTS)],
        "seeds": seeds, "fallbacks": fallbacks,
        "bound_slots": [], "dispatched_ids": [], "descriptors": {},
        "dispatch_count": 0, "uses_routed_metrics": False,
    })
    return state


def _endpoint_pressure(baseline_endpoints, baseline_paths):
    pressure = defaultdict(float)
    for path in baseline_paths:
        endpoint = path.get("endpoint")
        slack = baseline_endpoints.get(endpoint)
        if slack is None or not _finite(slack):
            continue
        debt = max(0.0, -float(slack))
        for name in path.get("cells", ()):
            pressure[name] = max(pressure[name], debt)
    return pressure


def _failure_descriptor(intent, evidence, reason, *, retained=()):
    retained = sorted(set(retained))
    provenance = {
        **evidence,
        "electrical_intent": dict(sorted(intent.items())),
        "hard_retained_B_cells": retained,
        "capacity_donors": [],
        "fixed_B_reconstruction": True,
        "old_parent_donors_inherited": False,
        "ordinary_plan_identity": None,
        "same_invocation_routed_feedback": False,
    }
    value = {
        "family": "native_repair", "targets": dict(sorted(intent.items())),
        "lane": evidence.get("lane", "wns"), "lane_score": 0.0,
        "source": "current_invocation_native_early_response_and_fixed_B",
        "rationale": "charged bounded native-repair host failure",
        "native_repair_evidence": provenance,
        "host_failure": {"reason": reason, "consumes_attempt": True,
                         "bounded_failure_not_impossibility": True},
    }
    token = digest(value)
    return {**value, "candidate_id": "c_" + token[:20],
            "descriptor_digest": token}


def _certificate(targets, placement, result, limits):
    identity = plan_identity(targets, placement["placements"])
    return {
        "schema": "general_reassign_explicit_ordinary_plan_v1",
        "reference": "fixed_B", "identity": identity,
        "placements": deepcopy(placement["placements"]),
        "repair_steps": deepcopy(placement["repair_steps"]),
        "solver": {
            "family": "bounded_native_repair_joint_rows",
            "mode": result.get("mode"), "states": result.get("states", 0),
            "backtracks": result.get("backtracks", 0),
            "max_states": limits["state_cap_per_seed"],
            "max_cells": limits["max_targets"] + limits["max_collateral"],
            "same_tier_collateral_only": True,
            "cross_tier_donor_enumeration": False,
            "helper_hard_limits": bool(result.get("helper_hard_limits")),
            "rebuilt_after_each_electrical_edit": True,
        },
    }


def build_descriptor(data, intent, retained, evidence, *, eligible, protected,
                     suffixes, capacity_fraction, displacement_cap_um,
                     capacity_options, options, baseline_endpoints,
                     baseline_paths):
    """Recompute capacity and an explicit legal pose from fixed B."""
    intent = dict(sorted(intent.items()))
    retained = sorted(set(retained))
    if not intent:
        return _failure_descriptor(intent, evidence, "empty electrical intent",
                                   retained=retained)
    if set(intent) & set(retained):
        return _failure_descriptor(intent, evidence,
                                   "hard-retained B cell appears in electrical intent",
                                   retained=retained)
    if not set(intent) <= set(eligible) or set(intent) & set(protected):
        return _failure_descriptor(intent, evidence,
                                   "electrical intent violates eligible/protected scope",
                                   retained=retained)
    for name, master in intent.items():
        expected = paired_master(data["instances"][name]["master"], suffixes)
        if master != expected:
            return _failure_descriptor(intent, evidence,
                                       "electrical intent is not a fixed-B paired tier map",
                                       retained=retained)
    pressure = _endpoint_pressure(baseline_endpoints, baseline_paths)
    solver = CapacityCompensator(
        data, suffixes=suffixes, capacity=capacity_fraction,
        eligible=set(eligible) - set(retained), pressure=pressure,
        radius_um=displacement_cap_um or options.get("search_radius_um", 50),
        beam_width=int(capacity_options["beam_width"]),
        branch_width=int(capacity_options["branch_width"]),
        max_donors=int(capacity_options["max_donors"]))
    bundle = solver.propose(intent, excluded_donors=retained)
    if bundle["status"] == "bounded_search_exhausted":
        return _failure_descriptor(intent, evidence,
                                   "bounded fresh capacity compensation exhausted",
                                   retained=retained)
    if bundle.get("proposals"):
        chosen = bundle["proposals"][0]
        targets = dict(chosen["targets"])
        donors = list(chosen.get("donors", ()))
    else:
        targets, donors = dict(intent), []
    max_targets = int(options["max_targets"])
    if len(targets) > max_targets or set(targets) & set(retained):
        return _failure_descriptor(intent, evidence,
                                   "capacity result violates target or hard-retained bound",
                                   retained=retained)
    if not _capacity_ok(data, targets, suffixes, capacity_fraction):
        return _failure_descriptor(intent, evidence,
                                   "capacity result failed exact tier audit",
                                   retained=retained)
    if bool(options.get("defer_geometry_to_native_tier_dpl", False)):
        final_evidence = {
            **evidence,
            "electrical_intent": intent,
            "capacity_donors": sorted(donors),
            "hard_retained_B_cells": retained,
            "fixed_B_reconstruction": True,
            "old_parent_donors_inherited": False,
            "ordinary_plan_identity": None,
            "planned_ordinary_cells": None,
            "planned_collateral_cells": None,
            "defer_geometry_to_native_tier_dpl": True,
            "temporary_overlap_allowed_on_both_dies": True,
            "final_overlap_allowed": False,
            "same_invocation_routed_feedback": False,
        }
        value = {
            "family": "native_repair",
            "targets": dict(sorted(targets.items())),
            "lane": evidence.get("lane", "wns"),
            "lane_score": float(evidence.get("lane_score", 0.0)),
            "source": "current_invocation_response_and_fixed_B",
            "rationale": (
                "capacity-complete map legalized independently on both dies "
                "by native DPL before HBT repair"),
            "defer_geometry_to_native_tier_dpl": True,
            "native_repair_evidence": final_evidence,
        }
        token = digest(value)
        return {**value, "candidate_id": "c_" + token[:20],
                "descriptor_digest": token}
    limits = {
        "max_targets": max_targets,
        "max_collateral": int(options["max_collateral"]),
        "max_rows": int(options["max_rows"]),
        "max_slots": int(options["max_slots"]),
        "row_scan_cap": int(options["row_scan_cap"]),
        "state_cap_per_seed": int(options["state_cap_per_seed"]),
        "solutions_per_seed": int(options.get("solutions_per_seed", 1)),
        "helper_wall_seconds": float(options["helper_wall_seconds"]),
        "helper_cpu_seconds": int(options["helper_cpu_seconds"]),
        "helper_memory_mib": int(options["helper_memory_mib"]),
        "max_helper_io_bytes": int(options.get(
            "max_helper_io_bytes", 16 * 1024 * 1024)),
        "search_radius_um": float(options["search_radius_um"]),
    }
    result = plan_joint_rows(
        data, targets, eligible=set(eligible) - set(retained),
        protected=set(protected) | set(retained), suffixes=suffixes,
        displacement_cap_um=displacement_cap_um, limits=limits)
    if not result.get("plans"):
        bounded = {key: deepcopy(result.get(key)) for key in (
            "status", "states", "states_measured", "states_charged",
            "backtracks", "helper_hard_limits", "helper_attempts")
            if result.get(key) is not None}
        return _failure_descriptor(intent, {
            **evidence, "bounded_geometry_failure": bounded},
            "bounded explicit geometry unavailable: " + str(result.get("status")),
            retained=retained)
    placement = result["plans"][0]
    if len(placement["placements"]) > max_targets + limits["max_collateral"]:
        return _failure_descriptor(intent, evidence,
                                   "explicit geometry exceeds ordinary-cell bound",
                                   retained=retained)
    certificate = _certificate(targets, placement, result, limits)
    final_evidence = {**evidence,
        "electrical_intent": intent,
        "capacity_donors": sorted(donors),
        "hard_retained_B_cells": retained,
        "fixed_B_reconstruction": True,
        "old_parent_donors_inherited": False,
        "ordinary_plan_identity": certificate["identity"],
        "planned_ordinary_cells": len(placement["placements"]),
        "planned_collateral_cells": len(placement["ordinary_repair"]),
        "same_invocation_routed_feedback": False,
    }
    value = {
        "family": "native_repair", "targets": dict(sorted(targets.items())),
        "lane": evidence.get("lane", "wns"),
        "lane_score": float(evidence.get("lane_score", 0.0)),
        "source": "current_invocation_native_early_response_and_fixed_B",
        "rationale": "native-measured deletion/replacement rebuilt from fixed B",
        "explicit_ordinary_plan": certificate,
        "native_repair_evidence": final_evidence,
    }
    token = digest(value)
    return {**value, "candidate_id": "c_" + token[:20],
            "descriptor_digest": token}


def _used_signatures(records, state):
    descriptors = [record.get("descriptor", {}) for record in records]
    descriptors.extend(state.get("descriptors", {}).values())
    intents, targets, plans = set(), set(), set()
    for descriptor in descriptors:
        evidence = descriptor.get("native_repair_evidence", {})
        intent = evidence.get("electrical_intent") or _electrical_intent(descriptor)
        if intent:
            intents.add((tuple(sorted(intent.items())),
                         tuple(sorted(evidence.get("hard_retained_B_cells", ())))))
        target_key = tuple(sorted(descriptor.get("targets", {}).items()))
        if target_key and not descriptor.get("host_failure"):
            targets.add(target_key)
        identity = descriptor.get("explicit_ordinary_plan", {}).get("identity")
        if identity:
            plans.add(identity)
    return {"intents": intents, "targets": targets, "plans": plans}


def _fallback(state, used_intents, data, suffixes, *, excluded_sources=()):
    excluded_sources = set(excluded_sources)
    for source in state.get("fallbacks", ()):
        if source.get("source_candidate_id") in excluded_sources:
            continue
        intent = {name: paired_master(data["instances"][name]["master"], suffixes)
                  for name in source["targets"]}
        if (tuple(sorted(intent.items())), ()) not in used_intents:
            return intent, source
    return None, None


def _last_failed(records, trajectory):
    for record in reversed(records):
        evidence = record.get("descriptor", {}).get("native_repair_evidence", {})
        if evidence.get("trajectory") == trajectory:
            return record
    return None


def next_descriptor(pending, records, state, *, data, baseline_endpoints,
                    baseline_paths, observations, baseline_metrics,
                    eligible, protected, suffixes, capacity_fraction,
                    displacement_cap_um, capacity_options, options):
    """Bind the next fixed slot.  The caller persists state before native work."""
    initialize_state(pending, state, max_targets=int(options["max_targets"]))
    index = int(state.get("dispatch_count", 0))
    if index >= FIXED_ATTEMPTS:
        return None, {"reason": "fixed_schedule_exhausted"}
    slot = deepcopy(state["slot_order"][index])
    trajectory, phase = slot["trajectory"], slot["phase"]
    used = _used_signatures(records, state)
    action = phase
    parent = None
    retained = set()
    intent = {}
    source = None
    response = None
    paths = []

    if phase == "seed":
        source = state["seeds"][trajectory]
        intent = {name: paired_master(data["instances"][name]["master"], suffixes)
                  for name in source["targets"]}
    else:
        archive = pareto_archive(records, baseline_metrics, observations,
                                 trajectory, limit=4)
        if archive:
            parent = archive[0]
            descriptor = parent["descriptor"]
            parent_evidence = descriptor["native_repair_evidence"]
            intent = dict(parent_evidence.get("electrical_intent", {}))
            retained = set(parent_evidence.get("hard_retained_B_cells", ()))
            observation = observations[parent["candidate_id"]]
            response = complete_response(baseline_endpoints,
                                         observation["endpoints"])
            paths = observation["paths"]
            if phase == "deletion":
                removed = choose_deletion_block(intent, response, paths,
                                                max_cells=int(options["max_edit_cells"]))
                for name in removed:
                    intent.pop(name, None)
                retained.update(removed)
            elif phase == "replacement":
                added = choose_replacement_block(
                    data, eligible, intent, retained, response, paths, suffixes,
                    max_cells=int(options["max_edit_cells"]))
                for name in added:
                    intent[name] = paired_master(data["instances"][name]["master"], suffixes)
            else:
                added_debt = sum(row["added_debt_ns"] for row in response.values())
                removed = (choose_deletion_block(
                    intent, response, paths, max_cells=int(options["max_edit_cells"]))
                    if added_debt > 0 else [])
                if removed:
                    action = "repair_deletion"
                    for name in removed:
                        intent.pop(name, None)
                    retained.update(removed)
                else:
                    action = "repair_replacement"
                    added = choose_replacement_block(
                        data, eligible, intent, retained, response, paths, suffixes,
                        max_cells=int(options["max_edit_cells"]))
                    for name in added:
                        intent[name] = paired_master(
                            data["instances"][name]["master"], suffixes)
        else:
            failed = _last_failed(records, trajectory)
            if failed is not None:
                parent = failed
                descriptor = failed.get("descriptor", {})
                parent_evidence = descriptor.get("native_repair_evidence", {})
                intent = dict(parent_evidence.get("electrical_intent")
                              or _electrical_intent(descriptor))
                retained = set(parent_evidence.get("hard_retained_B_cells", ()))
                blocker = failed.get("failure_evidence", {}).get("blocking_target")
                if blocker not in intent:
                    blocker = next(iter(sorted(intent)), None)
                if blocker is not None:
                    intent.pop(blocker, None)
                    retained.add(blocker)
                    action = "failure_support_deletion"

    key = (tuple(sorted(intent.items())), tuple(sorted(retained)))
    unsupported = (not intent or key in used["intents"] or
                   (phase != "seed" and parent is not None and
                    key[0] == tuple(sorted(parent.get("descriptor", {}).get(
                        "native_repair_evidence", {}).get("electrical_intent", {}).items()))
                    and key[1] == tuple(sorted(parent.get("descriptor", {}).get(
                        "native_repair_evidence", {}).get(
                            "hard_retained_B_cells", ())))))
    if unsupported:
        intent, source = _fallback(state, used["intents"], data, suffixes)
        retained = set()
        action = "predeclared_B_fallback"

    evidence = {
        "schema": "general_reassign_native_repair_v1",
        **slot, "action": action,
        "lane": (source or {}).get("lane", "wns" if trajectory == 0 else "tns"),
        "lane_score": float((source or {}).get("lane_score", 0.0)),
        "seed_source_candidate_id": state["seeds"][trajectory]["source_candidate_id"],
        "fallback_source_candidate_id": ((source or {}).get("source_candidate_id")
                                          if action == "predeclared_B_fallback" else None),
        "parent_candidate_id": parent.get("candidate_id") if parent else None,
        "parent_geometry_identity_invalidated": (parent.get("descriptor", {}).get(
            "explicit_ordinary_plan", {}).get("identity") if parent else None),
        "complete_endpoint_join": response is not None,
        "current_M_path_count": len(paths),
        "missing_M_is_not_zero_debt": True,
        "native_measurement_required": True,
        "uses_routed_metrics": False,
    }
    if intent is None:
        descriptor = _failure_descriptor({}, evidence,
                                         "no unused predeclared B fallback")
    else:
        descriptor = build_descriptor(
            data, intent, retained, evidence, eligible=eligible,
            protected=protected, suffixes=suffixes,
            capacity_fraction=capacity_fraction,
            displacement_cap_um=displacement_cap_um,
            capacity_options=capacity_options, options=options,
            baseline_endpoints=baseline_endpoints,
            baseline_paths=baseline_paths)
    # Capacity donors and deterministic row planning can collapse distinct
    # intents onto an already bound physical candidate. Charge the current
    # fixed slot instead of running a second geometry search: each slot owns at
    # most one 4096-state grant and the complete arm stays within 32768 states.
    if (not descriptor.get("host_failure")
            and (tuple(sorted(descriptor.get("targets", {}).items()))
                 in used["targets"]
                 or descriptor.get("explicit_ordinary_plan", {}).get("identity")
                 in used["plans"])):
        action = "charged_physical_duplicate"
        descriptor = _failure_descriptor(
            intent or {}, {**evidence, "action": action,
                           "post_capacity_duplicate": True,
                           "slot_geometry_searches": 1},
            "capacity/geometry result duplicates a bound physical experiment",
            retained=retained)
    candidate_id = descriptor["candidate_id"]
    state["descriptors"][candidate_id] = deepcopy(descriptor)
    state["dispatched_ids"].append(candidate_id)
    state["bound_slots"].append({**slot, "candidate_id": candidate_id,
                                 "action": action,
                                 "host_failure": bool(descriptor.get("host_failure"))})
    state["dispatch_count"] = index + 1
    event = {"schema": "general_reassign_native_repair_dispatch_event_v1",
             **state["bound_slots"][-1], "uses_routed_metrics": False}
    return descriptor, event
