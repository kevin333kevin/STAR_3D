"""Current topology geometry adapter; no saved assignments/runtime seeds."""
from .inventory import is_hbt
from .hbt_phase_constraints import instance_grids
from .hbt_grid import on_grid
from .hbt_vacancy_chain import VacancyRepair,geometry_records


def check_repair_scope(before, after, plan, protected_hbts):
    touched = {e['hbt']['name'] for e in plan['edits'] if e.get('hbt')}
    touched.update(n for e in plan['edits'] for n in e.get('old_hbts', []))
    if touched & set(protected_hbts):
        raise ValueError('control-distribution HBT cannot enter topology repair scope')
    for data in (before, after):
        for n in touched:
            inst = data['instances'].get(n)
            if inst and (inst.get('dont_touch') or inst.get('status') in {'LOCKED', 'FIRM', 'COVER'}):
                raise ValueError('fixed HBT cannot enter topology repair scope')


def repair(before,after,plan,*,protected_hbts=(),budget_um=10,limits):
    check_repair_scope(before, after, plan, protected_hbts)
    hbts={n:i for n,i in after['instances'].items() if is_hbt(i)}
    originals={n:i for n,i in before['instances'].items() if is_hbt(i)}
    declared={e['hbt']['name']:e['hbt'] for e in plan['edits'] if e.get('hbt')}
    affected=set(declared)&set(hbts);protected=set(protected_hbts)
    phases=instance_grids(before,hbts,required=True)
    dbu=before['dbu'];budget=round(budget_um*dbu);die=before['die']
    slots={n:{'xy':i['xy'],'size':[i['box'][2]-i['box'][0],i['box'][3]-i['box'][1]],'source':'original_B'} for n,i in originals.items()}
    slots_by_xy={tuple(s['xy']):n for n,s in slots.items()}
    objects={};assignment={};demands=[]
    for n,i in hbts.items():
        old=originals.get(n);fixed=n in protected or i.get('dont_touch') or i.get('status') in {'LOCKED','FIRM','COVER'}
        if old is None and n not in declared:raise ValueError('new HBT lacks declared FIRST anchor')
        anchor=old['xy'] if old else declared[n]['xy']
        objects[n]={'anchor':list(anchor),'size':[i['box'][2]-i['box'][0],i['box'][3]-i['box'][1]],
            'origin_grid':phases[n],'fixed':bool(fixed),'reference':'B' if old else 'FIRST'}
        if old:
            slot=slots_by_xy.get(tuple(i['xy']))
            if slot is None:raise ValueError('current old HBT pose is not a retained legal B slot')
            # Direction replacement may change master. Only the current
            # physical size/phase and immutable original reference matter.
            fits=all(a<=b for a,b in zip(objects[n]['size'],slots[slot]['size'])) and on_grid(i['xy'],objects[n])
            if fits:assignment[n]=slot
            elif fixed:raise ValueError('fixed HBT incompatible with its current legal slot')
            else:demands.append(n)
        elif fixed:raise ValueError('new fixed HBT cannot be inserted through movable chain')
        else:demands.append(n)
    engine=VacancyRepair(objects,slots,assignment,die=die,spacing=dbu,margin=dbu,budget=budget,limits=limits)
    result=engine.run(demands)
    result.update(original_slot_count=len(slots),deleted_slot_vacancies=len(set(originals)-set(hbts)),
        demand_count=len(demands),limits=dict(limits),no_mover_admission_cap=True)
    if result['status']!='assigned':return result
    placements=result['placements']
    old_movers=[n for n in originals if n in placements and placements[n]!=originals[n]['xy']]
    scope=affected|set(old_movers)
    records=geometry_records(objects,placements,{n:i['xy'] for n,i in hbts.items()},dbu,scope)
    for n,r in records.items():
        r['budget_um']=budget_um
        r['role']='topology_affected' if n in affected else 'local_blocker'
        if n not in affected:r['inclusion_reason']={'kind':'bounded_augmenting_vacancy_chain'}
    working={n:dict(i) for n,i in after['instances'].items()}
    for n,xy in placements.items():
        w,h=objects[n]['size'];working[n]['xy']=list(xy);working[n]['box']=[xy[0],xy[1],xy[0]+w,xy[1]+h]
    return {**result,'instances':working,'hbts':records,'repair_scope':sorted(records),
        'expanded_blockers':sorted(set(old_movers)-affected),'old_hbt_movers':sorted(old_movers),
        'budget_um':budget_um,'grid_step_dbu':before['manufacturing_grid_dbu'],
        'method':'bounded_independent_slot_vacancy_chain',
        'extra_slot_records':{n:s for n,s in engine.slots.records.items() if s['source']!='original_B'}}
