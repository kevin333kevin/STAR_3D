"""Trace-incidence support for bounded local electrical ranking."""


def component_pin_incidence(data, groups):
    """Map actual connected pins, including explicit HBT sides and ports.

    Grouping was already established from actual HBT connections. This adds
    pin aliases only; it does not cross any ordinary gate or buffer boundary.
    """
    return {(p['name']+'/'+p['pin'] if p['kind']=='I' else p['name']):g['key']
            for g in groups for net in g['nets'] for p in data['nets'][net]['pins']}


def trace_manifest(paths, pin_components, changed_cells, affected_components):
    """Call before adapter arc parsing, retaining tags that later fail parsing.

    Paths must be the same ordinal sequence used by boundary_inputs.build_model.
    Supply complete logical pin->component mapping, including unsupported nets.
    Component incidence catches unmoved path drivers loaded by off-path targets.
    This is potential sensitivity, not a prediction that timing must change.
    """
    affected_components, changed_cells = set(affected_components), set(changed_cells)
    rows = []
    for ordinal, path in enumerate(paths):
        if path.get('mode') != 'max':
            continue
        pins = {p['pin'] for p in path['points']}
        cells = {p.rsplit('/', 1)[0] for p in pins if '/' in p}
        components = {pin_components[p] for p in pins if p in pin_components}
        # Missing maps are not evidence that a path is unaffected. Clock/port
        # exclusions, if any, must be declared by the adapter, not guessed here.
        incomplete = any(p not in pin_components for p in pins)
        rows.append({'id': 'path_' + str(ordinal), 'endpoint': path['endpoint'],
                     'affected': bool(cells & changed_cells or components & affected_components),
                     'incidence_complete': not incomplete})
    return rows


def affected_support(manifest, result, endpoint_slacks, existing_key):
    """Preserve the existing key iff it has affected, supported negative tags.

    No gain threshold, altered weights, or native eligibility decision. Exact
    zero on supported affected traces stays a valid local observation. Unknown
    tags on the same endpoint remain visible, even if another tag is supported.
    """
    negative = {e: -s for e, s in endpoint_slacks.items() if s < 0}
    rows = {(t['endpoint'], t['id']): t for t in manifest if t['endpoint'] in negative}
    supported = {(t['endpoint'], t['id']) for t in result['supported_traces']}
    unsupported = {(t['endpoint'], t['id']) for t in result['unsupported_traces']}
    affected = {k for k, t in rows.items() if t['affected']}
    # Unknown or missing result wins over conflicting supported serialization.
    good = affected & (supported - unsupported)
    bad = affected - good
    affected_e, good_e, bad_e = ({e for e, _ in keys} for keys in (affected, good, bad))
    unmapped = {k for k, t in rows.items() if not t.get('incidence_complete', False) and not t['affected']}
    debt = sum(negative[e] for e in affected_e)
    supported_debt = sum(negative[e] for e in good_e)
    status = ('supported_affected' if good else
              'affected_unknown' if affected else
              'incidence_unknown' if unmapped else 'no_reported_affected_trace')
    return {'status': status, 'affected_tags': len(affected), 'supported_affected_tags': len(good),
            'unknown_affected_tags': len(bad), 'affected_endpoints': len(affected_e),
            'affected_debt_ns': debt, 'supported_affected_endpoint_debt_ns': supported_debt,
            'supported_affected_debt_fraction': supported_debt / debt if debt else None,
            'unknown_affected_endpoint_debt_ns': sum(negative[e] for e in bad_e),
            'fully_supported_affected_endpoint_debt_ns': sum(negative[e] for e in good_e - bad_e),
            'incidence_unknown_tags': len(unmapped),
            'local_priority_key_ascending': existing_key if good else None,
            'native_eligible_unchanged': True}
