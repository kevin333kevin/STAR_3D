"""B-rooted alternating stage partitions over native paths.

Realize complete candidates with topology updates, capacity compensation,
legalization, and native timing evaluation.
"""
from collections import defaultdict, deque

from general_reassign.common import digest
from general_reassign.inventory import component_groups, tier, HBT_MASTERS
from general_reassign.topology import paired_master
from general_reassign.stage_exposure import NativeStageExposure


def select_representative_segments(pool, lengths, representative_count, cap):
    """Reserve each available representative/length before global filling.

    A shared exact-pin segment occupies one slot and retains all source rows.
    Per-source exposure, not the maximum across other paths, ranks its slot.
    """
    def key(row):
        return tuple((s['input_pin'], s['output_pin']) for s in row['stages'])
    def original_order(row):
        return (-row['max_exposure'], -sum(row['endpoint_debts'].values()),
                tuple(s['output_pin'] for s in row['stages']))
    selected, seen = [], set()
    def admit(row):
        identity = key(row)
        if identity not in seen and len(selected) < cap:
            seen.add(identity)
            selected.append(row)
    for size in lengths:
        for rank in range(representative_count):
            available = [r for r in pool if r['size'] == size and rank in r['representatives']]
            if available:
                admit(min(available, key=lambda r: (
                    -r['representatives'][rank]['exposure'], original_order(r))))
    # Fill the unchanged length-round-robin global exposure ranking.
    by_size = {size: deque(sorted((r for r in pool if r['size'] == size),
                                  key=original_order)) for size in lengths}
    while any(by_size.values()) and len(selected) < cap:
        for size in lengths:
            if by_size[size]:
                admit(by_size[size].popleft())
            if len(selected) >= cap:
                break
    return selected


def generate_path_partition_descriptors(data, paths, endpoint_slacks, eligible,
                                        suffixes, options, control_terminals=()):
    """Emit absolute-tier and B-relative parity partitions for stage segments.

    Defaults: 8 representative paths, lengths 4/8/16, 24 distinct segments,
    64 descriptors. Reserve representative/length slots before global filling.
    """
    def bound(key, default, maximum):
        value=int(options.get(key,default))
        if not 1 <= value <= maximum:raise ValueError('invalid '+key)
        return value
    path_cap=bound('representative_budget',8,64)
    segment_cap=bound('segment_cap',24,256)
    descriptor_cap=bound('descriptor_cap',64,1024)
    lengths=sorted(set(int(n) for n in options.get('segment_lengths',(4,8,16))))
    if not lengths or any(n<2 or n>32 for n in lengths):raise ValueError('invalid segment lengths')
    slacks=endpoint_slacks.get('max',endpoint_slacks)
    observed=NativeStageExposure(paths,{'max':slacks},data,control_terminals=control_terminals,
        observation_id='fixed_B',path_observation_id='fixed_B',endpoint_observation_id='fixed_B')
    movable={}
    for name in set(eligible):
        inst=data['instances'].get(name,{})
        master=inst.get('master','');dest=paired_master(master,suffixes)
        if (master in HBT_MASTERS or inst.get('sequential') or inst.get('block') or inst.get('dont_touch')
                or inst.get('status') in {'LOCKED','FIRM','COVER'}):continue
        if dest is not None and dest in data['masters']:movable[name]=dest
    # Match stage adjacency only across explicit HBT-connected physical nets.
    pin_group={}
    for group in component_groups(data):
        if any(data['nets'][n]['sigtype']!='SIGNAL' for n in group['nets']):continue
        for p in group['endpoints']:
            if p['kind']=='I':pin_group[p['name']+'/'+p['pin']]=group['key']
    # One representative per native first ordinary stage before second paths
    # from that same launch distribution. Names are only topology identities.
    buckets=defaultdict(list)
    for endpoint,tags in observed.paths.items():
        for rows in tags:
            buckets[rows[0]['input_pin']].append((slacks[endpoint],endpoint,rows))
    for bucket in buckets.values():bucket.sort(key=lambda x:(x[0],x[1],tuple(r['output_pin']for r in x[2])))
    roots=sorted(buckets,key=lambda k:(buckets[k][0][0],k));representatives=[]
    while roots and len(representatives)<path_cap:
        remaining=[]
        for root in roots:
            representatives.append(buckets[root].pop(0))
            if buckets[root]:remaining.append(root)
            if len(representatives)>=path_cap:break
        roots=remaining
    pool={}
    for representative_rank,(slack,endpoint,rows) in enumerate(representatives):
        den=sum(r['delay_ns'] for r in rows)
        runs=[];run=[]
        for row in rows:
            legal=row['instance'] in movable
            joined=(not run or pin_group.get(run[-1]['output_pin']) is not None and
                    pin_group.get(run[-1]['output_pin'])==pin_group.get(row['input_pin']))
            if not legal or not joined:
                if run:runs.append(run)
                run=[]
            if legal:run.append(row)
        if run:runs.append(run)
        for run in runs:
            for size in lengths:
                for start in range(max(0,len(run)-size+1)):
                    segment=run[start:start+size]
                    names=[r['instance']for r in segment]
                    if len(set(names))!=size:continue
                    key=tuple((r['input_pin'],r['output_pin'])for r in segment)
                    row=pool.setdefault(key,{'stages':segment,'size':size,'endpoint_debts':{},'max_exposure':0.,'representatives':{}})
                    row['endpoint_debts'][endpoint]=-slack
                    exposure=sum(r['delay_ns']for r in segment)/den
                    row['max_exposure']=max(row['max_exposure'],exposure)
                    row['representatives'][representative_rank]={'endpoint':endpoint,'exposure':exposure}
    segments=select_representative_segments(list(pool.values()),lengths,len(representatives),segment_cap)
    groups=[]
    for segment in segments:
        stages=segment['stages'];names=[r['instance']for r in stages]
        before=[tier(data['instances'][n]['master'],suffixes)for n in names]
        variants=[]
        for kind in ('absolute_alternation','relative_parity_flip'):
            for phase in (0,1):
                after=[('bottom' if (i+phase)%2==0 else 'upper') if kind=='absolute_alternation'
                       else ('upper' if t=='bottom' else 'bottom') if i%2==phase else t
                       for i,t in enumerate(before)]
                targets={n:movable[n]for n,t,u in zip(names,before,after)if t!=u}
                if not targets:continue
                changed=[i for i,n in enumerate(names)if n in targets]
                edges=[{'driver_pin':stages[i]['output_pin'],'receiver_pin':stages[i+1]['input_pin'],
                        'component':pin_group[stages[i]['output_pin']],
                        'before_cross_tier':before[i]!=before[i+1],
                        'after_cross_tier':after[i]!=after[i+1]} for i in range(len(names)-1)]
                evidence={'pattern':kind,'phase':phase,'segment_cells':names,'segment_size':len(names),
                    'source_endpoints':sorted(segment['endpoint_debts']),
                    'representative_coverage':[{'rank':rank,**source} for rank,source in sorted(segment['representatives'].items())],
                    'before_tiers':before,'after_tiers':after,'path_edge_partitions':edges,
                    'new_cross_tier_path_edges':sum(not e['before_cross_tier'] and e['after_cross_tier']for e in edges),
                    'removed_cross_tier_path_edges':sum(e['before_cross_tier'] and not e['after_cross_tier']for e in edges),
                    'retained_cross_tier_path_edges':sum(e['before_cross_tier'] and e['after_cross_tier']for e in edges),
                    'equivalent_to_contiguous_all_flip':changed==list(range(min(changed),max(changed)+1)),
                    'max_observed_ordinary_stage_exposure':segment['max_exposure'],
                    'exposure_is_not_gain':True,'edge_count_is_not_full_HBT_count':True,
                    'capacity_compensation_pending':True,'complete_native_transaction_required':True,
                    'fixed_B_reconstruction':True}
                value={'family':'path_partition','targets':targets,
                    'lane':'tns' if len(segment['endpoint_debts'])>1 else 'wns',
                    'lane_score':sum(segment['endpoint_debts'].values()),
                    'source':'current_invocation_validated_native_ordinary_stages',
                    'rationale':'bounded absolute or B-relative alternating stage partition',
                    'path_partition_evidence':evidence}
                token=digest(value);variants.append({**value,'candidate_id':'c_'+token[:20],'descriptor_digest':token})
        groups.append(deque(variants))
    # First pattern per segment precedes later patterns so descriptor cap does
    # not silently eliminate every longer segment selected above.
    result=[];seen=set()
    while any(groups) and len(result)<descriptor_cap:
        for group in groups:
            while group:
                desc=group.popleft();key=tuple(sorted(desc['targets'].items()))
                if key in seen:continue
                seen.add(key);result.append(desc);break
            if len(result)>=descriptor_cap:break
    return result
