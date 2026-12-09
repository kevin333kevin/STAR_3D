"""Strict tier-aware physical gates and bounded geometry-only local legalization.
No logical normalization, no global placement, no manufacturing grid.
"""
from __future__ import annotations
import copy, importlib.util, json, math, re, shlex, shutil, subprocess
from pathlib import Path
from collections import defaultdict
HERE=Path(__file__).resolve().parent
TREE=HERE.parents[1]
ROOT=TREE.parent
OLD=TREE/'experiments/cell_reassignment_0901_20_method_test'
_spec=importlib.util.spec_from_file_location('inventory_reader',OLD/'repair_hbt_20260906/tools/normalize_hbts.py')
reader=importlib.util.module_from_spec(_spec); _spec.loader.exec_module(reader)
tier=reader.tier
is_hbt=lambda v:v['master'] in {'HBT_BOTIN','HBT_TOPIN'}

def defaults(binary,image):
    if binary is None or image is None:
        import runtime
        binary=binary or runtime.BINARY; image=image or runtime.IMAGE
    return Path(binary).resolve(),image

def run(odb,workspace,binary=None,image=None,apply=None):
    binary,image=defaults(binary,image); odb=Path(odb).resolve(); workspace=Path(workspace).resolve(); workspace.mkdir(parents=True,exist_ok=True)
    if apply is not None:(workspace/'apply.tcl').write_text(apply)
    args=['docker','run','--rm','--entrypoint','/bin/bash','-v',f'{TREE}:/work:ro','-v',f'{odb.parent}:/input:ro','-v',f'{workspace}:/output:rw']
    env={'NORMALIZE_INPUT':'/input/'+odb.name,'NORMALIZE_ACTION':'apply' if apply is not None else 'dump','NORMALIZE_PLAN':'/output/apply.tcl','NORMALIZE_OUTPUT':'/output/result.odb'}
    for k,v in env.items():args+=['-e',k+'='+v]
    args+=[image,'-lc',shlex.join(['/work/'+str(binary.relative_to(TREE)),'-no_init','-no_splash','-exit','/work/'+str((HERE/'physical_inventory.tcl').relative_to(TREE))])]
    p=subprocess.run(['sg','docker','-c',shlex.join(args)],text=True,capture_output=True,timeout=600)
    (workspace/('apply.log' if apply is not None else 'inventory.log')).write_text(p.stdout+p.stderr)
    if p.returncode:raise RuntimeError((p.stdout+p.stderr)[-3500:])
    data=reader.parse_inventory(p.stdout); data['row_details']=[]; data['master_details']={}
    for line in p.stdout.splitlines():
        f=line.split('\t'); unhex=lambda v:bytes.fromhex(v).decode()
        if f[0]=='DIE':data['die']=list(map(int,f[1:]))
        if f[0]=='ROW':data['row_details'].append(dict(name=unhex(f[1]),site=unhex(f[2]),box=list(map(int,f[3:7])),xy=list(map(int,f[7:9])),spacing=int(f[9]),orient=f[10],width=int(f[11]),height=int(f[12]),symx=f[13] in ('1','true'),symy=f[14] in ('1','true'),symr90=f[15] in ('1','true')))
        if f[0]=='MASTER':data['master_details'][unhex(f[1])]=dict(width=int(f[2]),height=int(f[3]),site=unhex(f[4]),symx=f[5] in ('1','true'),symy=f[6] in ('1','true'),symr90=f[7] in ('1','true'))
    return data

def inventory(odb,workspace,binary=None,image=None):return run(odb,workspace,binary,image)

def capacity_source(design):
    p=ROOT/'Place-LoL/binaries/converted_input/default'/f'{design}.input'
    s=p.read_text(); limits={t:float(re.search(k+r'\s+(\S+)',s)[1])/100 for t,k in [('upper','TopDieMaxUtil'),('bottom','BottomDieMaxUtil')]}
    return {'path':str(p),'sha256':reader.file_hash(p),'limits':limits,'terminal_records':re.findall(r'^Terminal\w+[^\n]*',s,re.M)}

def orientations(base,symx,symy):
    allowed={base}
    if symy:allowed|={{'R0':'MY','MY':'R0','MX':'R180','R180':'MX'}.get(o,o) for o in list(allowed)}
    if symx:allowed|={{'R0':'MX','MX':'R0','MY':'R180','R180':'MY'}.get(o,o) for o in list(allowed)}
    return allowed

def legal_orientations(master,row):
    # LEF 5.8 Example 1-26: SITE Y + MACRO XY -> N/FN in N rows,
    # FS/S in FS rows. Macro symmetry alone never overrides site symmetry.
    return orientations('R0',master['symx'],master['symy']) & orientations(row['orient'],row['symx'],row['symy'])

def row_fits(data,v,r):
    m=data['master_details'][v['master']]; b=v['box']; pitch=r['spacing']
    if m['site']!=r['site'] or b[1]!=r['box'][1] or b[3]>r['box'][3]:return False
    if b[0]<r['box'][0] or b[2]>r['box'][2] or (b[0]-r['xy'][0])%pitch:return False
    return v['orient'] in legal_orientations(m,r)

def seed_orientations(data):
    result=copy.deepcopy(data);changes=[];rows=defaultdict(list)
    for r in data['row_details']:rows[r['box'][1]].append(r)
    for n,v in result['instances'].items():
        if is_hbt(v) or not v['type'].startswith('CORE'):continue
        matching=rows[v['box'][1]]
        if any(row_fits(result,v,r) for r in matching):continue
        if v['status'] in ('FIRM','LOCKED','COVER'):raise ValueError('Illegal fixed orientation '+n)
        old=v['orient'];selected=None
        for r in matching:
            allowed=legal_orientations(result['master_details'][v['master']],r)
            for orient in sorted(allowed,key=lambda o:(o!=r['orient'],o)):
                candidate={**v,'orient':orient}
                if row_fits(result,candidate,r):selected=orient;break
            if selected is not None:break
        if selected is None:raise ValueError('Seed has non-orientation row/site violation '+n)
        v['orient']=selected;changes.append({'name':n,'before_orient':old,'after_orient':selected,'xy':list(v['xy']),'manhattan_um':0})
    return result,changes

def topology(data,clock_nets):
    errors=[]; exceptions=[]; hbts=set(data['hbt_pins']); groups,orphans=reader.components(data)
    for h in orphans:errors.append({'kind':'hbt_topology','name':h,'detail':'orphan'})
    for key,g in groups.items():
        clocks=sorted(set(g['nets'])&set(clock_nets)); ports=sorted(p['name'] for p in g['endpoints'] if p['kind']=='B')
        c=bool(clocks)
        if c or ports:exceptions.append({'nets':g['nets'],'reason':'exact_SDC_clock_root' if clocks else 'ODB_CLOCK_sigtype' if c else 'ODB_BTerm_input_model_exception','clock_roots':clocks,'ports':ports})
        tiers={tier(data['instances'][p['name']]['master']) for p in g['endpoints'] if p['kind']=='I'}
        if not(c or ports) and tiers=={'bottom','upper'} and len(g['hbts'])!=1:errors.append({'kind':'hbt_topology','net':key,'detail':'internal_cross_tier_requires_one_HBT','count':len(g['hbts'])})
        if not(c or ports) and len(tiers)==1 and g['hbts']:errors.append({'kind':'hbt_topology','net':key,'detail':'redundant_internal_HBT'})
        for n in g['nets']:
            pins=data['nets'][n]['pins']; ts={tier(data['instances'][p['name']]['master']) for p in pins if p['kind']=='I' and p['name'] not in hbts}
            if not(c or ports) and len(ts)>1:errors.append({'kind':'hbt_topology','net':n,'detail':'direct_internal_cross_tier'})
        drivers=[p for p in g['endpoints'] if (p['kind']=='I' and p['io']=='OUTPUT') or (p['kind']=='B' and p['io']=='INPUT')]
        if not(c or ports) and g['hbts'] and len(drivers)!=1:errors.append({'kind':'hbt_topology','net':key,'detail':'internal_net_requires_one_real_driver','count':len(drivers)})
        for h in g['hbts']:
            if not(c or ports) and len(drivers)==1:
                driver_tier=tier(data['instances'][drivers[0]['name']]['master'])
                expected_master='HBT_BOTIN' if driver_tier=='bottom' else 'HBT_TOPIN'
                if data['instances'][h]['master']!=expected_master:errors.append({'kind':'hbt_topology','name':h,'detail':'wrong_driver_direction'})
            pins=data['hbt_pins'][h]; master=data['instances'][h]['master']; exp={'BOT':'INPUT','TOP':'OUTPUT'} if master=='HBT_BOTIN' else {'BOT':'OUTPUT','TOP':'INPUT'}
            if set(pins)!={'BOT','TOP'} or any(not p['net'] or p['io']!=exp.get(side) for side,p in pins.items()):errors.append({'kind':'hbt_topology','name':h,'detail':'invalid_pins'})
            if len({p['net'] for p in pins.values()})!=2:errors.append({'kind':'hbt_topology','name':h,'detail':'shorted_HBT_sides'})
            for side,p in pins.items():
                actual={tier(data['instances'][q['name']]['master']) for q in data['nets'].get(p['net'],{}).get('pins',[]) if q['kind']=='I' and q['name'] not in hbts}
                if actual-({'bottom'} if side=='BOT' else {'upper'}):errors.append({'kind':'hbt_topology','name':h,'detail':'wrong_tier_'+side})
    return errors,exceptions

def audit(data,reference=None,capacity_limits=None,clock_nets=()):
    limits=capacity_limits or {'bottom':.8,'upper':.8}; errors=[]; stats={}; dbu=data['dbu']; core=data['core']; die=data.get('die',core)
    ordinary={n:v for n,v in data['instances'].items() if not is_hbt(v)}; hbts={n:v for n,v in data['instances'].items() if is_hbt(v)}
    for t in ['bottom','upper']:
        cells={n:v for n,v in ordinary.items() if tier(v['master'])==t}
        for a,b in reader.rectangle_pairs({n:v['box'] for n,v in cells.items()}):errors.append({'kind':'overlap','tier':t,'names':[a,b]})
        area=sum((v['box'][2]-v['box'][0])*(v['box'][3]-v['box'][1]) for v in cells.values()); capacity=(die[2]-die[0])*(die[3]-die[1]); util=area/capacity
        stats[t]={'cell_count':len(cells),'area_um2':area/dbu**2,'die_area_um2':capacity/dbu**2,'utilization':util,'capacity_limit':limits[t]}
        if util>limits[t]+1e-12:errors.append({'kind':'capacity','tier':t,'utilization':util})
    rows_by_y=defaultdict(list)
    for r in data['row_details']:rows_by_y[r['box'][1]].append(r)
    for n,v in ordinary.items():
        if tier(v['master']) is None:errors.append({'kind':'unknown_tier','name':n})
        if v['status'] not in ('PLACED','FIRM','LOCKED','COVER'):errors.append({'kind':'unplaced','name':n,'status':v['status']})
        if not reader.within(v['box'],core):errors.append({'kind':'cell_bounds','name':n})
        if v['type'].startswith('CORE') and not any(row_fits(data,v,r) for r in rows_by_y[v['box'][1]]):errors.append({'kind':'row_site_orient','name':n,'box':v['box'],'orient':v['orient']})
    for n,v in hbts.items():
        if [v['box'][2]-v['box'][0],v['box'][3]-v['box'][1]]!=[dbu,dbu]:errors.append({'kind':'hbt_size','name':n})
        if not reader.within(v['box'],[die[0]+dbu,die[1]+dbu,die[2]-dbu,die[3]-dbu]):errors.append({'kind':'hbt_bounds','name':n})
    for a,b in reader.rectangle_pairs({n:v['box'] for n,v in hbts.items()},dbu):errors.append({'kind':'hbt_spacing','names':[a,b]})
    te,exceptions=topology(data,clock_nets); errors+=te
    if reference:
        refh={n:v for n,v in reference['instances'].items() if is_hbt(v)}
        if refh!=hbts or reference['hbt_pins']!=data['hbt_pins']:errors.append({'kind':'protected_HBT_changed'})
        protected_nets={p['net'] for pins in reference['hbt_pins'].values() for p in pins.values() if p.get('net')}
        for net in sorted(protected_nets):
            old_net=reference['nets'].get(net);new_net=data['nets'].get(net)
            canonical=lambda obj: None if obj is None else (obj['sigtype'],sorted(reader.endpoint_id(p) for p in obj['pins']))
            if canonical(old_net)!=canonical(new_net):errors.append({'kind':'protected_HBT_boundary_changed','net':net})
        for n,v in reference['instances'].items():
            if not is_hbt(v) and v['status'] in ('LOCKED','FIRM','COVER') and data['instances'].get(n)!=v:errors.append({'kind':'fixed_changed','name':n})
            if n in ordinary and tier(v['master'])!=tier(ordinary[n]['master']):errors.append({'kind':'tier_changed','name':n})
    return {'passed':not errors,'errors':errors,'exceptions':exceptions,'tiers':stats,'hbt_count':len(hbts),'dbu':dbu,'core':core,'die':die}

def moved(data,n,box,orient=None):
    v=data['instances'][n]; old=v['box']; dx=box[0]-old[0];dy=box[1]-old[1]; v['xy']=[v['xy'][0]+dx,v['xy'][1]+dy];v['box']=box
    if orient is not None:v['orient']=orient

def hbt_geometry_greedy(data,budget_um=10):
    data=copy.deepcopy(data); boxes={n:v['box'] for n,v in data['instances'].items() if is_hbt(v)}; core=data.get('die',data['core']); spacing=data['dbu']; core=[core[0]+spacing,core[1]+spacing,core[2]-spacing,core[3]-spacing]; budget=round(budget_um*spacing); moves=[]
    bad={n for n,b in boxes.items() if not reader.within(b,core)}
    for a,b in reader.rectangle_pairs(boxes,spacing):bad.add(b)
    for n in sorted(bad):
        old=boxes[n];w=old[2]-old[0];h=old[3]-old[1];x0,y0=old[:2];xs={max(core[0],min(x0,core[2]-w))};ys={max(core[1],min(y0,core[3]-h))}
        nearby={q:b for q,b in boxes.items() if q!=n and b[0]<=x0+budget+w+spacing and b[2]>=x0-budget-spacing and b[1]<=y0+budget+h+spacing and b[3]>=y0-budget-spacing}
        for b in nearby.values():xs|={b[0]-spacing-w,b[2]+spacing};ys|={b[1]-spacing-h,b[3]+spacing}
        candidates=sorted((abs(x-x0)+abs(y-y0),x,y) for x in xs for y in ys if abs(x-x0)+abs(y-y0)<=budget)
        chosen=None
        for dist,x,y in candidates:
            box=[x,y,x+w,y+h]
            if reader.within(box,core) and all(not reader.intersects(box,b,spacing) for b in nearby.values()):chosen=box;break
        if chosen is None:raise ValueError(f'No HBT position for {n} within {budget_um} um')
        moved(data,n,chosen);boxes[n]=chosen;moves.append({'name':n,'before_box':old,'after_box':chosen,'manhattan_um':(abs(chosen[0]-x0)+abs(chosen[1]-y0))/spacing})
    return data,moves

def hbt_geometry(data,budget_um=10):
    try:
        return hbt_geometry_greedy(data,budget_um)
    except ValueError as greedy_failure:
        from hbt_local import repair
        result,moves,evidence=repair(data,budget_um)
        evidence['original_greedy_failure']=str(greedy_failure)
        # Attach complete bounded-search evidence to the first movement record,
        # retaining the existing callable (data,moves) interface for all callers.
        if moves:moves[0]['local_search_evidence']=evidence
        return result,moves


def apply_locations(before,after):
    lines=[]
    for n,v in after['instances'].items():
        old=before['instances'][n]
        if v['xy']==old['xy'] and v['orient']==old['orient'] and v['status']==old['status']:continue
        inst='[get_inst '+reader.tcl_string(n)+']'
        lines += [f'{inst} setDoNotTouch false',f'{inst} setPlacementStatus PLACED',f'{inst} setOrient {v["orient"]}',f'{inst} setLocation {v["xy"][0]} {v["xy"][1]}',f'{inst} setPlacementStatus {v["status"]}',f'{inst} setDoNotTouch '+('true' if old['dont_touch'] else 'false')]
    return '\n'.join(lines)+'\n'

def prepare_seed(input,output,workspace,binary=None,image=None,clock_nets=(),capacity_limits=None,hbt_max_displacement_um=10,**kwargs):
    workspace=Path(workspace);before=inventory(input,workspace/'before',binary,image); a=audit(before,capacity_limits=capacity_limits,clock_nets=clock_nets)
    nongeom=[e for e in a['errors'] if e['kind'] not in ('hbt_bounds','hbt_spacing','row_site_orient')]
    if nongeom:
        (workspace/'seed_audit.json').write_text(json.dumps(a,indent=2));raise ValueError('Input fails non-HBT-geometry gate: '+json.dumps(nongeom[:8]))
    oriented,orientation_changes=seed_orientations(before)
    plan,moves=hbt_geometry(oriented,hbt_max_displacement_um)
    output=Path(output);output.parent.mkdir(parents=True,exist_ok=True)
    if moves or orientation_changes:
        after=run(input,workspace/'apply',binary,image,apply_locations(before,plan));shutil.copy2(workspace/'apply/result.odb',output)
    else:shutil.copy2(input,output);after=inventory(output,workspace/'after',binary,image)
    b=audit(after,capacity_limits=capacity_limits,clock_nets=clock_nets)
    if not b['passed']:raise ValueError('Seed legalization failed: '+json.dumps(b['errors'][:8]))
    if before['nets']!=after['nets'] or before['hbt_pins']!=after['hbt_pins']:raise ValueError('Seed topology changed')
    for n,v in before['instances'].items():
        expected=plan['instances'][n]
        if after['instances'][n]!=expected:raise ValueError('Seed apply differs from planned geometry/orientation for '+n)
    report={'before':a,'after':b,'moves':moves,'hbt_geometry_strategy':'bounded_local_fallback' if any(m.get('fallback') for m in moves) else 'original_greedy','orientation_changes':orientation_changes,'orientation_change_count':len(orientation_changes),'hbt_max_displacement_um':hbt_max_displacement_um,'ordinary_movement_count':0,'input_sha256':reader.file_hash(input),'output_sha256':reader.file_hash(output)}
    (workspace/'seed_audit.json').write_text(json.dumps(report,indent=2));return output,report

def vacancy_candidates(data,n,budget,anchors=None):
    v=data['instances'][n];m=data['master_details'][v['master']];x0,y0=(anchors[n] if anchors else v['box'][:2]);w=m['width'];h=m['height'];t=tier(v['master'])
    others=[q['box'] for nn,q in data['instances'].items() if nn!=n and not is_hbt(q) and tier(q['master'])==t];candidates=set()
    for r in data['row_details']:
        y=r['box'][1];dy=abs(y-y0)
        if r['site']!=m['site'] or r['height']<h or dy>budget:continue
        allowed=legal_orientations(m,r)
        if not allowed:continue
        orient=r['orient'] if r['orient'] in allowed else sorted(allowed)[0]
        lo=max(r['box'][0],x0-budget+dy);hi=min(r['box'][2]-w,x0+budget-dy);pitch=r['spacing'];ox=r['xy'][0]
        blockers=[b for b in others if b[1]<y+h and b[3]>y];points={lo,hi,x0}
        for b in blockers:points|={b[0]-w,b[2]}
        for edge in points:
            # Evaluate both lattice neighbors so the left boundary of a vacancy
            # and its right boundary are both represented without a new grid.
            for site in (math.floor((edge-ox)/pitch),math.ceil((edge-ox)/pitch)):
                x=ox+site*pitch
                if x<lo or x>hi:continue
                box=[x,y,x+w,y+h]
                if all(not reader.intersects(box,b) for b in blockers):candidates.add((abs(x-x0)+dy,x,y,orient))
    return sorted(candidates)

def local_plan(before,targets,budget,mode,anchors=None):
    from vacancy_index import VacancyIndex
    data=copy.deepcopy(before);pending=set(targets);moves=[]
    index=VacancyIndex(data,tier=tier,is_hbt=is_hbt,legal_orientations=legal_orientations)
    initial_counts={n:len(index.candidates(n,budget,anchors)) for n in pending}
    if mode=='fewest_initial':order=sorted(pending,key=lambda n:(initial_counts[n],-data['master_details'][data['instances'][n]['master']]['width'],n))
    elif mode=='widest':order=sorted(pending,key=lambda n:(-data['master_details'][data['instances'][n]['master']]['width'],n))
    elif mode=='alphabetical':order=sorted(pending)
    else:order=None
    while pending:
        if mode=='fewest_dynamic':
            options=[(len(cs),-data['master_details'][data['instances'][n]['master']]['width'],n,cs) for n in sorted(pending) if (cs:=index.candidates(n,budget,anchors))]
            if not options:raise ValueError('bounded vacancy heuristic exhausted all pending targets: '+','.join(sorted(pending)))
            _,_,n,candidates=min(options)
        else:
            n=next(n for n in order if n in pending);candidates=index.candidates(n,budget,anchors)
            if not candidates:raise ValueError('bounded vacancy heuristic failed for '+n)
        v=data['instances'][n];old=copy.deepcopy(v);m=data['master_details'][v['master']]
        if v['status'] in ('LOCKED','FIRM','COVER'):raise ValueError('Cannot move fixed cell '+n)
        dist,x,y,orient=candidates[0];v['orient']=orient;v['status']='PLACED';v['box']=[x,y,x+m['width'],y+m['height']];v['xy']=[x,y]
        moves.append({'name':n,'tier':tier(v['master']),'before_xy':old['xy'],'after_xy':v['xy'],'before_orient':old['orient'],'after_orient':orient,'manhattan_um':dist/data['dbu']})
        index.update(n)
        pending.remove(n)
    return data,moves,initial_counts


def movement_log(before,after):
    changes=[]
    for n in sorted(before['instances'].keys() & after['instances'].keys()):
        a=before['instances'][n];b=after['instances'][n]
        if a['xy']!=b['xy'] or a['orient']!=b['orient'] or a['status']!=b['status']:
            changes.append({'name':n,'tier':tier(b['master']),'before_xy':a['xy'],'after_xy':b['xy'],'before_orient':a['orient'],'after_orient':b['orient'],'before_status':a['status'],'after_status':b['status'],'manhattan_um':sum(abs(x-y) for x,y in zip(a['xy'],b['xy']))/after['dbu']})
    return changes

def chain_plan(before,targets,budget,anchors,max_chain_cells=64):
    """Bounded adjacent-row-cell pushing; fixed cells, macros and HBT never move.

    For each target try nearby rows and the three nearest candidate site positions,
    pushing a contiguous overlap chain left/right. Every cell is measured against
    its original frozen anchor, including collateral cells moved more than once.
    """
    data=copy.deepcopy(before);details=[]
    def candidate(n,row,x,direction):
        target=data['instances'][n];m=data['master_details'][target['master']];y=row['box'][1];w=m['width'];h=m['height'];allowed=legal_orientations(m,row)
        if not allowed:return None
        orient=target['orient'] if target['orient'] in allowed else row['orient'] if row['orient'] in allowed else sorted(allowed)[0]
        plan={n:{**target,'xy':[x,y],'box':[x,y,x+w,y+h],'orient':orient,'status':'PLACED'}};bound=x+w if direction==1 else x
        cells=sorted(((q['box'][0],nn,q) for nn,q in data['instances'].items() if nn!=n and not is_hbt(q) and tier(q['master'])==tier(target['master']) and q['box'][1]<y+h and q['box'][3]>y),reverse=direction==-1)
        for _,nn,q in cells:
            b=q['box']
            if direction==1 and b[2]<=x or direction==-1 and b[0]>=x+w:continue
            if direction==1 and b[0]>=bound or direction==-1 and b[2]<=bound:break
            qm=data['master_details'][q['master']]
            if q['status'] in ('LOCKED','FIRM','COVER') or not q['type'].startswith('CORE') or b[1]!=y or b[3]!=y+h or qm['site']!=row['site']:return None
            width=b[2]-b[0];pitch=row['spacing'];ox=row['xy'][0]
            nx=ox+math.ceil((bound-ox)/pitch)*pitch if direction==1 else ox+math.floor((bound-width-ox)/pitch)*pitch
            if nx<row['box'][0] or nx+width>row['box'][2]:return None
            if abs(nx-anchors[nn][0])+abs(y-anchors[nn][1])>budget:return None
            plan[nn]={**q,'xy':[nx,y],'box':[nx,y,nx+width,y+h]};bound=nx+width if direction==1 else nx
            if len(plan)-1>max_chain_cells:return None
        if any(not row_fits(data,v,row) for v in plan.values()):return None
        score=(len(plan),sum(abs(v['xy'][0]-data['instances'][nn]['xy'][0])+abs(v['xy'][1]-data['instances'][nn]['xy'][1]) for nn,v in plan.items()),abs(x-anchors[n][0])+abs(y-anchors[n][1]),y,x,direction)
        return score,plan
    for n in sorted(targets,key=lambda n:(-data['master_details'][data['instances'][n]['master']]['width'],n)):
        v=data['instances'][n];m=data['master_details'][v['master']];ax,ay=anchors[n];choices=[]
        if v['status'] in ('LOCKED','FIRM','COVER'):raise ValueError('Cannot legalize fixed target '+n)
        for row in data['row_details']:
            y=row['box'][1];dy=abs(y-ay)
            if row['site']!=m['site'] or row['height']!=m['height'] or dy>budget:continue
            lo=max(row['box'][0],ax-budget+dy);hi=min(row['box'][2]-m['width'],ax+budget-dy)
            if lo>hi:continue
            pitch=row['spacing'];ox=row['xy'][0];near=ox+round((max(lo,min(ax,hi))-ox)/pitch)*pitch
            xs=sorted({near-pitch,near,near+pitch,ox+math.ceil((lo-ox)/pitch)*pitch,ox+math.floor((hi-ox)/pitch)*pitch},key=lambda x:(abs(x-ax),x))[:3]
            for x in xs:
                if x<lo or x>hi:continue
                for direction in (1,-1):
                    result=candidate(n,row,x,direction)
                    if result is not None:choices.append(result)
        if not choices:raise ValueError('Bounded adjacent-chain heuristic found no placement for '+n)
        score,plan=min(choices,key=lambda c:c[0]);data['instances'].update(plan);details.append({'target':n,'affected_names':sorted(plan),'collateral_count':len(plan)-1})
    return data,movement_log(before,data),details

def legalize(input,output,reference_odb,workspace,max_displacement_um=45,binary=None,image=None,clock_nets=(),capacity_limits=None,**kwargs):
    workspace=Path(workspace);before=inventory(input,workspace/'before',binary,image);ref=inventory(reference_odb,workspace/'reference',binary,image);report=audit(before,reference=ref,capacity_limits=capacity_limits,clock_nets=clock_nets)
    errors=[e for e in report['errors'] if e['kind'] not in ('overlap','row_site_orient','cell_bounds','unplaced')]
    if errors:
        (workspace/'legalization.json').write_text(json.dumps({'before':report,'after':{'passed':False,'errors':errors},'moves':[],'repair_moves':movement_log(ref,before),'inserted':[{'name':n,**v} for n,v in before['instances'].items() if n not in ref['instances']],'deleted':[{'name':n,**v} for n,v in ref['instances'].items() if n not in before['instances']]},indent=2))
        raise ValueError('Repair protected physical failure: '+json.dumps(errors[:8]))
    anchors={n:list(ref['instances'].get(n,v)['xy']) for n,v in before['instances'].items()}
    budget=round(max_displacement_um*before['dbu']);targets={e['name'] for e in report['errors'] if 'name' in e}
    for e in report['errors']:
        if e['kind']=='overlap':
            names=e['names'];changed=[n for n in names if ref['instances'].get(n,{}).get('master')!=before['instances'][n]['master']];targets.add(sorted(changed or names)[0])
    inserted=sorted(before['instances'].keys()-ref['instances'].keys());deleted=sorted(ref['instances'].keys()-before['instances'].keys())
    # Repair movement is part of the same budget as subsequent legalization.
    targets.update(n for n,v in before['instances'].items() if not is_hbt(v) and sum(abs(x-y) for x,y in zip(v['xy'],anchors[n]))>budget)
    trials=[];chosen=None
    for mode in ['fewest_dynamic','fewest_initial','widest','alphabetical']:
        try:
            data,moves,counts=local_plan(before,targets,budget,mode,anchors);check=audit(data,reference=ref,capacity_limits=capacity_limits,clock_nets=clock_nets)
            if not check['passed']:raise ValueError(json.dumps(check['errors'][:8]))
            trials.append({'order':mode,'passed':True,'initial_candidate_counts':counts});chosen=(data,moves);break
        except ValueError as e:trials.append({'order':mode,'passed':False,'reason':str(e)})
    if chosen is None:
        try:
            data,moves,chains=chain_plan(before,targets,budget,anchors);check=audit(data,reference=ref,capacity_limits=capacity_limits,clock_nets=clock_nets)
            if not check['passed']:raise ValueError(json.dumps(check['errors'][:8]))
            trials.append({'order':'bounded_adjacent_chain','passed':True,'max_collateral_cells_per_target':64,'chains':chains});chosen=(data,moves)
        except ValueError as e:trials.append({'order':'bounded_adjacent_chain','passed':False,'reason':str(e)})
    base_report={'inserted':[{'name':n,**before['instances'][n]} for n in inserted],'deleted':[{'name':n,**ref['instances'][n]} for n in deleted],'repair_moves':movement_log(ref,before),'budget_anchor':'repair input reference for surviving cells; raw repair location for inserted cells','before':report,'max_displacement_um':max_displacement_um,'trials':trials,'algorithm':'nearest compatible vacant row/site; only violating cells; four vacancy orders plus bounded adjacent-chain fallback; identical raw snapshots; fixed Manhattan cap for every moved cell'}
    if chosen is None:
        (workspace/'legalization.json').write_text(json.dumps({**base_report,'after':{'passed':False},'moves':[]},indent=2))
        raise ValueError('Bounded local legalization heuristic exhausted vacancy orders and bounded adjacent-chain fallback; no global infeasibility claim: '+json.dumps(trials))
    data,moves=chosen
    after=run(input,workspace/'apply',binary,image,apply_locations(before,data));post=audit(after,reference=ref,capacity_limits=capacity_limits,clock_nets=clock_nets)
    for n,v in after['instances'].items():
        if v!=data['instances'].get(n):post['errors'].append({'kind':'unexpected_apply_change','name':n})
        if sum(abs(x-y) for x,y in zip(v['xy'],anchors[n]))>budget:post['errors'].append({'kind':'movement_budget','name':n})
    post['passed']=not post['errors']
    final_report={**base_report,'after':post,'moves':movement_log(before,after),'legalization_moves':movement_log(before,after),'all_moves':movement_log(ref,after),'inserted_final':[{'name':n,**after['instances'][n]} for n in inserted]}
    (workspace/'legalization.json').write_text(json.dumps(final_report,indent=2))
    if not post['passed']:raise ValueError('Local legalization failed: '+json.dumps(post['errors'][:8]))
    if before['nets']!=after['nets'] or before['hbt_pins']!=after['hbt_pins']:raise ValueError('Legalization altered topology')
    for n,v in after['instances'].items():
        anchor=anchors[n]
        if (abs(v['xy'][0]-anchor[0])+abs(v['xy'][1]-anchor[1]))>budget:raise ValueError('Actual movement exceeds fixed cap: '+n)
    output=Path(output);output.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(workspace/'apply/result.odb',output);return output
