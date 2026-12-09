"""Host-only scope retries within one candidate's ordinary placement stage."""
from .errors import OrdinaryPlacementFailure
from .row_pack import legalize as legalize_local_rows


def legalize(before, after, targets, *, suffixes, displacement_cap_um,
             protected=(), config=None, report=None):
    config = config or {}
    # Forward the manifest cap unchanged. None retains an uncapped acceptance
    # contract; row_pack's finite search domain is only a search bound.
    scopes = [{'max_neighbor_cells': int(config.get('max_neighbor_cells', 64)),
               'search_radius_um': float(config.get('search_radius_um', 50))}]
    fallback = config.get('scope_fallback', {})
    if fallback.get('enabled', False):
        steps = fallback.get('steps', [])
        if len(steps) > 2:
            raise ValueError('ordinary scope supports at most two fallback steps')
        scopes.extend({'max_neighbor_cells': int(step['max_neighbor_cells']),
                       'search_radius_um': float(step['search_radius_um'])}
                      for step in steps)
    if report is None:
        report = {}
    report.update(attempts=[], successful_scope=None,
                  displacement_cap_um=displacement_cap_um,
                  max_rows=int(config.get('max_rows', 32)))
    for index, scope in enumerate(scopes):
        attempt = {'index': index, **scope, 'status': 'started'}
        report['attempts'].append(attempt)
        try:
            # row_pack creates its own working instances and repair ledger on
            # every call. Retry the original topology, never a partial result.
            placement = legalize_local_rows(
                before, after, targets, suffixes=suffixes,
                displacement_cap_um=displacement_cap_um, protected=protected,
                max_rows=report['max_rows'],
                allow_reorientation=bool(config.get('allow_reorientation', True)),
                **scope)
        except OrdinaryPlacementFailure as exc:
            attempt.update(status='ordinary_failed', target=exc.target, reason=str(exc))
            if index == len(scopes) - 1:
                raise
        except Exception as exc:
            attempt.update(status='error', error_type=type(exc).__name__, reason=str(exc))
            raise
        else:
            attempt['status'] = 'passed'
            report['successful_scope'] = {'index': index, **scope}
            placement.update(search_radius_um=scope['search_radius_um'],
                             displacement_cap_um=displacement_cap_um,
                             ordinary_scope=report)
            return placement
