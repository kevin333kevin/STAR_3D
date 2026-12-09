"""Independent legal slots and bounded augmenting paths to vacancies."""
from collections import defaultdict, deque
from .hbt_grid import on_grid
from .hbt_free_regions import free_regions
from .hbt_scope_extrema import exact_grid_extrema


def overlaps(a,b,s):
    return a[0]<b[2]+s and b[0]<a[2]+s and a[1]<b[3]+s and b[1]<a[3]+s


class Slots:
    def __init__(self,spacing,step):
        self.spacing=spacing;self.step=max(1,step);self.records={};self.bins=defaultdict(set)

    def nearby(self,box):
        ids=set();s=self.spacing;k=self.step
        for x in range((box[0]-s)//k,(box[2]+s)//k+1):
            for y in range((box[1]-s)//k,(box[3]+s)//k+1):ids.update(self.bins.get((x,y),()))
        return sorted(ids)

    def add(self,name,xy,size,source):
        box=[xy[0],xy[1],xy[0]+size[0],xy[1]+size[1]]
        if name in self.records:raise ValueError('duplicate slot')
        if any(overlaps(box,self.records[n]['box'],self.spacing) for n in self.nearby(box)):
            raise ValueError('initial or generated slots not independent')
        self.records[name]={'xy':list(xy),'size':list(size),'box':box,'source':source}
        k=self.step
        for x in range(box[0]//k,(box[2]-1)//k+1):
            for y in range(box[1]//k,(box[3]-1)//k+1):self.bins[x,y].add(name)


class VacancyRepair:
    def __init__(self,objects,slots,assignment,*,die,spacing,margin,budget,limits):
        self.objects=objects;self.die=die;self.spacing=spacing;self.margin=margin;self.budget=budget;self.limits=limits
        step=max(max(r['size']) for r in objects.values())+spacing
        self.slots=Slots(spacing,step)
        for n,s in slots.items():self.slots.add(n,s['xy'],s['size'],s.get('source','B'))
        self.assignment=dict(assignment);self.owners={s:n for n,s in assignment.items()}
        if len(self.owners)!=len(assignment):raise ValueError('initial slot assigned twice')
        for n,s in assignment.items():
            if not self.compatible(n,s):raise ValueError('unsupported initial slot assignment')
        self.extra_count=0;self.total_visits=0;self.traces=[];self.free_queries=0

    def compatible(self,name,slot):
        r=self.objects[name];s=self.slots.records[slot];x,y=s['xy'];w,h=r['size'];a,b=r['anchor'];d=self.die;m=self.margin
        return (w<=s['size'][0] and h<=s['size'][1] and abs(x-a)+abs(y-b)<=self.budget
            and on_grid([x,y],r) and x>=d[0]+m and y>=d[1]+m and x+w<=d[2]-m and y+h<=d[3]-m)

    def candidates(self,name):
        r=self.objects[name];ax,ay=r['anchor'];k=self.budget
        ids=self.slots.nearby([ax-k,ay-k,ax+k,ay+k])
        return sorted((s for s in ids if self.compatible(name,s)),
            key=lambda s:(s in self.owners,abs(self.slots.records[s]['xy'][0]-ax)+abs(self.slots.records[s]['xy'][1]-ay),s))

    def new_vacancy(self,name):
        if self.extra_count>=self.limits['max_extra_slots']:return None
        self.free_queries+=1;r=self.objects[name];ax,ay=r['anchor'];w,h=r['size'];k=self.budget;d=self.die;m=self.margin
        bounds=[max(d[0]+m,ax-k),max(d[1]+m,ay-k),min(d[2]-m-w,ax+k),min(d[3]-m-h,ay+k)]
        if bounds[0]>bounds[2] or bounds[1]>bounds[3]:return None
        envelope=[bounds[0],bounds[1],bounds[2]+w,bounds[3]+h]
        boxes=[self.slots.records[s]['box'] for s in self.slots.nearby(envelope)]
        regions=free_regions(r['anchor'],r['size'],bounds,boxes,self.spacing,k)
        choices=[]
        for rect in regions:
            e=exact_grid_extrema(rect,r['anchor'],r['origin_grid'],k)
            if e is not None:
                xy=e['nearest_other_axis'];choices.append((abs(xy[0]-ax)+abs(xy[1]-ay),xy,rect))
        if not choices:return None
        _,xy,rect=min(choices)
        slot='free_'+str(self.extra_count)
        while slot in self.slots.records:slot+='_'  # Plain identifiers only.
        self.slots.add(slot,xy,r['size'],{'kind':'exact_free_rectangle','rectangle':rect,'discovered_for':name})
        self.extra_count+=1
        return slot

    def commit(self,root,owner,destination,parents,visited):
        chain=[];current=owner
        while True:
            old=self.assignment.get(current)
            if old is not None:self.owners.pop(old)
            self.assignment[current]=destination;self.owners[destination]=current
            chain.append({'object':current,'from_slot':old,'to_slot':destination})
            if current==root:break
            current,destination=parents[current]
        trace={'root':root,'status':'assigned','chain':list(reversed(chain)),
               'displaced_owner_hops':len(chain)-1,'owner_visits':visited}
        self.traces.append(trace);return trace

    def insert(self,root):
        if root in self.assignment:raise ValueError('demand already assigned')
        if self.objects[root].get('fixed'):raise ValueError('cannot insert fixed unassigned object')
        queue=deque([(root,0)]);seen={root};parents={};visits=0;depth_pruned=0;discovery_limit=False
        while queue and visits<self.limits['owner_visits_per_demand'] and self.total_visits<self.limits['total_owner_visits']:
            owner,depth=queue.popleft();visits+=1;self.total_visits+=1
            candidates=self.candidates(owner)
            vacant=next((s for s in candidates if s not in self.owners),None)
            if vacant is None:vacant=self.new_vacancy(owner)
            if vacant is not None:return self.commit(root,owner,vacant,parents,visits)
            if depth>=self.limits['max_chain_depth']:
                depth_pruned+=1;continue
            for slot in candidates:
                child=self.owners.get(slot)
                if child is None or child in seen or self.objects[child].get('fixed'):continue
                if len(seen)>=self.limits['owner_visits_per_demand']:
                    discovery_limit=True;break
                seen.add(child);parents[child]=(owner,slot);queue.append((child,depth+1))
        trace={'root':root,'status':'bounded_no_vacancy_chain','owner_visits':visits,
            'owners_discovered':len(seen),'total_owner_visits':self.total_visits,
            'depth_pruned_owners':depth_pruned,'owner_discovery_limit_hit':discovery_limit,
            'global_visit_limit_hit':self.total_visits>=self.limits['total_owner_visits'],
            'extra_slot_limit_hit':self.extra_count>=self.limits['max_extra_slots'],
            'not_global_infeasibility':True}
        self.traces.append(trace);return trace

    def run(self,demands):
        # Rank using current geometric compatibility.
        ordered=sorted(demands,key=lambda n:(sum(not self.objects[self.owners[s]].get('fixed',False)
            if s in self.owners else 1 for s in self.candidates(n)),n))
        for name in ordered:
            trace=self.insert(name)
            if trace['status']!='assigned':
                return {'status':'bounded_no_vacancy_chain','failed':name,'completed_demands':len(self.traces)-1,
                    'pending_demands':len(ordered)-len(self.traces)+1,'traces':self.traces,'extra_slots':self.extra_count,
                    'total_owner_visits':self.total_visits,'free_region_queries':self.free_queries}
        return {'status':'assigned','placements':{n:list(self.slots.records[s]['xy']) for n,s in self.assignment.items()},
                'assignment':self.assignment,'traces':self.traces,'extra_slots':self.extra_count,
                'total_owner_visits':self.total_visits,'free_region_queries':self.free_queries}


def geometry_records(objects,placements,before_xy,dbu,affected):
    """Geometry-only ledger compatible with joint HBT readback records."""
    records={}
    for n,xy in placements.items():
        old=before_xy[n];r=objects[n]
        if n not in affected and xy==old:continue
        records[n]={'before_xy':list(old),'anchor_xy':list(r['anchor']),'after_xy':list(xy),
            'travel_um':sum(abs(a-b) for a,b in zip(old,xy))/dbu,
            'reference_displacement_um':sum(abs(a-b) for a,b in zip(r['anchor'],xy))/dbu,
            'role':'topology_affected' if n in affected else 'local_blocker',
            'reference':'fixed_B_origin' if r['reference']=='B' else 'original_algorithmic_anchor'}
    return records
