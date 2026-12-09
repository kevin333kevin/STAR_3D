"""Bounded local HBT collision ejection, used only after original greedy fails.

Coordinates come from original coordinates, die edges and neighboring box edges.
There is no manufacturing grid and no electrical/netlist mutation. Each root
search has explicit finite limits, and all movement uses the original anchor.
"""
from __future__ import annotations
import copy

MAX_DEPTH = 16
MAX_LOCAL_HBTS = 32
MAX_SEARCH_NODES = 512
MAX_ROOT_CANDIDATES = 16


def within(box, die):
    return die[0] <= box[0] and die[1] <= box[1] and box[2] <= die[2] and box[3] <= die[3]


def overlaps(a, b, spacing):
    return a[0] < b[2]+spacing and b[0] < a[2]+spacing and a[1] < b[3]+spacing and b[1] < a[3]+spacing


def initial_conflicts(boxes, die, spacing):
    bad = {n for n,b in boxes.items() if not within(b,die)}
    active=[]
    for n in sorted(boxes,key=lambda n:(boxes[n][0],n)):
        b=boxes[n];active=[q for q in active if boxes[q][2]+spacing>b[0]]
        for q in active:
            if overlaps(b,boxes[q],spacing):bad.add(max(n,q))
        active.append(n)
    return bad


def nearby_candidates(name, boxes, anchors, die, spacing, budget):
    old=anchors[name];x0,y0=old[:2];w=old[2]-old[0];h=old[3]-old[1]
    xs={max(die[0],min(x0,die[2]-w))};ys={max(die[1],min(y0,die[3]-h))}
    nearby={n:b for n,b in boxes.items() if n!=name and b[0]<=x0+budget+w+spacing and b[2]>=x0-budget-spacing and b[1]<=y0+budget+h+spacing and b[3]>=y0-budget-spacing}
    for b in nearby.values():xs|={b[0]-spacing-w,b[2]+spacing};ys|={b[1]-spacing-h,b[3]+spacing}
    candidates=sorted((abs(x-x0)+abs(y-y0),x,y) for x in xs for y in ys if abs(x-x0)+abs(y-y0)<=budget and within([x,y,x+w,y+h],die))
    return [([x,y,x+w,y+h],distance) for distance,x,y in candidates],nearby


def solve_root(root, target, boxes, anchors, die, spacing, budget, limits):
    """Push only actual blockers of an explicitly moved HBT, with backtracking."""
    nodes=0
    def allowed(n,b):
        return within(b,die) and abs(b[0]-anchors[n][0])+abs(b[1]-anchors[n][1])<=budget
    def place(n,b,state,locked,depth,causes):
        nonlocal nodes
        if nodes>=limits['max_search_nodes']:return None
        nodes+=1
        if depth>limits['max_depth'] or not allowed(n,b):return None
        if n in locked:return None
        state={**state,n:b}
        if len(state)>limits['max_local_hbts']:return None
        locked=locked|{n}
        # After each recursively repaired blocker, re-evaluate collisions:
        # a sibling can move again but an ancestor cannot be displaced.
        while True:
            collisions=sorted(q for q,base in boxes.items() if q!=n and overlaps(b,state.get(q,base),spacing))
            if not collisions:return state,causes
            if any(q in locked for q in collisions):return None
            q=collisions[0];old=state.get(q,boxes[q]);w=old[2]-old[0];h=old[3]-old[1]
            proposals={(b[0]-spacing-w,old[1]),(b[2]+spacing,old[1]),(old[0],b[1]-spacing-h),(old[0],b[3]+spacing)}
            proposals=sorted(proposals,key=lambda xy:(abs(xy[0]-old[0])+abs(xy[1]-old[1]),abs(xy[0]-anchors[q][0])+abs(xy[1]-anchors[q][1]),xy))
            repaired=None
            for x,y in proposals:
                trial=[x,y,x+w,y+h]
                if not allowed(q,trial):continue
                why={k:set(v) for k,v in causes.items()};why.setdefault(q,set()).add(n)
                repaired=place(q,trial,state,locked,depth+1,why)
                if repaired is not None:break
            if repaired is None:return None
            state,causes=repaired
    result=place(root,target,{},set(),0,{root:set()})
    return result,nodes


def repair(data, budget_um=10, *, limits=None):
    controls={'max_depth':MAX_DEPTH,'max_local_hbts':MAX_LOCAL_HBTS,'max_search_nodes':MAX_SEARCH_NODES,'max_root_candidates':MAX_ROOT_CANDIDATES}
    controls.update(limits or {})
    spacing=data['dbu'];budget=round(budget_um*spacing);die=data.get('die',data['core']);die=[die[0]+spacing,die[1]+spacing,die[2]-spacing,die[3]-spacing]
    anchors={n:list(v['box']) for n,v in data['instances'].items() if v['master'] in {'HBT_BOTIN','HBT_TOPIN'}}
    boxes={n:list(b) for n,b in anchors.items()};bad=initial_conflicts(boxes,die,spacing);causes={};steps=[]
    for root in sorted(bad):
        # A prior necessary chain may already have repaired another root.
        if within(boxes[root],die) and all(n==root or not overlaps(boxes[root],b,spacing) for n,b in boxes.items()):continue
        candidates,nearby=nearby_candidates(root,boxes,anchors,die,spacing,budget)
        vacancy=next((box for box,_ in candidates if all(not overlaps(box,b,spacing) for b in nearby.values())),None)
        if vacancy is not None:
            boxes[root]=vacancy;causes.setdefault(root,set());steps.append({'root':root,'method':'same_greedy_vacancy','changed':[root]});continue
        chosen=None;used_nodes=0
        for target,_ in candidates[:controls['max_root_candidates']]:
            # A single node budget covers every candidate attempted for this root.
            remaining=controls['max_search_nodes']-used_nodes
            if remaining<=0:break
            found,nodes=solve_root(root,target,boxes,anchors,die,spacing,budget,{**controls,'max_search_nodes':remaining})
            used_nodes+=nodes
            if found is not None:chosen=found;break
        if chosen is None:raise ValueError(f'Bounded local HBT search failed for {root} within {budget_um} um; {used_nodes} nodes; no global infeasibility claim')
        placement,why=chosen
        boxes.update(placement)
        for n,parents in why.items():causes.setdefault(n,set()).update(parents)
        steps.append({'root':root,'method':'bounded_collision_chain','changed':sorted(placement),'search_nodes':used_nodes})
    if initial_conflicts(boxes,die,spacing):raise ValueError('Bounded local HBT plan leaves a geometry violation')
    result=copy.deepcopy(data);moves=[]
    for n in sorted(boxes):
        before,after=anchors[n],boxes[n]
        if before==after:continue
        distance=abs(after[0]-before[0])+abs(after[1]-before[1])
        if distance>budget:raise ValueError('HBT final displacement exceeds original-anchor cap: '+n)
        inst=result['instances'][n];dx=after[0]-before[0];dy=after[1]-before[1];inst['box']=after;inst['xy']=[inst['xy'][0]+dx,inst['xy'][1]+dy]
        moves.append({'name':n,'before_box':before,'after_box':after,'manhattan_um':distance/spacing,'initially_violating':n in bad,'necessary_chain_parents':sorted(causes.get(n,set())),'fallback':'bounded_local_HBT_collision_chain'})
    evidence={'algorithm':'original greedy first, then bounded local HBT collision chains','limits':controls,'initial_violation_targets':sorted(bad),'original_anchor_budget_um':budget_um,'steps':steps,'collateral_hbt_count':sum(not m['initially_violating'] for m in moves)}
    return result,moves,evidence
