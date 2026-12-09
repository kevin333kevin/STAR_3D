"""Input-derived policy budgets and physical deduplication before final routing.

Early metrics are ranked only against their own policy's same-stage B.
The portfolio never compares placement gains numerically with GRT gains.
"""
import math
from collections import defaultdict

from .inventory import is_hbt, tier
from .search_policy import choose_placement_portfolio, unique_complete


POLICIES = ("placement_mixed", "grt_joint_partition",
            "grt_paired_interaction", "grt_endpoint_coloring",
            "grt_native_repair")


def characterize(data, endpoint_slacks):
    debts = [-float(s) for s in endpoint_slacks.values() if s is not None and math.isfinite(float(s)) and float(s) < 0]
    total = sum(debts)
    effective = total * total / sum(d * d for d in debts) if debts else 0.0
    instances = data.get("instances", {})
    hbt_count = sum(is_hbt(i) for i in instances.values())
    degrees = [sum(p.get("io") == "INPUT" for p in net.get("pins", ()))
               for net in data.get("nets", {}).values() if net.get("sigtype") == "SIGNAL"]
    result = {
        "violating_endpoint_count": len(debts), "effective_debt_endpoints": effective,
        "largest_endpoint_debt_fraction": max(debts, default=0.0) / total if total else 0.0,
        "hbt_instance_fraction": hbt_count / max(1, len(instances)),
        "mean_signal_loads": sum(degrees) / max(1, len(degrees)),
        "multi_receiver_net_fraction": sum(d > 1 for d in degrees) / max(1, len(degrees)),
        "source": "current_invocation_B_inventory_and_complete_early_setup_endpoints",
    }
    if data.get("interconnect_model") == "taiwei_signal_nets":
        signal = [net for net in data.get("nets", {}).values() if net.get("sigtype") == "SIGNAL"]
        suffixes = {"bottom": "_bottom", "upper": "_upper"}
        crossing = 0
        for net in signal:
            sides = {tier(instances[p["name"]]["master"], suffixes) for p in net.get("pins", ())
                     if p["kind"] == "I" and p["name"] in instances}
            crossing += {"bottom", "upper"}.issubset(sides)
        result["cross_tier_signal_net_fraction"] = crossing / max(1, len(signal))
        result["crossing_feature_model"] = "cell_tier_signal_net_proxy_not_routed_HBT_via_count"
    return result


def policy_weights(features):
    crossing = features.get("cross_tier_signal_net_fraction", features["hbt_instance_fraction"])
    interaction = features["multi_receiver_net_fraction"]
    breadth = features["effective_debt_endpoints"] / (32.0 + features["effective_debt_endpoints"])
    return {
        "placement_mixed": 1.0,
        "grt_joint_partition": 1.0 + interaction + breadth,
        "grt_paired_interaction": 1.0 + 2.0 * crossing + breadth,
        "grt_endpoint_coloring": 1.0 + 2.0 * interaction + breadth,
        "grt_native_repair": 1.0 + breadth + crossing,
    }


def allocate_budget(total, weights, minimum=4):
    """Largest-remainder allocation, with one feedback-capable base per arm."""
    names = list(weights)
    if total < minimum * len(names) or not names:
        raise ValueError("budget cannot cover the configured policy minimums")
    if any(not math.isfinite(v) or v <= 0 for v in weights.values()):
        raise ValueError("policy weights must be positive finite numbers")
    remaining = total - minimum * len(names)
    denominator = sum(weights.values())
    exact = {name: remaining * weights[name] / denominator for name in names}
    assigned = {name: minimum + math.floor(exact[name]) for name in names}
    order = sorted(names, key=lambda name: (-(exact[name] - math.floor(exact[name])), names.index(name)))
    for name in order[:total - sum(assigned.values())]:
        assigned[name] += 1
    return assigned


def allocate_portfolio_budget(total, weights, *, paired_attempts=8,
                              endpoint_coloring_attempts=8,
                              native_repair_attempts=8, minimum=5):
    """Reserve all three fixed experiments and give the balance to placement."""
    paired = "grt_paired_interaction"
    load = "grt_endpoint_coloring"
    repair = "grt_native_repair"
    if (set((paired, load, repair)) - set(weights)
            or min(paired_attempts, endpoint_coloring_attempts,
                   native_repair_attempts) < 1):
        raise ValueError("paired, endpoint-coloring and native-repair reserves are required")
    placement = total - paired_attempts - endpoint_coloring_attempts - native_repair_attempts
    if placement < minimum:
        raise ValueError("portfolio budget cannot cover placement minimum")
    result = {
        "placement_mixed": placement,
        paired: paired_attempts,
        load: endpoint_coloring_attempts,
        repair: native_repair_attempts,
    }
    if sum(result.values()) != total:
        raise ValueError("portfolio budget accounting mismatch")
    return result


def select_distinct(policy_records, policy_baselines, weights, n, baseline_fingerprint=None, guaranteed_rounds=2,
                    response_profiles=None, response_beam_width=128):
    """Preserve each policy's TNS/WNS opportunities, then fill weighted slots.

    A physical solution consumes a single slot even if multiple arms discover
    it. A policy shortage does not create extra search or routing attempts.
    """
    if n < 1 or set(policy_records) != set(policy_baselines) or set(policy_records) != set(weights):
        raise ValueError("inconsistent policy inputs or final budget")
    queues = {}
    aliases = defaultdict(list)
    for policy, records in policy_records.items():
        for record in unique_complete(records, baseline_fingerprint):
            aliases[record["canonical_solution_fingerprint"]].append({"policy": policy, "candidate_id": record["candidate_id"]})
        count = len(unique_complete(records, baseline_fingerprint))
        queues[policy] = choose_placement_portfolio(records, policy_baselines[policy], count, baseline_fingerprint) if count else []
    chosen, seen = [], set()
    counts = dict.fromkeys(queues, 0)

    def take(policy):
        while queues[policy]:
            record = queues[policy].pop(0)
            physical = record["canonical_solution_fingerprint"]
            if physical in seen:
                continue
            seen.add(physical)
            chosen.append({"policy": policy, "candidate_id": record["candidate_id"],
                           "canonical_solution_fingerprint": physical, "record": record,
                           "same_solution_sources": aliases[physical]})
            counts[policy] += 1
            return True
        return False

    for _ in range(guaranteed_rounds):
        for policy in queues:
            if len(chosen) >= n:
                break
            take(policy)
    while len(chosen) < n:
        available = [name for name, queue in queues.items() if queue]
        if not available:
            break
        policy = min(available, key=lambda name: (counts[name] / weights[name], list(queues).index(name)))
        take(policy)
    legacy = {"selected": chosen, "n_requested": n, "n_selected": len(chosen),
            "shortage": n - len(chosen), "policy_counts": counts,
            "cross_stage_metric_comparison": False, "deduplicated_before_route": True}
    if response_profiles is None:
        return legacy
    from .response_portfolio import choose_response_or_legacy, select_response_distinct
    response = select_response_distinct(policy_records, policy_baselines, weights, response_profiles, n,
                                        baseline_fingerprint, response_beam_width)
    return choose_response_or_legacy(legacy, response, policy_baselines, response_profiles)
