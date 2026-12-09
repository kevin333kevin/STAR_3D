"""Bounded geometry-derived placement points and rectangle-clique assignment."""
import time
import warnings

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix

from .hbt_point_domains import generate_point_domains
from .hbt_grid import on_grid
def overlaps(a,b,spacing):
    return a[0]<b[2]+spacing and b[0]<a[2]+spacing and a[1]<b[3]+spacing and b[1]<a[3]+spacing


def solve_points(mobile,fixed,die,*,spacing,margin,budget,optional=(),max_blockers=8,
                 point_limit=128,time_limit=20,region_diversity=False,minimize_blockers=False):
    started=time.monotonic()
    optional=set(optional)
    # This bounded prototype handles the required uniform HBT master geometry.
    sizes={tuple(r['size']) for r in mobile.values()}
    if len(sizes)!=1:
        return {'status':'unsupported','reason':'nonuniform dimensions','placements':None}
    w,h=next(iter(sizes));sx=w+spacing;sy=h+spacing
    domain_result=generate_point_domains(mobile,fixed,die,spacing=spacing,margin=margin,
        budget=budget,point_limit=point_limit,region_diversity=region_diversity)
    if domain_result['status']!='ok':return domain_result
    domains=domain_result['domains']
    variables=[];by_name={};by_point={};moved=[]
    for name,points in sorted(domains.items()):
        by_name[name]=[]
        for point in points:
            i=len(variables);variables.append((name,point));by_name[name].append(i)
            by_point.setdefault(point,[]).append(i)
            if name in optional and list(point)!=mobile[name]['anchor']:moved.append(i)
    rows=[];lower=[];upper=[]
    def row(indices,lo,hi):
        rows.append(indices);lower.append(lo);upper.append(hi)
    for indices in by_name.values():row(indices,1,1)
    if moved:row(moved,-np.inf,max_blockers)
    # Expanded equal-size rectangles intersect iff HBT spacing is violated.
    # Any intersecting pair co-occurs at the larger left and bottom edges.
    # Each sweep set is a clique, hence a single occupancy inequality is exact.
    points=sorted(by_point);cliques=set()
    for x in sorted({p[0] for p in points}):
        active=sorted((p for p in points if p[0]<=x<p[0]+sx),key=lambda p:p[1])
        for y in sorted({p[1] for p in active}):
            group=tuple(sorted(p for p in active if p[1]<=y<p[1]+sy))
            if group:cliques.add(group)
    for group in sorted(cliques):
        indices=[i for p in group for i in by_point[p]]
        if len(indices)>1:row(indices,-np.inf,1)
    rr=[];cc=[]
    for j,indices in enumerate(rows):
        rr.extend([j]*len(indices));cc.extend(indices)
    matrix=coo_matrix((np.ones(len(rr)),(rr,cc)),shape=(len(rows),len(variables))).tocsc()
    objective=np.zeros(len(variables))
    if minimize_blockers:objective[moved]=1.
    model_seconds=time.monotonic()-started
    with warnings.catch_warnings(record=True) as recorded:
        result=milp(objective,integrality=np.ones(len(variables)),
            bounds=Bounds(0,1),constraints=LinearConstraint(matrix,lower,upper),
            options={'time_limit':time_limit,'threads':1,'mip_rel_gap':0.})
    placements=None;errors=[];moved_names=[]
    if result.x is not None:
        placements={}
        for (name,p),v in zip(variables,result.x):
            if v>.5:
                if name in placements:errors.append('multiple_points:'+name)
                placements[name]=list(p)
        if set(placements)!=set(mobile):errors.append('missing_assignment')
        boxes={}
        for name,(x,y) in placements.items():
            ax,ay=mobile[name]['anchor'];boxes[name]=[x,y,x+w,y+h]
            if abs(x-ax)+abs(y-ay)>budget:errors.append('budget:'+name)
            if not on_grid((x,y),mobile[name]):errors.append('manufacturing_grid:'+name)
            if x<die[0]+margin or y<die[1]+margin or x+w>die[2]-margin or y+h>die[3]-margin:errors.append('margin:'+name)
            for blocker,box in fixed.items():
                if overlaps(boxes[name],box,spacing):errors.append('fixed:'+name+':'+blocker)
        names=sorted(boxes)
        for i,a in enumerate(names):
            for b in names[i+1:]:
                if overlaps(boxes[a],boxes[b],spacing):errors.append('mobile:'+a+':'+b)
        moved_names=sorted(n for n in optional if placements.get(n)!=mobile[n]['anchor'])
        if len(moved_names)>max_blockers:errors.append('blocker_cap')
    return {'status':'feasible' if placements is not None and not errors else 'infeasible_in_sample' if result.status==2 else 'unknown',
        'scope_only':True,'finite_point_sample':True,'placements':placements,'geometry_errors':errors,
        'moved_optional':moved_names,'solver_status':int(result.status),'solver_message':result.message,
        'variables':len(variables),'constraints':len(rows),'unique_points':len(by_point),
        'point_limit_per_mobile':point_limit,'domain_counts':{n:len(p) for n,p in domains.items()},
        'region_diversity':region_diversity,
        'domain_region_counts':domain_result['domain_region_counts'],
        'origin_grid_enforced':True,
        'minimize_blockers':minimize_blockers,'optimal_in_sample':result.status==0,
        'model_seconds':model_seconds,'elapsed_s':time.monotonic()-started,'solver_time_limit_s':time_limit,
        'threads':1,'warnings':[str(w.message) for w in recorded]}
