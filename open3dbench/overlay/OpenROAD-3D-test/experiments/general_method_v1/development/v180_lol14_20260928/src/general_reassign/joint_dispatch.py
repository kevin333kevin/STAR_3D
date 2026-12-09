"""Protect a bounded share of the joint arm from generic residual backlog."""
import math
from collections import Counter, defaultdict

from .search_policy import next_descriptor


def stage_lane_candidates(candidates, records):
    """Carry window exposure quotas into real attempts, including failures."""
    order = ('coverage', 'wns', 'weighted_stage')
    def lane(descriptor):
        value = descriptor.get('joint_partition_evidence', {}).get('window_selection_lane', 'coverage')
        return value if value in order else 'coverage'
    windows = defaultdict(set)
    attempted = Counter()
    for descriptor in candidates:
        evidence = descriptor.get('joint_partition_evidence', {})
        windows[lane(descriptor)].add(evidence.get('logical_component', descriptor['candidate_id']))
    for record in records:
        descriptor = record.get('descriptor', {})
        if descriptor.get('family') != 'joint_partition':
            continue
        evidence = descriptor.get('joint_partition_evidence', {})
        current = lane(descriptor)
        windows[current].add(evidence.get('logical_component', descriptor.get('candidate_id')))
        attempted[current] += 1
    available = {lane(d) for d in candidates}
    selected = min(available, key=lambda k: (attempted[k] / max(1, len(windows[k])), order.index(k)))
    return [d for d in candidates if lane(d) == selected]


def reserve_joint(pending, records, baseline, budget, minimum_fraction):
    if not 0 <= minimum_fraction <= 1:
        raise ValueError("invalid joint native budget fraction")
    attempted = sum(r.get("descriptor", {}).get("family") == "joint_partition" for r in records)
    minimum = math.ceil(budget * minimum_fraction)
    candidates = [d for d in pending if d.get("family") == "joint_partition"]
    if attempted >= minimum or not candidates:
        return None
    candidates = stage_lane_candidates(candidates, records)
    chosen = next_descriptor(candidates, records, baseline, reserve_initial_paired=False)
    pending.remove(chosen)
    return chosen
