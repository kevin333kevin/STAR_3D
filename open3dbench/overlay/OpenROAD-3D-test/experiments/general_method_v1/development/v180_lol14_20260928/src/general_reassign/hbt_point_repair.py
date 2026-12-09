"""Geometry-only fallback after bounded joint HBT search exhaustion."""
from itertools import combinations

from .inventory import is_hbt
from .hbt_point_assignment import solve_points, overlaps
from .hbt_optional_scope import reachable_conflict, point_scope_inputs, select_optional


def components(mobile,budget,spacing):
    boxes={n:[r['anchor'][0]-budget,r['anchor'][1]-budget,
              r['anchor'][0]+budget+r['size'][0],r['anchor'][1]+budget+r['size'][1]]
           for n,r in mobile.items()}
    adj={n:[] for n in mobile}
    for a,b in combinations(mobile,2):
        if overlaps(boxes[a],boxes[b],spacing):adj[a].append(b);adj[b].append(a)
    remaining=set(mobile);parts=[]
    while remaining:
        first=min(remaining);remaining.remove(first);part=[first]
        for a in part:
            for b in adj[a]:
                if b in remaining:remaining.remove(b);part.append(b)
        parts.append(sorted(part))
    return sorted(parts,key=lambda p:(-len(p),p))


def repair(before,after,plan,*,budget_um=10,max_blockers=8,protected_hbts=(),config=None):
    config=config or {}
    dbu=int(before['dbu']);budget=round(budget_um*dbu);die=before['die']
    protected=set(protected_hbts)
    working={n:dict(i) for n,i in after['instances'].items()}
    hbts={n:i for n,i in working.items() if is_hbt(i)}
    from .hbt_phase_constraints import instance_grids
    proposed={e['hbt']['name']:e['hbt'] for e in plan['edits'] if e.get('hbt')}
    affected=set(proposed)&set(hbts)
    touched=affected|{n for e in plan['edits'] for n in e.get('old_hbts',[])}
    if touched&protected:raise ValueError('control-distribution HBT cannot enter topology repair scope')
    masters=after.get('masters',before['masters'])
    mobile,fixed=point_scope_inputs(before,hbts,proposed,masters)
    if not affected:
        return {'instances':working,'hbts':{},'budget_um':budget_um,'grid_step_dbu':before.get('manufacturing_grid_dbu'),
                'repair_scope':[],'expanded_blockers':[],'method':'geometry_diverse_point_assignment'}
    manufacturing_phases=instance_grids(before,hbts,required=True)
    optional,reasons=select_optional(before,hbts,mobile,fixed,die=die,
        margin=dbu,spacing=dbu,budget=budget,
        limit=int(config.get('optional_pool_limit',32)),protected_hbts=protected)
    for name in optional:
        box=fixed.pop(name)
        mobile[name]={'anchor':list(before['instances'][name]['xy']),'size':[box[2]-box[0],box[3]-box[1]]}
    for name,record in mobile.items():
        record['origin_grid']=manufacturing_phases[name]
    parts=components(mobile,budget,dbu)
    reports=[];placements={};moved=[]
    diagnostics={'optional_pool':optional,'component_sizes':[len(p) for p in parts],
                 'component_reports':reports,'global_blocker_cap':max_blockers,
                 'search_scope':'bounded_point_pool'}
    def fail(message):
        diagnostics['completed_component_moved_blockers']=len(moved)
        error=ValueError(message)
        error.point_repair_details=diagnostics
        raise error
    if len(parts)>int(config.get('max_components',8)):
        fail('HBT point repair exhausted component-count resource bound')
    solver_remaining=float(config.get('solver_seconds_total',80))
    for part in parts:
        diagnostics['active_component_members']=part
        if len(part)>int(config.get('max_component_mobile',64)):
            fail('HBT point repair exhausted component-size resource bound')
        if solver_remaining<=0:fail('HBT point repair exhausted solver-time resource bound')
        limit=min(float(config.get('solver_seconds_per_component',20)),solver_remaining)
        local_optional=set(optional)&set(part)
        result=solve_points({n:mobile[n] for n in part},fixed,die,spacing=dbu,margin=dbu,budget=budget,
            optional=local_optional,max_blockers=max_blockers-len(moved),
            point_limit=int(config.get('point_limit_per_mobile',128)),time_limit=limit,
            region_diversity=True,minimize_blockers=True)
        solver_remaining-=max(0,result.get('elapsed_s',0)-result.get('model_seconds',0))
        reports.append({**{k:v for k,v in result.items() if k!='placements'},
                        'members':part,'remaining_blocker_cap':max_blockers-len(moved)})
        if result['status']!='feasible':
            fail('HBT point repair bounded failure: '+result['status'])
        placements.update(result['placements']);moved.extend(result['moved_optional'])
    assert len(moved)<=max_blockers
    scope=affected|set(moved);records={}
    for name in sorted(scope):
        current=list(hbts[name]['xy']);xy=placements[name];ax,ay=mobile[name]['anchor'];w,h=mobile[name]['size']
        working[name]['xy']=xy;working[name]['box']=[xy[0],xy[1],xy[0]+w,xy[1]+h]
        records[name]={'before_xy':current,'anchor_xy':[ax,ay],'after_xy':xy,
            'travel_um':(abs(current[0]-xy[0])+abs(current[1]-xy[1]))/dbu,
            'reference_displacement_um':(abs(ax-xy[0])+abs(ay-xy[1]))/dbu,
            'budget_um':budget_um,'role':'topology_affected' if name in affected else 'local_blocker',
            'reference':'fixed_B_origin' if name in before['instances'] else 'original_algorithmic_anchor'}
        if name in moved:records[name]['inclusion_reason']=reasons[name]
    return {'instances':working,'hbts':records,'budget_um':budget_um,'grid_step_dbu':before['manufacturing_grid_dbu'],
        'method':'geometry_diverse_point_assignment','finite_geometry_point_sample':True,
        'repair_scope':sorted(scope),'expanded_blockers':sorted(moved),'optional_pool':optional,
        'optional_pool_reasons':{n:reasons[n] for n in optional},'component_reports':reports,
        'solver_seconds_total_limit':config.get('solver_seconds_total',80),
        'global_blocker_cap':max_blockers,'point_limit_per_mobile':config.get('point_limit_per_mobile',128)}
