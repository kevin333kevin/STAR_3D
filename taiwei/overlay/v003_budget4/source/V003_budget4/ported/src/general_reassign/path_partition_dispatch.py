"""Bounded native exploration of surviving path-partition maps."""
from collections import Counter
import math


def reserve_path_partitions(pending, records, budget, minimum_fraction):
    if not 0 <= minimum_fraction <= 1:
        raise ValueError('invalid path partition reservation')
    attempts = [r['descriptor'] for r in records
                if r.get('descriptor', {}).get('family') == 'path_partition']
    candidates = [d for d in pending if d.get('family') == 'path_partition']
    if len(attempts) >= math.ceil(budget * minimum_fraction) or not candidates:
        return None
    def representatives(desc):
        return {r['rank'] for r in desc['path_partition_evidence'].get('representative_coverage', ())}
    representative_attempts = Counter()
    for desc in attempts:
        representative_attempts.update(representatives(desc))
    available_representatives = {rank for d in candidates for rank in representatives(d)}
    if available_representatives:
        # Rank 0 is the worst surviving fresh-B representative. Failed native
        # attempts count; duplicate donor variants do not create extra weight.
        selected = min(available_representatives, key=lambda rank: (representative_attempts[rank], rank))
        candidates = [d for d in candidates if selected in representatives(d)]
    patterns, lengths, windows = Counter(), Counter(), Counter()
    for desc in attempts:
        e = desc['path_partition_evidence']
        patterns[e['pattern'], e['phase']] += 1
        lengths[e['segment_size']] += 1
        windows[tuple(e['segment_cells'])] += 1
    def priority(desc):
        e = desc['path_partition_evidence']
        return (patterns[e['pattern'], e['phase']], lengths[e['segment_size']],
                windows[tuple(e['segment_cells'])],
                -e['max_observed_ordinary_stage_exposure'], -desc.get('lane_score', 0),
                len(desc['targets']), desc['candidate_id'])
    chosen = min(candidates, key=priority)
    pending.remove(chosen)
    return chosen
