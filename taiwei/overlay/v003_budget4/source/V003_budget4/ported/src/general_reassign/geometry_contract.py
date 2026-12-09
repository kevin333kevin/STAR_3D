"""Bind legal geometry to its audited topology before native write and freeze."""
from copy import deepcopy

from .common import digest
from .inventory import is_hbt, tier
from .row_geometry import canonical, fits


def distance(a, b):
    return sum(abs(x-y) for x, y in zip(a, b))


def incidence(data):
    return digest({name: sorted((p['kind'], p['name'], p.get('pin', ''), p['io'])
                               for p in net['pins'])
                   for name, net in data['nets'].items()})


def geometry_signature(data):
    fields = ('master', 'xy', 'box', 'status', 'module', 'dont_touch', 'sequential', 'block', 'type')
    return digest({name: {**{k: inst.get(k) for k in fields},
                          'orient': canonical(inst['orient'])}
                   for name, inst in data['instances'].items()})


def ordinary_ledger(before, topology, placement, targets, suffixes):
    """Called only after legalization; no future ledger is required at topology."""
    records = deepcopy(placement['placements'])
    missing = set(targets) - set(records)
    if missing:
        raise ValueError('missing legalized target records: ' + repr(sorted(missing)))
    rows = {row['name']: row for row in before['rows']}
    for name, inst in placement['instances'].items():
        if is_hbt(inst):
            continue
        old = before['instances'][name]
        changed = any(inst.get(k) != old.get(k) for k in ('master', 'xy', 'orient'))
        if changed and name not in records:
            raise ValueError('unrecorded legalized ordinary change: ' + name)
    for name, record in records.items():
        old = before['instances'].get(name)
        initial = topology['instances'].get(name)
        final = placement['instances'].get(name)
        if old is None or initial is None or final is None or is_hbt(final):
            raise ValueError('invalid ordinary ledger identity: ' + name)
        kind = 'reassignment' if name in targets else 'collateral'
        if record.get('kind') != kind:
            raise ValueError('ordinary ledger role mismatch: ' + name)
        expected_master = targets.get(name, old['master'])
        if final['master'] != expected_master:
            raise ValueError('ordinary ledger master mismatch: ' + name)
        if (name not in targets
                and not placement.get('allows_collateral_reorientation', False)
                and canonical(final['orient']) != canonical(old['orient'])):
            raise ValueError('collateral orientation changed: ' + name)
        if (record.get('before_xy') != old['xy'] or record.get('before_orient') != old['orient']
                or record.get('xy') != final['xy'] or record.get('orient') != final['orient']
                or record.get('master') != final['master']):
            raise ValueError('ordinary ledger pose mismatch: ' + name)
        row = rows.get(record.get('row'))
        if row is None or not fits(final, before['masters'][final['master']], row):
            raise ValueError('ordinary ledger row mismatch: ' + name)
        record.update(before_master=old['master'], before_box=list(old['box']),
            box=list(final['box']), site=row['site'], before_tier=tier(old['master'], suffixes),
            tier=tier(final['master'], suffixes), stage='ordinary_legalization',
            topology_xy=list(initial['xy']), topology_orient=initial['orient'],
            stage_travel_um={
                'B_to_topology': distance(old['xy'], initial['xy']) / before['dbu'],
                'topology_to_legalization': distance(initial['xy'], final['xy']) / before['dbu']},
            orientation_change_reason=(
                'native_tier_dpl_row_compatibility'
                if placement.get('allows_collateral_reorientation', False)
                and canonical(initial['orient']) != canonical(final['orient'])
                else 'row_compatibility'
                if canonical(initial['orient']) != canonical(final['orient'])
                else None),
            reference_displacement_um=distance(old['xy'], final['xy']) / before['dbu'])
    return records


def make_contract(topology, planned, ordinary, hbts, *, targets=None, descriptor=None, repair_steps=None, hbt_summary=None, collateral_summary=None):
    """The geometry emitter changes placement status for every written object."""
    topology_incidence = incidence(topology)
    planned_incidence = topology_incidence if topology["nets"] is planned["nets"] else incidence(planned)
    if topology_incidence != planned_incidence or topology.get('hbt_pins') != planned.get('hbt_pins'):
        raise ValueError('geometry plan changed audited topology incidence')
    expected = dict(topology, instances=dict(topology["instances"]))
    for name in set(ordinary) | set(hbts):
        expected["instances"][name] = dict(expected["instances"][name])
    for name, record in ordinary.items():
        inst = expected['instances'][name]
        if is_hbt(inst) or inst['master'] != record['master']:
            raise ValueError('ordinary plan changed audited topology master: ' + name)
        inst.update(xy=list(record['xy']), orient=record['orient'], box=list(record['box']), status='PLACED')
    for name, record in hbts.items():
        inst = expected['instances'][name]
        if not is_hbt(inst) or inst['xy'] != record['before_xy']:
            raise ValueError('HBT repair input differs from audited topology: ' + name)
        xy = record['after_xy']
        dx, dy = xy[0]-inst['xy'][0], xy[1]-inst['xy'][1]
        box = inst['box']
        inst.update(xy=list(xy), box=[box[0]+dx, box[1]+dy, box[2]+dx, box[3]+dy], status='PLACED')
    normalized_planned = dict(planned, instances=dict(planned["instances"]))
    for name in set(ordinary) | set(hbts):
        normalized_planned['instances'][name] = dict(normalized_planned['instances'][name], status='PLACED')
    expected_geometry = geometry_signature(expected)
    if geometry_signature(normalized_planned) != expected_geometry:
        raise ValueError('planned geometry changed undeclared topology fields')
    hbt_signatures = {}
    for name, record in hbts.items():
        inst = expected['instances'][name]
        hbt_signatures[name] = {k: deepcopy(inst.get(k)) for k in ('master', 'orient', 'box', 'xy', 'status')}
        hbt_signatures[name]['pins'] = deepcopy(topology['hbt_pins'][name])
    contract = {'schema': 'general_reassign_geometry_contract_v1',
        'stage': 'after_joint_repair_before_native_write',
        'dbu': topology['dbu'],
        'targets': deepcopy(targets if targets is not None else {n: r['master'] for n, r in ordinary.items() if r['kind'] == 'reassignment'}),
        'descriptor': deepcopy(descriptor),
        'ordinary_repair_steps': deepcopy(repair_steps if repair_steps is not None else []),
        'ordinary_repair': deepcopy(collateral_summary if collateral_summary is not None else {}),
        'hbt_repair_summary': deepcopy(hbt_summary if hbt_summary is not None else {'hbts': hbts}),
        'ordinary_placements': deepcopy(ordinary), 'hbt_repair': deepcopy(hbts),
        'expected_hbt_signatures': hbt_signatures,
        'audited_topology_incidence_sha256': topology_incidence,
        'audited_hbt_pins_sha256': digest(topology.get('hbt_pins', {})),
        'expected_geometry_sha256': expected_geometry}
    return contract


def audit_readback(contract, observed):
    errors = []
    ordinary = contract['ordinary_placements']
    targets = contract['targets']
    if not set(targets) <= set(ordinary):
        errors.append('contract is missing ordinary target ledger entries')
    rows = {row['name']: row for row in observed.get('rows', [])}
    for name, record in ordinary.items():
        inst = observed['instances'].get(name)
        if inst is None or is_hbt(inst):
            errors.append('contract ordinary identity mismatch: ' + name)
            continue
        if record['kind'] != ('reassignment' if name in targets else 'collateral'):
            errors.append('contract ordinary role mismatch: ' + name)
        if name in targets and record['master'] != targets[name]:
            errors.append('contract ordinary target master mismatch: ' + name)
        if any(record[k] != inst[k] for k in ('xy', 'orient', 'box', 'master')):
            errors.append('contract ordinary pose mismatch: ' + name)
        row = rows.get(record['row'])
        if row is None or row['site'] != record['site'] or not fits(inst, observed['masters'][inst['master']], row):
            errors.append('contract ordinary row mismatch: ' + name)
        dbu = contract['dbu']
        travel = {'B_to_topology': distance(record['before_xy'], record['topology_xy']) / dbu,
                  'topology_to_legalization': distance(record['topology_xy'], record['xy']) / dbu}
        if record['stage_travel_um'] != travel or record['reference_displacement_um'] != distance(record['before_xy'], record['xy']) / dbu:
            errors.append('contract ordinary displacement evidence mismatch: ' + name)
    for name, record in contract['hbt_repair'].items():
        inst = observed['instances'].get(name)
        if inst is None or not is_hbt(inst) or inst['xy'] != record['after_xy']:
            errors.append('contract HBT repair pose mismatch: ' + name)
    if contract['hbt_repair_summary'].get('hbts') != contract['hbt_repair']:
        errors.append('contract HBT ledger copies differ')
    if geometry_signature(observed) != contract['expected_geometry_sha256']:
        errors.append('native geometry differs from pre-write plan')
    if incidence(observed) != contract['audited_topology_incidence_sha256']:
        errors.append('native geometry changed audited net incidence')
    if digest(observed.get('hbt_pins', {})) != contract['audited_hbt_pins_sha256']:
        errors.append('native geometry changed audited HBT sides')
    result = {'passed': not errors, 'errors': errors, 'contract_sha256': digest(contract),
        'planned_to_readback_max_displacement_um': None if errors else 0.0,
        'readback_mismatch_is_not_permitted_travel': True}
    if errors:
        raise ValueError('; '.join(errors))
    return result


def validate_record_binding(record):
    """Check all producer copies and the readback attestation before freezing."""
    contract = record['geometry_contract']
    sha = digest(contract)
    attestation = record['geometry_readback_audit']
    if sha != record['geometry_contract_sha256'] or not attestation['passed'] or attestation['contract_sha256'] != sha:
        raise ValueError('geometry contract and readback attestation differ')
    for key, expected in (('ordinary_placements', contract['ordinary_placements']),
                          ('ordinary_repair', contract['ordinary_repair']),
                          ('ordinary_repair_steps', contract['ordinary_repair_steps']),
                          ('hbt_repair', contract['hbt_repair_summary']),
                          ('descriptor', contract['descriptor'])):
        if record[key] != expected:
            raise ValueError('search record differs from bound contract: ' + key)
    if record['descriptor']['targets'] != contract['targets']:
        raise ValueError('descriptor targets differ from geometry contract')
    return contract
