"""Shared pure point-scope geometry and original ordered optional selection.

No manufacturing samples, solver or repair calls. Reachable-conflict witnesses
are the original algebraic diagnostics, not legal-placement candidates.
"""
from collections import defaultdict


def overlaps(a,b,spacing):
    return a[0]<b[2]+spacing and b[0]<a[2]+spacing and a[1]<b[3]+spacing and b[1]<a[3]+spacing


def reachable_conflict(record, box, die, margin, spacing, budget):
    ax,ay=record['anchor'];w,h=record['size']
    lx=max(die[0]+margin,ax-budget,box[0]-spacing-w+1)
    ly=max(die[1]+margin,ay-budget,box[1]-spacing-h+1)
    ux=min(die[2]-margin-w,ax+budget,box[2]+spacing-1)
    uy=min(die[3]-margin-h,ay+budget,box[3]+spacing-1)
    if lx>ux or ly>uy:return None
    x=min(max(ax,lx),ux);y=min(max(ay,ly),uy)
    travel=abs(x-ax)+abs(y-ay)
    return {'xy_dbu':[x,y],'reference_L1_dbu':travel} if travel<=budget else None


def point_scope_inputs(before, hbts, proposed, masters):
    """Original point-path anchors/sizes and fixed current boxes, unchanged."""
    affected=set(proposed)&set(hbts)
    mobile={};fixed={}
    for name,inst in hbts.items():
        m=masters[inst['master']]
        if name in affected:
            if inst.get('dont_touch') or inst.get('status') in {'LOCKED','FIRM','COVER'}:
                raise ValueError('fixed HBT cannot enter point repair scope')
            anchor=before['instances'][name]['xy'] if name in before['instances'] else proposed[name]['xy']
            mobile[name]={'anchor':list(anchor),'size':[int(m['width']),int(m['height'])]}
        else:fixed[name]=inst['box']
    return mobile,fixed


def select_optional(before,hbts,mobile,fixed,*,die,margin,spacing,budget,limit=32,protected_hbts=()):
    """Original role, rank and witness semantics; spatial pruning only.

    Fixed-box index prunes impossible incidences. Ranking distance is still
    minimum over ALL mandatory anchors, not merely the reachable subset.
    Caller supplies immutable native integer DBU records. No B-pose equality
    requirement is added to existing retained-blocker eligibility.
    """
    protected=set(protected_hbts)
    eligible={n:box for n,box in fixed.items() if n in before['instances']
        and n not in protected and not hbts[n].get('dont_touch')
        and hbts[n].get('status') not in {'LOCKED','FIRM','COVER'}}
    if not mobile or not eligible:return [],{}
    step=max(1,2*budget+spacing+max(max(r['size']) for r in mobile.values()))
    bins=defaultdict(list)
    for name,box in eligible.items():
        for x in range(box[0]//step,box[2]//step+1):
            for y in range(box[1]//step,box[3]//step+1):bins[x,y].append(name)
    conflicts=defaultdict(list);witnesses=defaultdict(list)
    for target,record in mobile.items():
        ax,ay=record['anchor'];w,h=record['size']
        near=set()
        for x in range((ax-budget-spacing)//step,(ax+budget+w+spacing)//step+1):
            for y in range((ay-budget-spacing)//step,(ay+budget+h+spacing)//step+1):
                near.update(bins.get((x,y),()))
        for name in near:
            box=eligible[name]
            if overlaps([ax,ay,ax+w,ay+h],box,spacing):conflicts[name].append(target)
            witness=reachable_conflict(record,box,die,margin,spacing,budget)
            if witness is not None:witnesses[name].append({'affected_hbt':target,**witness})
    ranked=[];reasons={}
    for name,values in witnesses.items():
        box=eligible[name]
        distance=min(abs(box[0]-r['anchor'][0])+abs(box[1]-r['anchor'][1]) for r in mobile.values())
        witness=min(values,key=lambda r:(r['reference_L1_dbu'],r['affected_hbt']))
        ranked.append(((not bool(conflicts[name]),-len(conflicts[name]),distance,name),name))
        reasons[name]={'kind':'actual_reachable_affected_conflict',
            'anchor_conflicts':sorted(conflicts[name]),'witness':witness}
    optional=[name for _,name in sorted(ranked)[:int(limit)]]
    return optional,reasons


def optional_mobile(before,fixed,optional):
    """Immutable B reference plus actual current extent for optional owners."""
    return {n:{'anchor':list(before['instances'][n]['xy']),
               'size':[fixed[n][2]-fixed[n][0],fixed[n][3]-fixed[n][1]]} for n in optional}
