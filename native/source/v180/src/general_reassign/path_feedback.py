"""Generate path segments and feedback unions from current pre-route observations."""
import re
import heapq
from collections import defaultdict

from .common import digest, sha256
from .inventory import is_hbt
from .topology import paired_master


PIN = re.compile(r'\s[\^v]\s+(.+)\s+\(([^()]*)\)\s*$')
SLACK = re.compile(r'([-+\d.eE]+)\s+slack\s+\(')


def read_native_paths(path, data):
    """Read data-path arcs only; stop before capture clock expansions.

    Paths are diagnostic features. Complete endpoint STA remains the timing
    authority; a bounded report is never used to reconstruct total TNS.
    """
    paths = []
    current = None
    data_part = False
    report_hash = sha256(path)
    report_rank = 0
    with open(path, encoding='utf-8') as source:
        for line in source:
            if line.startswith('Startpoint: '):
                report_rank += 1
                current = {'startpoint':line[12:].strip(), 'arcs':[], 'cells':[],
                           'path_rank':report_rank, 'report_sha256':report_hash}
                data_part = True
            if current is None:
                continue
            if line.startswith('Endpoint: '):
                current['endpoint_description'] = line[10:].strip()
            if line.startswith('Path Group: '):
                current['group'] = line[12:].strip()
            if line.startswith('Path Type: '):
                current['mode'] = line[11:].strip()
            if 'data arrival time' in line:
                data_part = False
            match = SLACK.search(line)
            if match:
                current['slack_ns'] = float(match[1])
                if current['arcs']:
                    current['endpoint'] = current['arcs'][-1]['pin_name']
                    paths.append(current)
                current = None
                continue
            if not data_part:
                continue
            match = PIN.search(line)
            if match is None:
                continue
            pin_name, master = match.groups()
            instance = pin_name.rsplit('/',1)[0] if '/' in pin_name else None
            inst = data['instances'].get(instance)
            # Port timing points have no instance; preserve endpoint identity.
            if inst is None:
                if master not in ('in','out'):
                    raise ValueError('unknown native path instance: '+pin_name)
            elif inst['master'] != master:
                raise ValueError('native path/master mismatch: '+pin_name)
            values = line[:match.start()].split()
            if len(values) < 3:
                raise ValueError('missing native path slew/delay/arrival: '+pin_name)
            arc = {'pin_name':pin_name,'instance':instance,'master':master,
                   'slew_ns':float(values[-3]),'delay_ns':float(values[-2]),'arrival_ns':float(values[-1])}
            current['arcs'].append(arc)
            if inst is not None and not is_hbt(inst):
                if not current['cells'] or current['cells'][-1] != instance:
                    current['cells'].append(instance)
    return sorted(paths, key=lambda p:(p['slack_ns'], p['endpoint'], p['startpoint']))


def _descriptor(data, names, suffixes, family, reason, *, score=0, lane='wns', evidence=None):
    targets = {n:paired_master(data['instances'][n]['master'],suffixes) for n in sorted(set(names))}
    value = {'family':family,'targets':targets,'lane':lane,'lane_score':score,
             'rationale':reason,'source':'current_invocation_native_early_paths',
             'path_evidence':evidence or {}}
    token = digest(value)
    return {**value,'candidate_id':'c_'+token[:20],'descriptor_digest':token}


def path_segments(data, paths, *, eligible, suffixes, max_segment_cells=4, cap=512,
                  endpoint_slacks=None, source_candidate_id=None):
    """Bounded retention using endpoint incidence over every reported path.

    Path incidence is coverage pressure, not a prediction of timing gain.
    Complete current endpoint values replace rounded report slacks when given.
    Only descriptors that survive the bounded heap are materialized.
    """
    if cap <= 0:
        return []
    paths = [p for p in paths if p.get('mode') == 'max'
             and (endpoint_slacks is None or p['endpoint'] in endpoint_slacks)]
    slacks = {}
    for path in paths:
        endpoint = path['endpoint']
        value = endpoint_slacks[endpoint] if endpoint_slacks is not None else path['slack_ns']
        slacks[endpoint] = min(slacks.get(endpoint, float('inf')), value)
    endpoints = sorted(slacks)
    endpoint_index = {name: i for i, name in enumerate(endpoints)}
    cell_masks = defaultdict(int)
    cell_delays = defaultdict(float)
    for path in paths:
        bit = 1 << endpoint_index[path['endpoint']]
        for name in path['cells']:
            if name in eligible:
                cell_masks[name] |= bit
        for arc in path['arcs']:
            if arc['instance'] in eligible:
                cell_delays[arc['instance']] = max(cell_delays[arc['instance']], arc['delay_ns'])

    def incidence(mask):
        covered = {}
        while mask:
            bit = mask & -mask
            index = bit.bit_length() - 1
            name = endpoints[index]
            covered[name] = slacks[name]
            mask ^= bit
        return covered

    retained = {}
    heap = []
    for path in paths:
        sequence = path['cells']
        for start, name in enumerate(sequence):
            if name not in eligible:
                continue
            for size in range(1, max_segment_cells + 1):
                names = sequence[start:start + size]
                if len(names) != size or any(n not in eligible for n in names):
                    break
                key = tuple(sorted(set(names)))
                if key in retained:
                    continue
                mask = 0
                for n in key:
                    mask |= cell_masks[n]
                covered = incidence(mask)
                pressure = sum(max(0, -v) for v in covered.values())
                delay = max((cell_delays[n] for n in key), default=0)
                quality = (pressure, delay, -len(key), key)
                if len(heap) >= cap and quality <= heap[0][0]:
                    continue
                if len(heap) >= cap:
                    _, removed = heapq.heappop(heap)
                    del retained[removed]
                retained[key] = {'mask':mask, 'pressure':pressure, 'delay':delay,
                                 'path_rank':path.get('path_rank'), 'report_sha256':path.get('report_sha256')}
                heapq.heappush(heap, (quality, key))
    result = []
    for key, item in retained.items():
        covered = incidence(item['mask'])
        lane = 'tns' if sum(v < 0 for v in covered.values()) > 1 else 'wns'
        result.append(_descriptor(data, key, suffixes, 'path_boundary',
            'contiguous native data-path segment ranked by reported endpoint incidence',
            score=item['pressure'], lane=lane, evidence={
                'endpoint_slacks':covered, 'max_arc_delay_ns':item['delay'],
                'observation_candidate_id':source_candidate_id,
                'representative_path_rank':item['path_rank'], 'report_sha256':item['report_sha256'],
                'coverage_scope':'union of reported endpoint incidence on target cells',
                'current_complete_endpoint_join':endpoint_slacks is not None,
                'coverage_is_not_predicted_gain':True}))
    result.sort(key=lambda d:(-d['lane_score'], -d['path_evidence']['max_arc_delay_ns'],
                              len(d['targets']), d['candidate_id']))
    return result


def feedback_unions(data, records, residual_segments, *, baseline, suffixes, eligible,
                    beam=8, max_union_cells=16, cap=128):
    """Rebuild unions from B using this invocation's measured positive moves.

    Partners can address another current path or a residual competing branch.
    Shared nets are allowed, and gains are never added to predict a union.
    """
    from .large_parent_union import novel_partners
    if beam <= 0 or cap <= 0:
        return []
    positive = []
    for record in records:
        metrics = record.get('metrics',{})
        if record.get('status') != 'complete' or not record.get('physical_passed') or not record.get('timing_passed'):
            continue
        gains = [(metrics[k]-baseline[k])/abs(baseline[k]) if baseline[k]<0 else metrics[k]-baseline[k]
                 for k in ('setup_tns_ns','setup_wns_ns')]
        if max(gains) > 0:
            positive.append((max(gains),min(gains),record))
    positive.sort(key=lambda x:(-x[0],-x[1],x[2]['candidate_id']))
    parents = [r for _,_,r in positive[:beam]]
    seen = {tuple(sorted(r['descriptor']['targets'])) for r in records}
    result = []
    for parent in parents:
        for partner, names, limits in novel_partners(
                parent, parents, residual_segments, eligible=eligible, seen=seen,
                small_limit=max_union_cells, beam=beam):
            key = tuple(sorted(names))
            seen.add(key)
            result.append(_descriptor(data,names,suffixes,'residual_lns',
                'current measured positive move union with residual path/competing-branch alternative',
                score=partner.get('lane_score',0),lane=partner.get('lane','wns'),
                evidence={'current_seed_candidate_id':parent['candidate_id'],
                          'partner_descriptor_id':partner['candidate_id'],
                          **({'large_parent_union': limits} if limits is not None else {}),
                          'rebuild_from_fixed_B':True,'native_union_measurement_required':True}))
            if len(result)>=cap:
                return result
    return result
