"""Verified homogeneous master/pin compatibility and real TaiWei net graph."""
from itertools import product
import math
import re

from general_reassign.inventory import tier
from general_reassign.electrical.liberty_tables import Library

SUFFIXES = {'bottom': '_bottom', 'upper': '_upper'}


def function_table(expression, names):
    """Parse the Liberty Boolean grammar and exhaustively compare small cells."""
    tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*|[01]|[!~'()&*|+^]", expression)
    if ''.join(tokens) != re.sub(r'\s+', '', expression) or len(names) > 12:
        raise ValueError('unsupported Boolean expression')
    def evaluate(values):
        position = 0
        def atom():
            nonlocal position
            token = tokens[position]; position += 1
            if token in {'!', '~'}:
                value = not atom()
            elif token == '(':
                value = disjunction()
                if tokens[position] != ')':
                    raise ValueError('unbalanced Boolean expression')
                position += 1
            elif token in {'0','1'}:
                value = token == '1'
            else:
                if token not in values:
                    raise ValueError('unknown function input '+token)
                value = values[token]
            while position < len(tokens) and tokens[position] == "'":
                position += 1; value = not value
            return value
        def conjunction():
            nonlocal position
            value = atom()
            while position < len(tokens) and tokens[position] in {'&','*'}:
                position += 1; right = atom(); value = value and right
            return value
        def xor():
            nonlocal position
            value = conjunction()
            while position < len(tokens) and tokens[position] == '^':
                position += 1; right = conjunction(); value = value != right
            return value
        def disjunction():
            nonlocal position
            value = xor()
            while position < len(tokens) and tokens[position] in {'|','+'}:
                position += 1; right = xor(); value = value or right
            return value
        result = disjunction()
        if position != len(tokens):
            raise ValueError('unparsed Boolean expression')
        return int(result)
    return [evaluate(dict(zip(names, values))) for values in product([False, True], repeat=len(names))]


def compatibility(data, library_paths):
    libraries = [Library(p) for p in library_paths]
    by_master = {}
    for lib in libraries:
        for name in lib.cells:
            if name in by_master:
                raise ValueError('ambiguous loaded Liberty cell: '+name)
            by_master[name] = lib
    pairs, excluded = {}, {}
    for source, physical in sorted(data['masters'].items()):
        side = tier(source, SUFFIXES)
        if side is None:
            excluded[source] = 'no target tier identity'
            continue
        target = source[:-len(SUFFIXES[side])] + SUFFIXES['upper' if side == 'bottom' else 'bottom']
        try:
            dest = data['masters'].get(target)
            if dest is None:
                raise ValueError('missing target master')
            if physical.get('sequential') or dest.get('sequential') or physical.get('block') or dest.get('block'):
                raise ValueError('sequential/macros retain source algorithm protection')
            if physical.get('class') != 'CORE' or dest.get('class') != 'CORE':
                raise ValueError('master is not in active Core view')
            if not physical.get('site') or physical['site'] != dest.get('site'):
                raise ValueError('incompatible loaded target site')
            if (physical['width'], physical['height']) != (dest['width'], dest['height']):
                raise ValueError('homogeneous pair geometry mismatch')
            if source not in by_master or target not in by_master:
                raise ValueError('missing loaded Liberty identity')
            slib, tlib = by_master[source], by_master[target]
            if not all(math.isfinite(x) and x > 0 for x in [slib.time_ns,tlib.time_ns,slib.cap_ff,tlib.cap_ff]):
                raise ValueError('invalid Liberty units')
            spin = {g.args[0]:g for g in slib.cells[source].children('pin')}
            tpin = {g.args[0]:g for g in tlib.cells[target].children('pin')}
            if not spin or set(spin) != set(tpin):
                raise ValueError('signal pin coverage or bijection mismatch')
            inputs = sorted(p for p,g in spin.items() if g.attrs.get('direction') == 'input')
            output_functions = {}
            for name, pin in spin.items():
                other = tpin[name]
                direction = pin.attrs.get('direction')
                if direction != other.attrs.get('direction') or direction not in {'input','output'}:
                    raise ValueError('pin direction/tristate not compatible')
                if pin.attrs.get('three_state') or other.attrs.get('three_state'):
                    raise ValueError('tristate excluded')
                for model in [physical,dest]:
                    p = model.get('pin_details',{}).get(name,{})
                    if not p.get('geometry') or p.get('sigtype') != 'SIGNAL':
                        raise ValueError('missing physical signal pin geometry')
                if direction == 'input':
                    if not all(math.isfinite(lib.input_cap_ff(cell,name)) for lib,cell in [(slib,source),(tlib,target)]):
                        raise ValueError('invalid pin capacitance')
                else:
                    f, other_f = pin.attrs.get('function'),other.attrs.get('function')
                    if f is None or other_f is None or function_table(f,inputs) != function_table(other_f,inputs):
                        raise ValueError('non-equivalent Boolean function')
                    output_functions[name] = f
                    if inputs and (not pin.children('timing') or not other.children('timing')):
                        raise ValueError('missing target timing arcs')
            if not output_functions:
                raise ValueError('no combinational output')
            pg = {p:(d['sigtype'], d['io']) for p,d in physical.get('pin_details',{}).items() if d['sigtype'] in {'POWER','GROUND'}}
            tpg = {p:(d['sigtype'],d['io']) for p,d in dest.get('pin_details',{}).items() if d['sigtype'] in {'POWER','GROUND'}}
            if not pg or pg != tpg:
                raise ValueError('PG roles/bijection incomplete')
            pairs[source] = dict(source=source,target=target,source_tier=side,
                target_tier='upper' if side=='bottom' else 'bottom',
                pin_map={name:name for name in sorted(spin)},pg_pin_map={name:name for name in sorted(pg)},
                functions=output_functions,source_liberty=slib.path,target_liberty=tlib.path,
                source_time_ns=slib.time_ns,target_time_ns=tlib.time_ns,
                source_cap_ff=slib.cap_ff,target_cap_ff=tlib.cap_ff,
                source_size_dbu=[physical['width'],physical['height']],
                target_size_dbu=[dest['width'],dest['height']],site=dest['site'],
                signal_pin_geometry_verified=True, boolean_equivalence='exhaustive_truth_table')
        except (ValueError,KeyError,IndexError,TypeError) as exc:
            excluded[source] = str(exc)
    return dict(pairs=pairs,excluded=excluded,platform='nangate45_3D',
                homogeneous_only=True,heterogeneous='out_of_user_scope')


def topology_plan(data, targets, *, eligible_cells, protected_nets, candidate_id):
    if not targets or not set(targets) <= set(eligible_cells):
        raise ValueError('target outside verified eligible scope')
    for name,target in targets.items():
        inst = data['instances'][name]
        if inst.get('target_protected') or inst.get('sequential') or inst.get('block') or inst.get('dont_touch') or inst.get('status') in {'LOCKED','FIRM','COVER'}:
            raise ValueError('protected target: '+name)
        pair = data['master_compatibility']['pairs'].get(inst['master'])
        if pair is None or target != pair['target']:
            raise ValueError('unverified target master/pin/function: '+name)
    touched = []
    for net in data['nets'].values():
        if any(p['kind']=='I' and p['name'] in targets for p in net['pins']):
            if net['name'] in protected_nets or net['sigtype'] != 'SIGNAL':
                raise ValueError('clock/control net protected: '+net['name'])
            touched.append(net['name'])
    return dict(schema='taiwei_homogeneous_topology_plan_v1',candidate_id=candidate_id,
                targets=dict(sorted(targets.items())),edits=[],affected_nets=sorted(touched),
                signal_connectivity='retain every native net edge; route across existing 3D layers',
                split_buffers='retain real buffer identity, delay, capacitance and branch edges',
                hbt_geometry=dict(status='not_applicable',reason='TaiWei has no source HBT objects'))
