"""Select a fixed final portfolio with fresh endpoint-response diversity.

All timing values come from the current invocation's same-stage B/M early
measurements.  Scalar gains are ranked only inside their own policy.  Across
policies, selection compares endpoint identities and response signs, never
placement and GRT delay magnitudes.
"""
from __future__ import annotations

from collections import defaultdict
from itertools import product
import math

from .search_policy import measured_order, unique_complete


METRICS = ("setup_tns_ns", "setup_wns_ns")


def endpoint_profile(baseline, measured, critical_k=32, epsilon_ns=1e-12):
    """Return a bounded risk/response summary from complete endpoint tables."""
    if set(baseline) != set(measured):
        raise ValueError("B/M endpoint identities must be complete and equal")
    violating = sorted(((float(slack), endpoint) for endpoint, slack in baseline.items()
                        if math.isfinite(float(slack)) and float(slack) < 0.0))
    risk = [endpoint for _, endpoint in violating[:max(1, int(critical_k))]]
    response, positive = {}, set()
    unresolved_debt = total_risk_debt = added_debt = 0.0
    for endpoint in risk:
        b, m = float(baseline[endpoint]), float(measured[endpoint])
        delta = m - b
        response[endpoint] = max(-1.0, min(1.0, delta / max(abs(b), epsilon_ns)))
        total_risk_debt += -b
        if delta <= epsilon_ns:
            unresolved_debt += -b
        else:
            positive.add(endpoint)
    for endpoint in baseline:
        b, m = float(baseline[endpoint]), float(measured[endpoint])
        added_debt += max(0.0, max(-m, 0.0) - max(-b, 0.0))
    return {
        "risk_endpoints": risk,
        "risk_response": response,
        "positive_risk_endpoints": sorted(positive),
        "risk_unimproved_debt_fraction": (unresolved_debt / total_risk_debt) if total_risk_debt else 0.0,
        "added_debt_ns": added_debt,
        "critical_k": max(1, int(critical_k)),
        "epsilon_ns": float(epsilon_ns),
    }


def _nonregressing(record, baseline):
    return not measured_order(record, baseline)[0]


def _physical_rows(policy_records, baselines, profiles, baseline_fingerprint):
    aliases = defaultdict(list)
    rows = []
    for policy, records in policy_records.items():
        for record in unique_complete(records, baseline_fingerprint):
            physical = record["canonical_solution_fingerprint"]
            aliases[physical].append({"policy": policy, "candidate_id": record["candidate_id"]})
            profile = profiles.get(policy, {}).get(record["candidate_id"])
            if profile is None:
                raise ValueError(f"missing complete endpoint response for {policy}:{record['candidate_id']}")
            rows.append({"policy": policy, "candidate_id": record["candidate_id"], "record": record,
                         "physical": physical, "profile": profile,
                         "nonregressing": _nonregressing(record, baselines[policy])})
    return rows, aliases


def _leaders(rows, policies):
    result = {}
    for policy in policies:
        pool = [row for row in rows if row["policy"] == policy]
        nonreg = [row for row in pool if row["nonregressing"]]
        group = nonreg or pool
        leaders = []
        for metric in METRICS:
            if group:
                other = next(name for name in METRICS if name != metric)
                leader = min(group, key=lambda row: (-row["record"]["metrics"][metric],
                    -row["record"]["metrics"][other], row["candidate_id"]))
                if leader not in leaders:
                    leaders.append(leader)
        result[policy] = leaders
    return result


def _weights(rows):
    result = {}
    for row in rows:
        for rank, endpoint in enumerate(row["profile"]["risk_endpoints"], 1):
            result[endpoint] = max(result.get(endpoint, 0.0), 1.0 / rank)
    return result


def _coverage(rows, weights):
    endpoints = set().union(*(set(row["profile"]["positive_risk_endpoints"]) for row in rows)) if rows else set()
    return sum(weights.get(endpoint, 0.0) for endpoint in endpoints)


def _similarity(a, b, weights):
    if a["policy"] != b["policy"]:
        left, right = (set(a["profile"]["positive_risk_endpoints"]),
                       set(b["profile"]["positive_risk_endpoints"]))
        return len(left & right) / len(left | right) if left or right else 0.0
    av, bv = a["profile"]["risk_response"], b["profile"]["risk_response"]
    endpoints = set(av) | set(bv)
    dot = sum(weights.get(e, 0.0) * av.get(e, 0.0) * bv.get(e, 0.0) for e in endpoints)
    an = math.sqrt(sum(weights.get(e, 0.0) * av.get(e, 0.0) ** 2 for e in endpoints))
    bn = math.sqrt(sum(weights.get(e, 0.0) * bv.get(e, 0.0) ** 2 for e in endpoints))
    return max(0.0, dot / (an * bn)) if an and bn else 0.0


def _max_similarity(row, chosen, weights):
    return max((_similarity(row, other, weights) for other in chosen), default=0.0)


def _rank(values, value):
    ordered = sorted(set(values))
    return ordered.index(value) / max(1, len(ordered) - 1)


def select_response_distinct(policy_records, baselines, weights, profiles, n,
                             baseline_fingerprint=None, beam_width=128):
    """One opportunity per arm, then a bounded portfolio-level diversity beam."""
    policies = list(policy_records)
    rows, aliases = _physical_rows(policy_records, baselines, profiles, baseline_fingerprint)
    endpoint_weights = _weights(rows)
    policy_risks = {policy: [row["profile"]["risk_unimproved_debt_fraction"]
                             for row in rows if row["policy"] == policy]
                    for policy in policies}
    policy_added_debts = {policy: [row["profile"]["added_debt_ns"]
                                   for row in rows if row["policy"] == policy]
                          for policy in policies}
    leaders = _leaders(rows, policies)
    active = [policy for policy in policies if leaders[policy]]
    combinations = []
    for combo in product(*(leaders[policy] for policy in active)) if active else [()]:
        unique = []
        seen = set()
        for row in combo:
            if row["physical"] not in seen:
                seen.add(row["physical"])
                unique.append(row)
        combinations.append(unique)

    def portfolio_key(state):
        similarities = [_similarity(a, b, endpoint_weights)
                        for index, a in enumerate(state) for b in state[index + 1:]]
        counts = {policy: sum(row["policy"] == policy for row in state) for policy in policies}
        return (sum(not row["nonregressing"] for row in state),
                sum(_rank(policy_risks[row["policy"]], row["profile"]["risk_unimproved_debt_fraction"]) > 0.5
                    for row in state),
                sum(not row["profile"]["positive_risk_endpoints"] for row in state),
                -_coverage(state, endpoint_weights), max(similarities, default=0.0),
                sum(similarities) / max(1, len(similarities)),
                sum(row["profile"]["risk_unimproved_debt_fraction"] for row in state) / max(1, len(state)),
                sum(_rank(policy_added_debts[row["policy"]], row["profile"]["added_debt_ns"])
                    for row in state) / max(1, len(state)),
                max((counts[policy] / weights[policy] for policy in policies), default=0.0),
                tuple(sorted((row["policy"], row["candidate_id"]) for row in state)))

    max_initial = max((len(state) for state in combinations), default=0)
    initial = [state for state in combinations if len(state) == max_initial] or [[]]
    distinct_initial = {}
    for state in initial:
        key = frozenset(row["physical"] for row in state)
        if key not in distinct_initial or portfolio_key(state) < portfolio_key(distinct_initial[key]):
            distinct_initial[key] = state
    beam = sorted(distinct_initial.values(), key=portfolio_key)[:max(1, int(beam_width))]
    target = min(n, len({row["physical"] for row in rows}))
    while beam and len(beam[0]) < target:
        expanded = {}
        for state in beam:
            seen = {row["physical"] for row in state}
            for row in rows:
                if row["physical"] in seen:
                    continue
                candidate = state + [row]
                key = frozenset(item["physical"] for item in candidate)
                if key not in expanded or portfolio_key(candidate) < portfolio_key(expanded[key]):
                    expanded[key] = candidate
        if not expanded:
            break
        beam = sorted(expanded.values(), key=portfolio_key)[:max(1, int(beam_width))]
    chosen = min(beam, key=portfolio_key) if beam else []
    counts = {policy: sum(row["policy"] == policy for row in chosen) for policy in policies}

    selected = [{"policy": row["policy"], "candidate_id": row["candidate_id"],
                 "canonical_solution_fingerprint": row["physical"], "record": row["record"],
                 "same_solution_sources": aliases[row["physical"]],
                 "response_selection": row["profile"]} for row in chosen]
    sample = next((profile for values in profiles.values() for profile in values.values()), None)
    return {"selected": selected, "n_requested": n, "n_selected": len(selected),
            "shortage": n - len(selected), "policy_counts": counts,
            "cross_stage_metric_comparison": False, "deduplicated_before_route": True,
            "response_diversity": True, "critical_endpoint_k": sample["critical_k"] if sample else None,
            "first_round_opportunity_per_active_policy": True,
            "fixed_final_budget": True, "response_portfolio_beam_width": int(beam_width)}


def choose_response_or_legacy(legacy, response, baselines, profiles):
    """Choose an early-only ablation without forcing diversity on a clean pool."""
    all_rows = [{"policy": policy, "profile": profile}
                for policy, values in profiles.items() for profile in values.values()]
    endpoint_weights = _weights(all_rows)
    policy_added_debts = {policy: [profile["added_debt_ns"] for profile in values.values()]
                          for policy, values in profiles.items()}

    def summary(selection):
        rows = selection["selected"]
        wrapped = [{"policy": row["policy"],
                    "profile": profiles[row["policy"]][row["candidate_id"]]} for row in rows]
        similarities = [_similarity(a, b, endpoint_weights)
                        for index, a in enumerate(wrapped) for b in wrapped[index + 1:]]
        raw_debt_by_policy = {policy: sum(row["profile"]["added_debt_ns"] for row in wrapped
                                          if row["policy"] == policy)
                              for policy in profiles}
        return {"nonregressing_count": sum(_nonregressing(row["record"], baselines[row["policy"]]) for row in rows),
                "critical_positive_response_weight": _coverage(wrapped, endpoint_weights),
                "maximum_pairwise_response_similarity": max(similarities, default=0.0),
                "mean_pairwise_response_similarity": sum(similarities) / max(1, len(similarities)),
                "mean_unimproved_risk_debt_fraction": sum(
                    row["profile"]["risk_unimproved_debt_fraction"] for row in wrapped) / max(1, len(wrapped)),
                "mean_within_policy_added_debt_percentile": sum(
                    _rank(policy_added_debts[row["policy"]], row["profile"]["added_debt_ns"])
                    for row in wrapped) / max(1, len(wrapped)),
                "added_debt_ns_by_policy": raw_debt_by_policy}

    old, new = summary(legacy), summary(response)
    if new["nonregressing_count"] != old["nonregressing_count"]:
        selected, reason = ((response, "more_same_stage_setup_nondegrading_candidates")
                            if new["nonregressing_count"] > old["nonregressing_count"]
                            else (legacy, "legacy_has_more_same_stage_setup_nondegrading_candidates"))
    elif new["critical_positive_response_weight"] > old["critical_positive_response_weight"]:
        selected, reason = response, "strictly_more_fresh_critical_positive_response_coverage"
    elif (new["mean_pairwise_response_similarity"] < old["mean_pairwise_response_similarity"]
          and new["mean_unimproved_risk_debt_fraction"] <= old["mean_unimproved_risk_debt_fraction"]
          and new["mean_within_policy_added_debt_percentile"]
              <= old["mean_within_policy_added_debt_percentile"]):
        selected, reason = response, "diversity_improves_without_fresh_risk_or_debt_regression"
    else:
        selected, reason = legacy, "preserve_balanced_selector_when_diversity_tradeoff_is_not_dominant"
    result = {**selected, "response_diversity_considered": True,
              "selected_strategy": "response_diversity" if selected is response else "legacy_balanced",
              "selection_reason": reason, "structural_ablation": {"legacy": old, "response": new}}
    result["selected"] = [{**row, "response_selection": profiles[row["policy"]][row["candidate_id"]]}
                          for row in selected["selected"]]
    return result
