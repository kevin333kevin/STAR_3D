"""Bounded same-invocation unions of measured GRT response blocks.

The module never reads routed timing.  Parent responses must share one exact
fresh-GRT B endpoint vector.  Additive endpoint response is only a proposal
ranking surrogate; every selected union is rebuilt from fixed B and measured
by the normal native search flow before it can enter the frozen final pool.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from itertools import combinations
import math

import numpy as np

from .common import digest
from .native_repair import build_descriptor


METRICS = ("setup_tns_ns", "setup_wns_ns")
# Fixed scale ladder: large designs receive native trials that combine several
# spatially and electrically independent response blocks.  The complete
# design-agnostic registry is frozen before its first native measurement.
SLOTS = ((3, "tns"), (3, "wns"), (4, "tns"), (4, "wns"),
         (6, "tns"), (6, "wns"), (8, "tns"), (8, "wns"))


def _finite(value):
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def electrical_intent(descriptor):
    """Return only the fixed-B electrical tier changes, excluding donors."""
    evidence = descriptor.get("native_repair_evidence", {})
    if isinstance(evidence.get("electrical_intent"), dict):
        return dict(evidence["electrical_intent"])
    evidence = descriptor.get("response_union_evidence", {}).get(
        "builder_evidence", {})
    if isinstance(evidence.get("electrical_intent"), dict):
        return dict(evidence["electrical_intent"])
    donors = set(descriptor.get("capacity_compensation", {}).get("donors", ()))
    donors.update(descriptor.get("native_repair_evidence", {}).get(
        "capacity_donors", ()))
    donors.update(descriptor.get("paired_interaction_evidence", {}).get(
        "capacity_donors", ()))
    return {name: master for name, master in descriptor.get("targets", {}).items()
            if name not in donors}


def _scalar_gain(measured, baseline, metric):
    b, m = float(baseline[metric]), float(measured[metric])
    if b < 0:
        return (m - b) / abs(b) * 100.0
    # A closed baseline has no meaningful percentage denominator.  It can
    # remain nondegrading, but cannot supply a percentage-winning parent.
    return 0.0 if m >= b else float("-inf")


def _lineage(descriptor):
    result = {descriptor.get("candidate_id")}
    for row in descriptor.get("proposal_lineage", ()):
        if isinstance(row, dict) and row.get("candidate_id"):
            result.add(row["candidate_id"])
    for evidence_name in ("paired_interaction_evidence", "native_repair_evidence"):
        evidence = descriptor.get(evidence_name, {})
        for key in ("parent_candidate_id", "base_parent_candidate_id",
                    "added_parent_candidate_id", "seed_source_candidate_id",
                    "fallback_source_candidate_id"):
            if evidence.get(key):
                result.add(evidence[key])
    return result - {None}


def _component_tokens(value, result=None):
    """Collect explicit topology identities without guessing from names."""
    result = set() if result is None else result
    if isinstance(value, (list, tuple, set)):
        for item in value:
            _component_tokens(item, result)
        return result
    if not isinstance(value, dict):
        return result
    for key, item in value.items():
        if key in {"logical_component", "component_id"}:
            if isinstance(item, (str, int)):
                result.add(("component", str(item)))
        elif key == "physical_net":
            if isinstance(item, (str, int)):
                result.add(("net", str(item)))
        elif key in {"logical_components", "component_ids"}:
            if isinstance(item, (list, tuple, set)):
                result.update(("component", str(token)) for token in item)
        elif key == "physical_nets":
            if isinstance(item, (list, tuple, set)):
                result.update(("net", str(token)) for token in item)
        if isinstance(item, (dict, list, tuple, set)):
            _component_tokens(item, result)
    return result


def _incident_components(data):
    """Map each instance to native net/HBT-connected-component identities."""
    if not data:
        return {}
    parents = {}

    def find(value):
        parents.setdefault(value, value)
        while parents[value] != value:
            parents[value] = parents[parents[value]]
            value = parents[value]
        return value

    def union(left, right):
        left, right = find(left), find(right)
        if left != right:
            parents[max(left, right)] = min(left, right)

    for pins in data.get("hbt_pins", {}).values():
        nets = sorted({row.get("net") for row in pins.values()
                       if isinstance(row, dict) and row.get("net")})
        for net in nets:
            find(net)
        for net in nets[1:]:
            union(nets[0], net)
    cells = defaultdict(set)
    for net_name, net in data.get("nets", {}).items():
        component = find(net_name)
        for pin in net.get("pins", ()):
            if pin.get("kind") == "I" and pin.get("name"):
                cells[pin["name"]].add(("incident_component", component))
    return cells


def _parent_row(parent, baseline_metrics, baseline_keys, baseline_vector,
                endpoint_cap, incident_components, options):
    descriptor = parent["descriptor"]
    metrics = parent["metrics"]
    endpoints = parent["endpoints"]
    if (len(endpoints) > endpoint_cap or set(endpoints) != set(baseline_keys)
            or any(not _finite(metrics.get(metric)) for metric in METRICS)):
        return None
    vector = np.asarray([float(endpoints[key]) for key in baseline_keys],
                        dtype=np.float64)
    if not np.isfinite(vector).all():
        return None
    gains = {metric: _scalar_gain(metrics, baseline_metrics, metric)
             for metric in METRICS}
    winner, loser = max(gains.values()), min(gains.values())
    max_loss = float(options.get("max_parent_regression_percent", 0.0))
    win_loss_ratio = float(options.get("min_parent_win_loss_ratio", 2.0))
    if (winner <= 0.0 or loser < -max_loss - 1e-10
            or (loser < -1e-10 and winner < -loser * win_loss_ratio)):
        return None
    intent = electrical_intent(descriptor)
    if not intent:
        return None
    targets = set(descriptor.get("targets", {}))
    placements = set(descriptor.get("explicit_ordinary_plan", {}).get(
        "placements", {}))
    placements.update(parent.get("ordinary_footprint", ()))
    placements.update(parent.get("hbt_footprint", ()))
    retained = set(descriptor.get("native_repair_evidence", {}).get(
        "hard_retained_B_cells", ()))
    paired = descriptor.get("paired_interaction_evidence", {})
    retained.update(paired.get("disabled_block_cells", ()))
    retained.update(paired.get("retained_context_cells", ()))
    physical = (parent.get("canonical_solution_fingerprint")
                or descriptor.get("explicit_ordinary_plan", {}).get("identity")
                or digest((sorted(descriptor.get("targets", {}).items()),
                           sorted(placements))))
    added = float(np.maximum(
        np.maximum(-vector, 0.0) - np.maximum(-baseline_vector, 0.0),
        0.0).sum())
    components = _component_tokens(descriptor)
    for name in targets | placements | set(intent):
        components.update(incident_components.get(name, ()))
    return {
        "candidate_id": parent["candidate_id"],
        "policy": parent["policy"],
        "descriptor": descriptor,
        "physical": physical,
        "intent": intent,
        "footprint": targets | placements,
        "retained": retained,
        "lineage": _lineage(descriptor),
        "components": components,
        "delta": vector - baseline_vector,
        "endpoint_sha256": digest([(key, float(endpoints[key]))
                                    for key in baseline_keys]),
        "gains": gains,
        "added_debt_ns": added,
        "positive_endpoint_keys": frozenset(
            baseline_keys[index] for index in np.flatnonzero(vector > baseline_vector)),
        "damaged_endpoint_keys": frozenset(
            baseline_keys[index] for index in np.flatnonzero(vector < baseline_vector)),
    }


def _compatible(left, right):
    if left["physical"] == right["physical"]:
        return False
    if set(left["intent"]) & set(right["intent"]):
        return False
    if left["footprint"] & right["footprint"]:
        return False
    if left["footprint"] & right["retained"]:
        return False
    if right["footprint"] & left["retained"]:
        return False
    if left["lineage"] & right["lineage"]:
        return False
    if left["components"] & right["components"]:
        return False
    return True


def _deduplicate_and_bound(rows, max_parents):
    """Reserve bounded slots for complementary TNS and WNS tradeoffs."""
    if max_parents < 1:
        raise ValueError("response-union max_parents must be positive")
    by_physical = {}
    for row in rows:
        key = row["physical"]
        rank = (-max(row["gains"].values()), row["added_debt_ns"],
                len(row["footprint"]), -min(row["gains"].values()),
                row["candidate_id"])
        if key not in by_physical or rank < by_physical[key][0]:
            by_physical[key] = (rank, row)
    groups = {"strict": [], "tns_tradeoff": [], "wns_tradeoff": []}
    for _, row in by_physical.values():
        tns, wns = row["gains"]["setup_tns_ns"], row["gains"]["setup_wns_ns"]
        kind = ("tns_tradeoff" if wns < -1e-10 else
                "wns_tradeoff" if tns < -1e-10 else "strict")
        groups[kind].append(row)

    def score(row, seen_endpoints):
        gains = row["gains"]
        return (-max(gains.values()),
                -len(row["positive_endpoint_keys"] - seen_endpoints),
                row["added_debt_ns"], len(row["footprint"]),
                -min(gains.values()), row["policy"], row["candidate_id"])

    selected, selected_ids, seen_endpoints = [], set(), set()
    policy_counts = defaultdict(int)

    def take(kind, limit, repair_keys=frozenset()):
        for _ in range(limit):
            available = [row for row in groups[kind]
                         if row["physical"] not in selected_ids]
            if not available:
                break
            least_used = min(policy_counts[row["policy"]] for row in available)
            available = [row for row in available
                         if policy_counts[row["policy"]] == least_used]
            # Source rotation and complete endpoint response diversity prevent
            # a near-duplicate cluster from consuming the bounded parent pool.
            row = min(available, key=lambda item: (
                -len(item["positive_endpoint_keys"] & repair_keys),
                score(item, seen_endpoints)))
            selected.append(row)
            selected_ids.add(row["physical"])
            seen_endpoints.update(row["positive_endpoint_keys"])
            policy_counts[row["policy"]] += 1

    strict_quota = (max_parents + 1) // 2
    tns_quota = (max_parents - strict_quota) // 2
    wns_quota = max_parents - strict_quota - tns_quota
    take("tns_tradeoff", tns_quota)
    take("wns_tradeoff", wns_quota)
    repair_keys = frozenset().union(*(
        row["damaged_endpoint_keys"] for row in selected))
    take("strict", strict_quota, repair_keys)
    while len(selected) < max_parents:
        available = [row for group in groups.values() for row in group
                     if row["physical"] not in selected_ids]
        if not available:
            break
        row = min(available, key=lambda item: score(item, seen_endpoints))
        selected.append(row)
        selected_ids.add(row["physical"])
        seen_endpoints.update(row["positive_endpoint_keys"])
        policy_counts[row["policy"]] += 1
    return selected


def analyze_response_unions(baseline_endpoints, baseline_metrics, parents,
                            options, data=None):
    """Enumerate a bounded compatible set and return immutable slot specs."""
    endpoint_cap = int(options.get("max_endpoint_keys", 250000))
    if not baseline_endpoints or len(baseline_endpoints) > endpoint_cap:
        raise ValueError("response-union baseline endpoint bound exceeded")
    if any(not _finite(baseline_metrics.get(metric)) for metric in METRICS):
        raise ValueError("response-union baseline metrics are incomplete")
    baseline_keys = sorted(baseline_endpoints)
    baseline_vector = np.asarray(
        [float(baseline_endpoints[key]) for key in baseline_keys],
        dtype=np.float64)
    if not np.isfinite(baseline_vector).all():
        raise ValueError("response-union baseline endpoint vector is non-finite")
    rows = []
    rejected = 0
    incident_components = _incident_components(data)
    for parent in parents:
        row = _parent_row(parent, baseline_metrics, baseline_keys,
                          baseline_vector, endpoint_cap, incident_components,
                          options)
        if row is None:
            rejected += 1
        else:
            rows.append(row)
    rows = _deduplicate_and_bound(rows, int(options.get("max_parents", 16)))
    state_cap = int(options.get("subset_state_cap", 16384))
    baseline_tns = float(np.minimum(baseline_vector, 0.0).sum())
    baseline_wns = float(min(baseline_vector.min(), 0.0))
    if baseline_tns >= 0.0 or baseline_wns >= 0.0:
        raise ValueError("response-union requires violating fresh-GRT B")
    requested_arities = sorted(set(arity for arity, _ in SLOTS))
    enumerated = 0
    by_arity = {arity: [] for arity in requested_arities}
    for arity in requested_arities:
        for indexes in combinations(range(len(rows)), arity):
            if enumerated >= state_cap:
                break
            enumerated += 1
            chosen = [rows[index] for index in indexes]
            if any(not _compatible(left, right)
                   for position, left in enumerate(chosen)
                   for right in chosen[:position]):
                continue
            target_count = len(set().union(*(set(row["intent"]) for row in chosen)))
            if target_count > int(options.get("max_targets", 40)):
                continue
            predicted = baseline_vector + sum(
                (row["delta"] for row in chosen), np.zeros_like(baseline_vector))
            tns = float(np.minimum(predicted, 0.0).sum())
            wns = float(min(predicted.min(), 0.0))
            gains = {
                "tns": (tns - baseline_tns) / abs(baseline_tns) * 100.0,
                "wns": (wns - baseline_wns) / abs(baseline_wns) * 100.0,
            }
            if min(gains.values()) < -1e-10:
                continue
            added = float(np.maximum(
                np.maximum(-predicted, 0.0)
                - np.maximum(-baseline_vector, 0.0), 0.0).sum())
            by_arity[arity].append({
                "arity": arity,
                "parent_ids": [row["candidate_id"] for row in chosen],
                "parent_policies": [row["policy"] for row in chosen],
                "parent_physical_fingerprints": [row["physical"] for row in chosen],
                "parent_endpoint_sha256": [row["endpoint_sha256"] for row in chosen],
                "intent": dict(sorted((name, master) for row in chosen
                                      for name, master in row["intent"].items())),
                "retained": sorted(set().union(*(row["retained"] for row in chosen))),
                "predicted_gain_percent": gains,
                "predicted_added_endpoint_debt_ns": added,
                "contains_tradeoff_parent": any(
                    min(row["gains"].values()) < -1e-10 for row in chosen),
                "prediction_is_unvalidated_additive_surrogate": True,
            })
    gate_arity = int(options.get("gate_min_arity", 3))
    gate_gain = float(options.get("gate_min_predicted_gain_percent", 5.0))
    gate_candidates = [item for arity, items in by_arity.items()
                       if arity >= gate_arity for item in items]
    best_gate_gain = max((max(item["predicted_gain_percent"].values())
                          for item in gate_candidates), default=float("-inf"))
    recovery_gate = float(options.get(
        "tradeoff_recovery_min_predicted_gain_percent", 1.0))
    strict_singleton_frontier = {
        lane: max((row["gains"]["setup_" + lane + "_ns"]
                   for row in rows if min(row["gains"].values()) >= -1e-10),
                  default=float("-inf"))
        for lane in ("tns", "wns")}
    strict_arity_frontier = {
        arity: {lane: max((item["predicted_gain_percent"][lane]
                           for item in items
                           if not item["contains_tradeoff_parent"]),
                          default=strict_singleton_frontier[lane])
                for lane in ("tns", "wns")}
        for arity, items in by_arity.items()}
    recovery_candidates = [item for item in gate_candidates
                           if item["contains_tradeoff_parent"]
                           and min(item["predicted_gain_percent"].values()) > 0.0
                           and any(item["predicted_gain_percent"][lane]
                                   >= recovery_gate
                                   and math.isfinite(strict_arity_frontier[
                                       item["arity"]][lane])
                                   and item["predicted_gain_percent"][lane]
                                   > strict_arity_frontier[item["arity"]][lane] + 1e-10
                                   for lane in ("tns", "wns"))]
    recovery_ids = {id(item) for item in recovery_candidates}
    use_recovery_priority = bool(recovery_candidates and best_gate_gain < gate_gain)
    admissible = bool((gate_candidates and best_gate_gain >= gate_gain)
                      or recovery_candidates)
    selected_signatures = set()
    slots = []
    for slot_index, (arity, lane) in enumerate(SLOTS):
        candidates = sorted(by_arity[arity], key=lambda item: (
            -int(use_recovery_priority and id(item) in recovery_ids),
            -item["predicted_gain_percent"][lane],
            -item["predicted_gain_percent"]["wns" if lane == "tns" else "tns"],
            item["predicted_added_endpoint_debt_ns"],
            tuple(item["parent_ids"])))
        selected = next((item for item in candidates
                         if tuple(item["parent_ids"]) not in selected_signatures), None)
        if selected is None:
            slots.append({"slot_index": slot_index, "arity": arity,
                          "lane": lane, "available": False,
                          "failure_reason": "no distinct compatible aggregate-nondegrading subset"})
        else:
            selected_signatures.add(tuple(selected["parent_ids"]))
            slots.append({"slot_index": slot_index, "lane": lane,
                          "available": True, **deepcopy(selected)})
    diagnostics = {
        "schema": "same_invocation_grt_response_union_analysis_v1",
        "uses_design_name": False,
        "uses_routed_metrics": False,
        "cross_stage_comparison": False,
        "baseline_endpoint_sha256": digest([(key, float(baseline_endpoints[key]))
                                             for key in baseline_keys]),
        "input_parent_count": len(parents),
        "rejected_parent_count": rejected,
        "bounded_distinct_positive_parent_count": len(rows),
        "bounded_parent_response_classes": {
            "strict": sum(min(row["gains"].values()) >= -1e-10
                          for row in rows),
            "tns_tradeoff": sum(row["gains"]["setup_wns_ns"] < -1e-10
                                for row in rows),
            "wns_tradeoff": sum(row["gains"]["setup_tns_ns"] < -1e-10
                                for row in rows)},
        "subset_states_considered": enumerated,
        "subset_state_cap": state_cap,
        "compatible_nondegrading_counts": {str(key): len(value)
                                             for key, value in by_arity.items()},
        "gate_min_arity": gate_arity,
        "gate_min_predicted_gain_percent": gate_gain,
        "tradeoff_recovery_min_predicted_gain_percent": recovery_gate,
        "tradeoff_recovery_candidate_count": len(recovery_candidates),
        "tradeoff_recovery_gate_used": use_recovery_priority,
        "best_gate_predicted_gain_percent": (best_gate_gain
            if math.isfinite(best_gate_gain) else None),
        "response_union_admissible": admissible,
        "prediction_is_candidate_generation_surrogate_only": True,
        "complete_native_union_measurement_required": True,
        "slots": slots,
    }
    return slots, diagnostics


def materialize_registry(slots, diagnostics, *, data, eligible, protected,
                         suffixes, capacity_fraction, displacement_cap_um,
                         capacity_options, options, baseline_endpoints,
                         baseline_paths, binding):
    """Rebuild all eight union slots from fixed B before any native call."""
    descriptors = []
    for slot in slots:
        evidence = {
            "schema": "same_invocation_grt_response_union_v1",
            "slot_index": slot["slot_index"],
            "arity": slot["arity"],
            "lane": slot["lane"],
            "parent_candidate_ids": slot.get("parent_ids", []),
            "parent_policies": slot.get("parent_policies", []),
            "parent_physical_fingerprints": slot.get(
                "parent_physical_fingerprints", []),
            "parent_endpoint_sha256": slot.get("parent_endpoint_sha256", []),
            "predicted_gain_percent": slot.get("predicted_gain_percent"),
            "predicted_added_endpoint_debt_ns": slot.get(
                "predicted_added_endpoint_debt_ns"),
            "prediction_is_unvalidated_additive_surrogate": True,
            "complete_native_union_measurement_required": True,
            "uses_routed_metrics": False,
            "same_invocation_precursors_only": True,
            "binding": deepcopy(binding),
        }
        intent = slot.get("intent", {}) if slot.get("available") else {}
        descriptor = build_descriptor(
            data, intent, slot.get("retained", ()), evidence,
            eligible=eligible, protected=protected, suffixes=suffixes,
            capacity_fraction=capacity_fraction,
            displacement_cap_um=displacement_cap_um,
            capacity_options=capacity_options, options=options,
            baseline_endpoints=baseline_endpoints,
            baseline_paths=baseline_paths)
        builder_evidence = descriptor.pop("native_repair_evidence", {})
        union_evidence = {**evidence, "builder_evidence": builder_evidence,
                          "analysis_baseline_endpoint_sha256": diagnostics[
                              "baseline_endpoint_sha256"]}
        descriptor.update({
            "family": "response_union",
            "lane": slot["lane"],
            "lane_score": float((slot.get("predicted_gain_percent") or {}).get(
                slot["lane"], 0.0)),
            "source": "same_invocation_complete_grt_responses_and_fixed_B",
            "rationale": "bounded compatible response blocks rebuilt jointly from fixed B",
            "response_union_evidence": union_evidence,
        })
        if not slot.get("available"):
            descriptor["host_failure"] = {
                "reason": slot["failure_reason"], "consumes_attempt": True,
                "bounded_failure_not_impossibility": True}
        payload = {key: value for key, value in descriptor.items()
                   if key not in {"candidate_id", "descriptor_digest"}}
        token = digest(payload)
        descriptor["candidate_id"] = "c_" + token[:20]
        descriptor["descriptor_digest"] = token
        descriptors.append(descriptor)
    return {
        "schema": "same_invocation_grt_response_union_registry_v1",
        "binding": deepcopy(binding),
        "fixed_attempts": len(SLOTS),
        "descriptors": descriptors,
        "dispatched_ids": [],
        "dispatch_count": 0,
        "uses_routed_metrics": False,
        "analysis": deepcopy(diagnostics),
    }
