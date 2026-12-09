"""B-anchored local electrical model. Pure host; no file, native or identity IO.

The rectilinear tree is a shared-trunk approximation, not routed extraction.
Unknown timing tails remain unknown even when their pin capacitance is known.
"""
import math
from collections import defaultdict
from .partial_launch import collect_launches, finish_launches, freeze
from .conditional_prefix import capture_prefix


class Unsupported(ValueError):
    pass


class ConditionalSelectionRequired(Unsupported):
    pass


def number(value, nonnegative=False):
    value = float(value)
    if not math.isfinite(value) or (nonnegative and value < 0):
        raise Unsupported('nonfinite or negative physical quantity')
    return value


class LibertyProvider:
    """Wrap the supplied no-hash liberty_tables.Library objects by master."""
    def __init__(self, by_master):
        self.by_master = by_master

    def input_cap_ff(self, master, pin, transition):
        return number(self.by_master[master].input_cap_ff(master, pin, transition), True)

    def arc_choices(self, master, input_pin, output_pin, input_transition,
                    output_transition, timing_type='combinational'):
        """Complete metadata catalogue; include missing tables as unknowns."""
        choices, errors = [], []
        if input_transition not in ('rise', 'fall') or output_transition not in ('rise', 'fall'):
            raise Unsupported('unknown polarity')
        for arc in self.by_master[master].pin(master, output_pin).children('timing'):
            if input_pin not in str(arc.attrs.get('related_pin', '')).split():continue
            kind = arc.attrs.get('timing_type', 'combinational')
            if kind != timing_type:continue
            sense = arc.attrs.get('timing_sense')
            if kind in ('rising_edge', 'falling_edge'):
                if input_transition != ('rise' if kind == 'rising_edge' else 'fall'):continue
            elif kind == 'combinational':
                if sense not in ('positive_unate', 'negative_unate', 'non_unate'):
                    errors.append('unknown sense for potentially compatible condition');continue
                if sense == 'positive_unate' and input_transition != output_transition:continue
                if sense == 'negative_unate' and input_transition == output_transition:continue
            else:
                errors.append('unsupported timing type');continue
            choices.append({'when': arc.attrs.get('when'), 'sense': sense, 'timing_type': kind,
                'tables_complete': len(arc.children('cell_'+output_transition)) == 1
                    and len(arc.children(output_transition+'_transition')) == 1})
        return {'choices': choices, 'complete': not errors, 'errors': errors}

    def arc(self, master, input_pin, output_pin, input_transition,
            output_transition, slew_ns, load_ff, timing_type='combinational', when=None):
        if input_transition not in ('rise', 'fall') or output_transition not in ('rise', 'fall'):
            raise Unsupported('unknown polarity')
        lib = self.by_master[master]
        arc = lib.timing_arc(master, input_pin, output_pin, when, timing_type)
        sense = arc.attrs.get('timing_sense')
        if timing_type in ('rising_edge', 'falling_edge'):
            if input_transition != {'rising_edge': 'rise', 'falling_edge': 'fall'}[timing_type]:
                raise Unsupported('clock edge differs from sequential arc')
        elif timing_type == 'combinational':
            if sense not in ('positive_unate', 'negative_unate', 'non_unate'):
                raise Unsupported('unknown timing sense')
            if sense == 'positive_unate' and input_transition != output_transition:
                raise Unsupported('positive-unate polarity mismatch')
            if sense == 'negative_unate' and input_transition == output_transition:
                raise Unsupported('negative-unate polarity mismatch')
        else:
            raise Unsupported('unsupported timing type')
        result = lib.evaluate(master, input_pin, output_pin,
                              number(slew_ns, True), number(load_ff, True),
                              output_transition, when, timing_type)
        number(result['delay_ns'])
        number(result['output_slew_ns'], True)
        return result


def rectilinear_tree(root, sinks, rc):
    """Shared horizontal trunk + vertical branches, O(n log n), all sink caps.

    sinks = [(unique_pin, (x_um,y_um), cap_ff)]. Wire capacitance is counted
    once per edge, including when multiple receivers have identical locations.
    """
    root = tuple(map(number, root))
    r = number(rc['resistance_kohm_um'], True)
    c = number(rc['capacitance_ff_um'], True)
    by_x, local, at = defaultdict(set), defaultdict(float), {}
    for pin, xy, cap in sinks:
        if pin in at:
            raise Unsupported('duplicate receiver pin')
        xy = tuple(map(number, xy))
        by_x[xy[0]].add(xy[1])
        local[xy] += number(cap, True)
        at[pin] = xy
    children = defaultdict(list)
    order = [root]
    def branch(start, points):
        parent = start
        for child in points:
            children[parent].append((child, abs(child[0]-parent[0])+abs(child[1]-parent[1])))
            order.append(child)
            parent = child
    xs = set(by_x)
    for side in (-1, 1):
        vals = sorted((x for x in xs if (x-root[0])*side > 0), reverse=side < 0)
        branch(root, [(x, root[1]) for x in vals])
    for x, ys in by_x.items():
        for side in (-1, 1):
            vals = sorted((y for y in ys if (y-root[1])*side > 0), reverse=side < 0)
            branch((x, root[1]), [(x, y) for y in vals])
    downstream = dict(local)
    length = 0.0
    for node in reversed(order):
        downstream[node] = local[node] + sum(downstream[ch]+d*c for ch, d in children[node])
        length += sum(d for _, d in children[node])
    delays = {root: 0.0}
    for node in order:
        for child, d in children[node]:
            delays[child] = delays[node] + d*r*(downstream[child]+d*c/2)*1e-3
    return {'load_ff': downstream[root], 'wire_length_um': length,
            'receiver_delay_ns': {pin: delays[xy] for pin, xy in at.items()}}


class BoundaryModel:
    def __init__(self, model, library, tree_builder=None):
        self.m, self.lib = model, library
        self.tree = tree_builder or rectilinear_tree
        self.cache = {}
        self.stage_cache = {}
        self.stage_workpoints = {}
        self.conditional_cache = {}
        self.partial_prefix_estimates = []
        self.freeze_key = freeze
        self.output_component = {}
        for key, comp in model['components'].items():
            if 'unsupported' in comp:
                continue
            driver = comp['driver']
            if driver in self.output_component:
                raise Unsupported('driver assigned to multiple logical components')
            self.output_component[driver] = key

    def state(self, pin, state):
        p = self.m['pins'][pin]
        return self.m['instances'][p['instance']][state] if p['instance'] else p[state]

    def xy(self, pin, state):
        return self.m['pins'][pin][state]['xy_um']

    def cap(self, pin, state, transition):
        p = self.m['pins'][pin]
        if p['instance'] is None:
            return number(p[state]['cap_ff'][transition], True)
        return self.lib.input_cap_ff(self.state(pin, state)['master'], p['pin'], transition)

    def net(self, key, state, transition):
        cache_key = (key, state, transition)
        if cache_key in self.cache:
            return self.cache[cache_key]
        comp = self.m['components'][key]
        if 'unsupported' in comp:
            raise Unsupported(comp['unsupported'])
        driver = comp['driver']
        tier = self.state(driver, state)['tier']
        if tier not in ('bottom', 'upper'):
            raise Unsupported('unknown driver tier')
        other = 'upper' if tier == 'bottom' else 'bottom'
        near, far = [], []
        for pin in comp['receivers']:
            target_tier = self.state(pin, state)['tier']
            if target_tier not in (tier, other):
                raise Unsupported('unknown receiver tier')
            (near if comp.get('direct_interconnect') or target_tier == tier else far).append(
                (pin, self.xy(pin, state), self.cap(pin, state, transition)))
        far_tree = None
        hm = None
        if far:
            hm = self.m['hbt_models'][tier]
            hp = comp['hbt'][state]
            if hp is None:
                raise Unsupported('remote receivers without declared HBT pin positions')
            hcap = self.lib.input_cap_ff(hm['master'], hm['input_pin'], transition)
            # Internal marker cannot collide with a string pin ID.
            near.append((('hbt_input', key), hp[hm['input_pin']], hcap))
            far_tree = self.tree(hp[hm['output_pin']], far, self.m['wire_rc'][other])
        near_tree = self.tree(self.xy(driver, state), near, self.m['wire_rc'][tier])
        value = {'near': near_tree, 'far': far_tree, 'hbt': hm,
                 'local_receivers': [p for p, _, _ in near if isinstance(p, str)],
                 'remote_receivers': [p for p, _, _ in far],
                 'driver_tier': tier, 'load_ff': near_tree['load_ff']}
        self.cache[cache_key] = value
        return value

    def transfer(self, key, state, transition, waveform, receiver):
        net = self.net(key, state, transition)
        arrival, slew = waveform['arrival_ns'], waveform['slew_ns']
        extra = False
        if receiver in net['near']['receiver_delay_ns']:
            d = net['near']['receiver_delay_ns'][receiver]
            return {'arrival_ns': arrival+d, 'slew_ns': math.hypot(slew, 2.2*d), 'extrapolated': extra}
        if net['far'] is None or receiver not in net['far']['receiver_delay_ns']:
            raise Unsupported('trace crosses disconnected logical pins')
        d = net['near']['receiver_delay_ns'][('hbt_input', key)]
        hm = net['hbt']
        h = self.lib.arc(hm['master'], hm['input_pin'], hm['output_pin'], transition, transition,
                         math.hypot(slew, 2.2*d), net['far']['load_ff'])
        fd = net['far']['receiver_delay_ns'][receiver]
        return {'arrival_ns': arrival+d+h['delay_ns']+fd,
                'slew_ns': math.hypot(h['output_slew_ns'], 2.2*fd),
                'extrapolated': h['extrapolated']}

    def stage(self, stage, current):
        """One cached electrical stage, shared by full trace and launch sidecar."""
        cache_key=freeze((stage,current))
        if cache_key in self.stage_cache:return self.stage_cache[cache_key]
        ip,op=self.m['pins'][stage['input']],self.m['pins'][stage['output']]
        if ip['instance'] is None or ip['instance']!=op['instance']:
            raise Unsupported('ordinary arc input/output instance mismatch')
        extra=False; slew_clamps=[]
        key = self.output_component[stage['output']]
        nets = {s: self.net(key, s, stage['output_transition']) for s in ('B', 'M')}
        bload = number(stage['B_output']['load_ff'], True)
        mload = number(bload+(nets['M']['load_ff']-nets['B']['load_ff']), True)
        bmaster, mmaster = (self.state(stage['output'], s)['master'] for s in ('B', 'M'))
        bslew = number(stage['B_input']['slew_ns'], True)
        mslew = number(current['slew_ns'], True)
        self.stage_workpoints[cache_key]={'B_report_load_ff':bload,'anchored_M_load_ff':mload,
            'model_B_load_ff':nets['B']['load_ff'],'model_M_load_ff':nets['M']['load_ff'],
            'delta_load_ff':mload-bload, 'B_load_ff':bload, 'M_load_ff':mload,
            'B_master':bmaster,'M_master':mmaster, 'input_pin':ip['pin'],'output_pin':op['pin'],
            'B_input_slew_ns':bslew,'M_input_slew_ns':mslew}
        identity = bmaster == mmaster and bload == mload and bslew == mslew
        if identity:
            # Exact equality, not a tolerance. Reuse the native B arc's
            # measured behavior at the unchanged modeled work point.
            # An arrival shift alone does not require choosing a when.
            delay_delta = slew_delta = 0.0
        else:
            if stage.get('when_policy') == 'requires_selection_if_electrically_changed':
                raise ConditionalSelectionRequired('changed electrical work point requires conditional arc selection: '+stage['output'])
            args = (ip['pin'], op['pin'], stage['input_transition'], stage['output_transition'])
            opts = {'timing_type': stage.get('timing_type', 'combinational'), 'when': stage.get('when')}
            b = self.lib.arc(bmaster, *args, bslew, bload, **opts)
            m = self.lib.arc(mmaster, *args, mslew, mload, **opts)
            delay_delta = m['delay_ns']-b['delay_ns']
            slew_delta = m['output_slew_ns']-b['output_slew_ns']
            extra |= b['extrapolated'] or m['extrapolated']
        raw_slew = number(stage['B_output']['slew_ns'], True)+slew_delta
        if raw_slew < 0:
            slew_clamps.append({'pin': stage['output'], 'unclamped_slew_ns': raw_slew})
        output = {'arrival_ns': stage['B_output']['arrival_ns']
                  +((current['arrival_ns']-stage['B_input']['arrival_ns'])+delay_delta),
                  'slew_ns': max(0., raw_slew)}
        diagnostic = {'output': stage['output'], 'component': key,
            'B_master': bmaster, 'M_master': mmaster,
            'B_load_ff': bload, 'M_load_ff': mload,
            'model_B_load_ff': nets['B']['load_ff'], 'model_M_load_ff': nets['M']['load_ff'],
            'B_input_slew_ns': stage['B_input']['slew_ns'], 'M_input_slew_ns': current['slew_ns'],
            'B_output_slew_ns': stage['B_output']['slew_ns'], 'M_output_slew_ns': output['slew_ns'],
            'cell_delay_delta_ns': delay_delta, 'electrical_identity_reused': identity,
            'delta_arrival_ns': output['arrival_ns']-stage['B_output']['arrival_ns']}
        result=(output,diagnostic,extra,slew_clamps)
        self.stage_cache[cache_key]=result
        return result

    def trace(self, trace):
        progress = {'successful_stages': [], 'edges': [], 'phase': 'entry',
                    'prefix_extrapolated': False, 'prefix_slew_clamps': [],
                    'edge_quality': [], 'quality_metadata_complete': True}
        try:
            return self._trace(trace, progress)
        except (KeyError, ValueError, TypeError, IndexError) as exc:
            try:
                sidecar = capture_prefix(self, trace, progress, exc,
                    conditional=isinstance(exc, ConditionalSelectionRequired))
            except (KeyError, ValueError, TypeError, IndexError, AttributeError) as sidecar_error:
                sidecar = {'id': trace['id'], 'endpoint': trace.get('endpoint'),
                    'successful_prefix_stages': progress['successful_stages'],
                    'prefix_edges': progress['edges'], 'conditional_interval': None,
                    'capture_error': str(sidecar_error), 'dispatch_connected': False}
            self.partial_prefix_estimates.append(sidecar)
            raise

    def _trace(self, trace, progress):
        if trace.get('unsupported'):
            raise Unsupported(trace['unsupported'])
        if not trace.get('entry_fixed') or not trace['stages']:
            raise Unsupported('no established fixed entry waveform')
        diagnostics, edges = [], []
        progress["edges"] = edges
        current = dict(trace['stages'][0]['B_input'])
        traversed = set()
        extra = False
        slew_clamps = []
        progress['prefix_slew_clamps'] = slew_clamps
        def transfer(prev, obs, receiver, transition):
            nonlocal extra
            if transition != prev['output_transition']:
                raise Unsupported('net changes observed polarity')
            key = self.output_component[prev['output']]
            b = self.transfer(key, 'B', transition, prev['B_output'], receiver)
            m = self.transfer(key, 'M', transition, prev['M_output'], receiver)
            traversed.add((key, receiver))
            extra |= b['extrapolated'] or m['extrapolated']
            edge_extra = b['extrapolated'] or m['extrapolated']
            edge_clamps = []
            raw_slew = obs['slew_ns']+(m['slew_ns']-b['slew_ns'])
            if raw_slew < 0:
                edge_clamps.append({'pin': receiver, 'unclamped_slew_ns': raw_slew})
                slew_clamps.extend(edge_clamps)
            result = {'arrival_ns': obs['arrival_ns']+(m['arrival_ns']-b['arrival_ns']),
                      'slew_ns': max(0., raw_slew)}
            progress['prefix_extrapolated'] = extra
            progress['edge_quality'].append({'component': key, 'driver': prev['output'],
                'receiver': receiver, 'extrapolated': edge_extra,
                'anchored_slew_clamps': edge_clamps})
            edges.append({'component': key, 'driver': prev['output'], 'receiver': receiver,
                          'B_input_slew_ns': obs['slew_ns'], 'M_input_slew_ns': result['slew_ns'],
                          'delta_arrival_ns': result['arrival_ns']-obs['arrival_ns'],
                          'wire_hbt_delay_delta_ns': (m['arrival_ns']-prev['M_output']['arrival_ns'])
                              -(b['arrival_ns']-prev['B_output']['arrival_ns'])})
            return result
        previous = None
        for stage_index, stage in enumerate(trace['stages']):
            progress.update(stage=stage, stage_index=stage_index, phase='input', current=None)
            ip, op = self.m['pins'][stage['input']], self.m['pins'][stage['output']]
            if ip['instance'] is None or ip['instance'] != op['instance']:
                raise Unsupported('ordinary arc input/output instance mismatch')
            if previous is not None:
                progress['phase'] = 'transfer'
                current = transfer(previous, stage['B_input'], stage['input'], stage['input_transition'])
            progress.update(phase='stage', current=dict(current))
            output,diagnostic,stage_extra,stage_clamps=self.stage(stage,current)
            diagnostics.append(diagnostic)
            progress['successful_stages'].append({'stage':stage,'diagnostic':diagnostic,'M_output':output,
                'extrapolated': stage_extra, 'anchored_slew_clamps': list(stage_clamps)})
            extra |= stage_extra
            slew_clamps.extend(stage_clamps)
            progress['prefix_extrapolated'] = extra
            previous = {**stage, 'M_output': output}
        progress.update(phase='terminal', stage=None, current=None)
        if trace.get('unsupported_tail_reason'):
            raise Unsupported(trace['unsupported_tail_reason'])
        terminal = trace['terminal']
        if terminal['pin'] == previous['output']:
            if terminal['transition'] != previous['output_transition']:
                raise Unsupported('terminal polarity mismatch')
            final = previous['M_output']
        else:
            final = transfer(previous, terminal['B'], terminal['pin'], terminal['transition'])
        delta = final['arrival_ns']-terminal['B']['arrival_ns']
        return {'id': trace['id'], 'endpoint': trace['endpoint'], 'delta_arrival_ns': delta,
                'B_slack_ns': trace.get('B_slack_ns'),
                'local_slack_delta_ns': -delta, 'extrapolated': extra,
                'anchored_slew_clamps': slew_clamps,
                'stages': diagnostics, 'edges': edges,
                'covered_receivers': sorted(traversed)}


def rank_boundary_delta(model, library, tree_builder=None):
    """Return trace-local deltas, never a predicted whole-design PPA score.

    Ranking field is intentionally None: even a complete sampled path set
    cannot prove unseen paths, changed capture timing or hold are safe.
    """
    engine = BoundaryModel(model, library, tree_builder=tree_builder)
    partial=collect_launches(model,engine)
    supported, unsupported, coverage = [], list(model.get('unsupported_input_traces', [])), defaultdict(set)
    for trace in model['traces']:
        try:
            result = engine.trace(trace)
            supported.append(result)
            for key, receiver in result['covered_receivers']:
                coverage[key].add(receiver)
        except (KeyError, ValueError, TypeError, IndexError) as exc:
            unsupported.append({'id': trace['id'], 'endpoint': trace.get('endpoint'), 'reason': str(exc)})
    # Adapter-retained parsed prefixes remain in unsupported_input_traces.
    # Compute their prefix only; never append them to supported or coverage.
    for trace in model.get('partial_input_traces', []):
        try:
            engine.trace(trace)
        except (KeyError, ValueError, TypeError, IndexError):
            pass
    unknown, loads = list(model.get('unknown_input_components', [])), []
    unknown_keys = {x['component'] for x in unknown}
    missing_keys = set(model.get('all_affected_components', model['affected_components']))-set(model['components'])
    for key in sorted(missing_keys-unknown_keys):
        unknown.append({'component': key, 'reason': 'affected component absent from normalized input', 'caps_known': False})
    # A changed driver waveform can affect siblings on an unchanged net too.
    # Include those electrical tails, not only topologically touched nets.
    electrical = {s['component'] for t in supported for s in t['stages']
                  if abs(s['delta_arrival_ns']) > 1e-12
                  or abs(s['M_output_slew_ns']-s['B_output_slew_ns']) > 1e-12}
    for key in sorted(set(model['affected_components']) | electrical):
        comp = model['components'].get(key)
        try:
            values = {rf: {s: engine.net(key, s, rf) for s in ('B', 'M')} for rf in ('rise', 'fall')}
            loads.append({'component': key, 'driver': comp['driver'],
                          'by_transition': {rf: {'B_load_ff': v['B']['load_ff'], 'M_load_ff': v['M']['load_ff'],
                              'B_remote_count': len(v['B']['remote_receivers']),
                              'M_remote_count': len(v['M']['remote_receivers'])} for rf, v in values.items()}})
            missing = set(comp['receivers'])-coverage[key]
            if missing:
                unknown.append({'component': key, 'reason': 'receiver timing tail not covered by a supported trace',
                                'receivers': sorted(missing), 'caps_known': True})
        except (KeyError, ValueError, TypeError, IndexError) as exc:
            unknown.append({'component': key, 'reason': str(exc), 'caps_known': False})
    return {'model': 'B_anchored_shared_trunk_NLDM_v1', 'assumptions': model.get('assumptions', []),
            'input_metadata': model.get('metadata', {}),
            'supported_traces': supported, 'unsupported_traces': unsupported,
            'affected_loads': loads, 'unknown_side_nets': unknown,
            'partial_launch_estimates': finish_launches(partial,supported,unsupported,model),
            'partial_prefix_estimates': engine.partial_prefix_estimates,
            'global_score': None, 'full_candidate_supported': False,
            'requires_complete_native_validation': True}
