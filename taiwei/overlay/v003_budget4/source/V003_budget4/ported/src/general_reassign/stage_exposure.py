"""Observed ordinary-stage exposure, never a migration-gain estimate.

Uses current native pin IO and incremental delays. Complete worst-tag paths
supply denominators, even for stages outside the movable frontier/pool.
"""
from collections import defaultdict
import math
from .inventory import is_hbt


def finite(value):
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def ordinary_stages(path, data, control_terminals=()):
    """Parse the full data interval; do not attribute net or launch delays.

    Native sequential output identifies the launch boundary. Capture/control
    paths and a later sequential output are unsupported. Pin roles come from
    each reported master, permitting current-parent tiers to differ from B.
    """
    points = path.get('arcs', ())
    endpoint = path.get('endpoint')
    if not points or endpoint in set(control_terminals):
        return None, 'missing_arcs_or_control_endpoint'
    if points[-1].get('pin_name') != endpoint:
        return None, 'endpoint_not_last_data_point'

    def role(point):
        n = point.get('instance')
        inst = data['instances'].get(n)
        master = data['masters'].get(point.get('master'), {})
        # Parent paths are validated against their actual native inventory
        # upstream. Newly created HBTs have no B instance; their reported
        # master and the complete native master catalog supply pin roles.
        # This local role view does not change B reconstruction geometry.
        if (inst is None and n is not None and master
                and is_hbt({'master': point.get('master')})):
            inst = {'master': point['master'], 'sequential': False}
        pin = point.get('pin_name', '').rsplit('/', 1)[-1]
        if inst is None:
            return n, None, None
        return n, inst, master.get('pins', {}).get(pin, {}).get('io')

    start = None
    native_startpoint = path.get('startpoint', '')
    first_port = points[0].get('instance') is None and points[0].get('master') == 'in'
    # TaiWei reports propagated launch-clock points before the register's
    # CK->Q arc. The native Startpoint identifies whether this is a real PI;
    # the first printed port alone does not identify the data launch.
    port_data_launch = first_port and (not native_startpoint or '(input port ' in native_startpoint)
    if port_data_launch:
        start = 1
    else:
        for i in range(1, len(points)):
            n, inst, io = role(points[i])
            pn, pi, pio = role(points[i-1])
            if n == pn and inst and inst.get('sequential') and pio == 'INPUT' and io == 'OUTPUT':
                start = i + 1  # exclude CK->Q itself and everything before it
                break
    if start is None:
        return None, 'no_native_launch_boundary'
    rows = []
    for i in range(start, len(points)):
        p, prev = points[i], points[i-1]
        n, inst, io = role(p)
        pn, pinst, pio = role(prev)
        # Explicit port receiver or input driver is a net, not a cell arc.
        if (i == 1 and start == 1 and prev.get('master') == 'in' and io == 'INPUT'):
            continue
        if (i == len(points)-1 and n is None and p.get('master') == 'out' and pio == 'OUTPUT'):
            continue
        if inst is None or pinst is None or io is None or pio is None:
            return None, 'missing_native_pin_roles'
        if n != pn and pio == 'OUTPUT' and io == 'INPUT':
            continue
        if n != pn or pio != 'INPUT' or io != 'OUTPUT':
            return None, 'ambiguous_cell_net_transition'
        if inst.get('sequential'):
            return None, 'unexpected_sequential_data_stage'
        # Use inventory's actual HBT predicate; no ordinary-master name gate.
        if is_hbt(inst):
            continue
        delay = finite(p.get('delay_ns'))
        if delay is None or delay < 0:
            return None, 'invalid_ordinary_increment'
        rows.append({'instance':n, 'input_pin':prev['pin_name'],
                     'output_pin':p['pin_name'], 'delay_ns':delay})
    if not rows or sum(r['delay_ns'] for r in rows) <= 0:
        return None, 'zero_or_missing_full_ordinary_denominator'
    return rows, None


class NativeStageExposure:
    def __init__(self, paths, endpoints, data, *, control_terminals=(),
                 observation_id, path_observation_id, endpoint_observation_id):
        if not observation_id or not (observation_id == path_observation_id == endpoint_observation_id):
            raise ValueError('stage paths and full endpoints must bind to one observation')
        self.observation_id = observation_id
        self.paths, self.unknown = {}, {}
        grouped = defaultdict(list)
        slacks = endpoints.get('max', {})
        for path in paths:
            ep = path.get('endpoint')
            slack, full = finite(path.get('slack_ns')), finite(slacks.get(ep))
            if path.get('mode') not in ('max','setup') or slack is None or full is None or min(slack,full) >= 0 or slack >= 0 or full >= 0:
                continue
            grouped[ep].append(path)
        for ep, candidates in grouped.items():
            worst = min(float(p['slack_ns']) for p in candidates)
            tied, reasons, seen = [], [], set()
            for p in candidates:
                if float(p['slack_ns']) != worst:
                    continue
                rows, reason = ordinary_stages(p, data, control_terminals)
                if reason:
                    reasons.append(reason)
                    continue
                # Equal observable tags contribute once. Different delays or
                # pin sequences remain separate; never sum tags or path debt.
                signature = tuple((r['instance'],r['input_pin'],r['output_pin'],r['delay_ns']) for r in rows)
                if signature not in seen:
                    seen.add(signature)
                    tied.append(rows)
            if reasons or not tied:
                self.unknown[ep] = sorted(set(reasons or ['no_worst_tag']))
            else:
                self.paths[ep] = tied

    def metrics(self, targets, parent_targets, representatives):
        changed = set(targets) ^ set(parent_targets)
        fractions, denominators, missing = {}, {}, {}
        for ep in sorted(set(representatives)):
            tags = self.paths.get(ep)
            if not tags:
                missing[ep] = self.unknown.get(ep, ['no_current_supported_negative_path'])
                continue
            den = [sum(r['delay_ns'] for r in rows) for rows in tags]
            fractions[ep] = min(sum(r['delay_ns'] for r in rows if r['instance'] in changed)/d
                                for rows,d in zip(tags,den))
            denominators[ep] = den
        return {'fractions':fractions, 'full_path_denominators_ns':denominators,
                'unknown_representatives':missing,
                'key':sorted(fractions.values()), 'observation_id':self.observation_id,
                'exposure_is_not_gain_or_bound':True}

    def rank(self, targets, parent_targets, representatives):
        return tuple(self.metrics(targets,parent_targets,representatives)['key'])
