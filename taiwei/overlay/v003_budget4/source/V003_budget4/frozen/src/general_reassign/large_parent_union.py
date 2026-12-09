"""Bounded union admission; no timing predictions, candidate IDs or file I/O."""

MAX_ADDED_TARGETS = 16
MAX_TOTAL_TARGETS = 272


def novel_partners(parent, parents, residual_segments, *, eligible, seen,
                   small_limit=16, beam=8):
    """Keep leader ordering; count only valid novel residuals toward beam*4.

    The caller adds emitted maps to shared `seen` before requesting the next
    item. All input residuals remain bounded by the existing report/beam caps.
    """
    primary = set(parent['descriptor']['targets'])
    large = len(primary) > small_limit
    residual_count = 0
    partners = ((False, r['descriptor']) for r in parents)
    residual = ((True, s) for s in residual_segments
                if s.get('path_evidence', {}).get('observation_candidate_id')
                in (None, parent['candidate_id']))
    from itertools import chain
    for is_residual, partner in chain(partners, residual):
        if is_residual and residual_count >= beam * 4:
            break
        names = primary | set(partner['targets'])
        key = tuple(sorted(names))
        if names == primary or key in seen or not names <= eligible:
            continue
        if large:
            if len(names - primary) > MAX_ADDED_TARGETS or len(names) > MAX_TOTAL_TARGETS:
                continue
        elif len(names) > small_limit:
            continue
        if is_residual:
            residual_count += 1
        limits = ({'parent_candidate_id': parent['candidate_id'],
                   'parent_targets': dict(parent['descriptor']['targets']),
                   'max_added_targets': MAX_ADDED_TARGETS,
                   'max_total_targets': MAX_TOTAL_TARGETS} if large else None)
        yield partner, names, limits


def capacity_limit_failure(seed, targets):
    """Check the COMPLETE donor-expanded map before materialization/admission.

    Extra donors consume the same 16-new-target allowance and the 272 total.
    Small-union capacity handling remains the existing implementation.
    """
    limits = seed.get('path_evidence', {}).get('large_parent_union')
    if limits is None:
        return None
    if any(targets.get(n) != master for n, master in seed['targets'].items()):
        return 'union_targets_changed'
    parent = limits['parent_targets']
    if any(targets.get(n) != master for n, master in parent.items()):
        return 'parent_targets_changed'
    if len(targets) > MAX_TOTAL_TARGETS:
        return 'total_targets_exceeded'
    if len(set(targets) - set(parent)) > MAX_ADDED_TARGETS:
        return 'added_targets_exceeded'
    return None
