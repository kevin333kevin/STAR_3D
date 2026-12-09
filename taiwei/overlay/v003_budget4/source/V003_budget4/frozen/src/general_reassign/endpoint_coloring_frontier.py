"""Bounded fixed-B whole-component frontier for endpoint tier coloring."""
from itertools import product
from .endpoint_coloring_helper import evaluate_context, _rank_beam

def components(context):
    allowed={v['name'] for v in context['variables']}
    groups={}
    driver_components={}
    for out in context['outputs']:
        key=out['group_key']; row=groups.setdefault(key, {'key':key,'outputs':[], 'names':set()})
        row['outputs'].append(out)
        row['names'].update(({out['driver']} if out['driver_movable'] else set()) | {r['name'] for r in out['receivers'] if r['movable_in_context']})
        driver_components.setdefault(out['driver'],set()).add(key)
    # Path report order, hence ordinary upstream/downstream stage adjacency.
    rows=list(groups.values())
    for row in rows:
        row['names'] &= allowed
        out=row['outputs'][0]
        row['shared_receivers']={r['name'] for r in out['receivers'] if any(k!=row['key'] for k in driver_components.get(r['name'],()))}
    return [r for r in rows if r['names']]

def patterns(component, held):
    """Absolute driver plus on-path/off-path receiver colors; whole-net join."""
    out=component['outputs'][0]; names=component['names']; driver=out['driver']
    receiver_by_name={r['name']:r for r in out['receivers'] if r['name'] in names}
    options={tuple((n,False) for n in sorted(names))}
    for driver_move in ([False,True] if driver in names and driver not in held else [False]):
        tier=out['paired_driver_tier'] if driver_move else out['driver_tier']
        # Each receiver class can stay at B, join driver, or leave driver.
        for shared_choice,other_choice in product(('B','near','remote'),repeat=2):
            assign={n:False for n in names}
            if driver in names: assign[driver]=driver_move
            valid=True
            for n,r in receiver_by_name.items():
                choice=shared_choice if n in component['shared_receivers'] else other_choice
                value=False if choice=='B' else ((r['before_tier']!=tier) if choice=='near' else (r['before_tier']==tier))
                if n in held and value:valid=False;break
                if n==driver and value!=driver_move:valid=False;break
                assign[n]=value
            if valid:options.add(tuple(sorted(assign.items())))
    # 2*3*3 <=18 before duplicate collapse; explicit per-state cap16.
    return sorted(options,key=lambda p:(sum(v for _,v in p),p))[:16]

def solve_role(context,role,limits):
    groups=components(context);anchors=set(context['anchors']);held=anchors if role=='held_anchor' else set()
    cap=int(limits['states_per_role']);width=int(limits['beam_width']);maxmoves=int(limits['max_moves'])
    empty=frozenset();cache={empty:evaluate_context(context,empty)};charged=1
    beam=[({},empty,cache[empty])];rejected_unknown=0;rejected_conflict=0;depths=[];archive=[]
    for i,component in enumerate(groups):
        choices=patterns(component,held)
        grant=max(0,(cap-charged)//max(1,len(groups)-i));start=charged
        candidates=[];seen=set();exhausted=False
        # Pattern rounds avoid first parent monopolizing the layer grant.
        for choice in choices:
            assignment=dict(choice)
            for decided,moved,old_eval in beam:
                if any(n in decided and decided[n]!=v for n,v in choice):rejected_conflict+=1;continue
                full={**decided,**assignment};new=frozenset(n for n,v in full.items() if v)
                if len(new)>maxmoves:continue
                state_key=tuple(sorted(full.items()))
                if state_key in seen:continue
                if new not in cache:
                    if charged-start>=grant:exhausted=True;continue
                    cache[new]=evaluate_context(context,new);charged+=1
                evaluation=cache[new]
                stage_ids={o['stage_id'] for o in component['outputs']}
                if any(not s['supported'] for s in evaluation['stage_results'] if s['stage_id'] in stage_ids):rejected_unknown+=1;continue
                seen.add(state_key);candidates.append((full,new,evaluation))
        if not candidates:break
        # Same exact endpoint score and same beam width; shared-cell assignments
        # survive until all incident components have been processed.
        ranked=_rank_beam([(e,(d,m)) for d,m,e in candidates],width)
        beam=[(d,m,e) for e,(d,m) in ranked]
        depths.append({'component':component['key'],'states_charged':charged-start,'candidates':len(candidates),'pattern_count':len(choices),'budget_truncated':exhausted})
    complete=len(depths)==len(groups)
    if complete:
        archive=[(e,m) for d,m,e in beam if m and (role!='joint_release' or not anchors or m&anchors)]
    archive=_rank_beam(archive,int(limits['retained_states']))
    alternatives=[{'map':sorted(m),'evaluation':e}for e,m in archive]
    return {'role':role,'anchors_held':sorted(held),'alternatives':alternatives,'best_map':alternatives[0]['map'] if alternatives else [],'best_evaluation':alternatives[0]['evaluation'] if alternatives else cache[empty], 'states_charged':charged,'state_cap':cap,'all_children_charged':True,'frontier_complete':complete,'components':len(groups),'depths':depths,'rejected_unknown_component_states':rejected_unknown,'shared_assignment_conflicts':rejected_conflict}
