"""Bounded ordinary-row fallback; keeps B anchors and all orientations fixed."""
from bisect import bisect_left,bisect_right
from collections import Counter
import heapq
import math
from general_reassign.inventory import is_hbt,tier
from general_reassign.row_geometry import canonical,orientations,dimensions,audit as audit_rows,choose_orientation
from general_reassign.placement import legal_position,manhattan,rect_overlap
from general_reassign.errors import OrdinaryPlacementFailure

def pack(names,row,working,before,masters,*,budget_dbu,movable):
    """Adapt legacy joint_legalizer.pack_row's bounded isotonic site packing."""
    pitch=row['spacing'];origin=row['origin'][0];y=row['box'][1]
    blocks=[];prefix=0
    def value(block):
        counts=Counter(block['targets']);frequency=max(counts.values())
        choices=[v for v,n in counts.items() if n==frequency]
        chosen=min(choices,key=lambda v:(sum(abs(v-t) for t in block['targets']),v))
        return max(block['lo'],min(block['hi'],chosen))
    for name in sorted(names,key=lambda n:(working[n]['xy'][0],n)):
        inst=working[name];master=masters[inst['master']]
        width,height=dimensions(master,inst['orient'])
        if master.get('site')!=row['site'] or width%pitch or height>row['box'][3]-y or canonical(inst['orient']) not in orientations(master,row):
            raise ValueError('incompatible row packing model: '+name)
        ax,ay=before['instances'][name]['xy'];remaining=budget_dbu-abs(y-ay)
        if remaining<0:raise ValueError('empty B-anchor displacement domain: '+name)
        lo=math.ceil((max(row['box'][0],ax-remaining)-origin)/pitch)-prefix
        hi=math.floor((min(row['box'][2]-width,ax+remaining)-origin)/pitch)-prefix
        if name not in movable:
            if inst['xy'][1]!=y or (inst['xy'][0]-origin)%pitch:raise ValueError('fixed off-row instance: '+name)
            exact=(inst['xy'][0]-origin)//pitch-prefix
            lo=max(lo,exact);hi=min(hi,exact)
        if lo>hi:raise ValueError('empty row packing domain: '+name)
        target=round((inst['xy'][0]-origin)/pitch)-prefix
        block={'names':[name],'prefixes':[prefix],'targets':[target],'lo':lo,'hi':hi}
        block['value']=value(block);blocks.append(block);prefix+=width//pitch
        while len(blocks)>1 and blocks[-2]['value']>blocks[-1]['value']:
            right=blocks.pop();left=blocks.pop()
            merged={'names':left['names']+right['names'],'prefixes':left['prefixes']+right['prefixes'],
                'targets':list(heapq.merge(left['targets'],right['targets'])),
                'lo':max(left['lo'],right['lo']),'hi':min(left['hi'],right['hi'])}
            if merged['lo']>merged['hi']:raise ValueError('infeasible fixed row order')
            merged['value']=value(merged);blocks.append(merged)
    return {n:[origin+(b['value']+offset)*pitch,y] for b in blocks for n,offset in zip(b['names'],b['prefixes'])}

def legalize(before,after,targets,*,suffixes,displacement_cap_um=50,search_radius_um=50,
             protected=(),max_neighbor_cells=64,max_rows=32,allow_reorientation=True):
    dbu=int(before['dbu']);radius=round(search_radius_um*dbu)
    budget=round(displacement_cap_um*dbu) if displacement_cap_um is not None else radius
    protected=set(protected)
    if protected & set(targets):raise ValueError('protected target')
    working={n:dict(i) for n,i in after['instances'].items()}
    occupied={n:i for n,i in working.items() if n not in targets and not is_hbt(i)}
    rows_by_y={}
    for row in before['rows']:rows_by_y.setdefault(row['box'][1],[]).append(row)
    row_ys=sorted(rows_by_y);max_height=max((r['box'][3]-r['box'][1] for r in before['rows']),default=0)
    placements={};repairs=[]
    for name in sorted(targets,key=lambda n:(-before['masters'][targets[n]]['width'],n)):
        master=before['masters'][targets[name]];anchor=before['instances'][name]['xy'];inst=working[name]
        row_index={r['name']:[] for r in before['rows']}
        for other in occupied.values():
            box=other['box']
            for y in row_ys[bisect_right(row_ys,box[1]-max_height):bisect_left(row_ys,box[3])]:
                for row in rows_by_y[y]:row_index[row['name']].append(other)
        result=legal_position(before,name,destination_master=targets[name],occupied=list(occupied.values()),
            anchor=anchor,radius_dbu=radius,suffixes=suffixes,row_occupied=row_index,allow_reorientation=allow_reorientation)
        if result is not None and manhattan(anchor,result[0])<=budget:
            changes={name:result[0]};working[name]['orient']=result[1]
            evidence={'method':'vacancy','row':result[2]['row']}
        else:
            dest=tier(targets[name],suffixes)
            compatible=[]
            for row in before['rows']:
                if row['site']!=master['site'] or abs(row['box'][1]-anchor[1])>min(radius,budget):continue
                chosen=choose_orientation(master,row,inst['orient'],allow_reorientation)
                if chosen is None:continue
                width,height=dimensions(master,chosen)
                if row.get('site_height',height)!=height:continue
                compatible.append((row,chosen,width,height))
            compatible.sort(key=lambda item:(abs(item[0]['box'][1]-anchor[1]),item[0]['box'][1],item[0]['name']))
            changes=None
            for row,chosen,width,height in compatible[:max_rows]:
                # Macros split the row into independent legal segments.
                segments=[row['box'][:]]
                row_cells=[];local_occupants=[]
                for other in occupied.values():
                    if tier(other['master'],suffixes)!=dest:continue
                    box=other['box']
                    if box[1]>=row['box'][3] or box[3]<=row['box'][1]:continue
                    local_occupants.append(other)
                    if other.get('block') or other.get('type')=='BLOCK':
                        cut=[]
                        for s in segments:
                            if box[2]<=s[0] or box[0]>=s[2]:cut.append(s)
                            else:
                                if box[0]>s[0]:cut.append([s[0],s[1],box[0],s[3]])
                                if box[2]<s[2]:cut.append([box[2],s[1],s[2],s[3]])
                        segments=cut
                    else:row_cells.append(other['name'])
                segments.sort(key=lambda s:(max(s[0]-anchor[0],anchor[0]-(s[2]-width),0),s[0]))
                for segment in segments:
                    if segment[2]-segment[0]<width:continue
                    names=[n for n in row_cells if segment[0]<=working[n]['box'][0] and working[n]['box'][2]<=segment[2]]
                    local=[n for n in names if n not in protected and not working[n].get('dont_touch')
                        and working[n].get('status') not in {'LOCKED','FIRM','COVER'}
                        and not working[n].get('sequential') and abs(working[n]['xy'][0]-anchor[0])<=radius]
                    local.sort(key=lambda n:(abs(working[n]['xy'][0]-anchor[0]),n))
                    movable=set(local[:max_neighbor_cells])|{name}
                    trial={**working,name:{**working[name],'orient':chosen}}
                    try:proposed=pack(names+[name],{**row,'box':segment},trial,before,before['masters'],budget_dbu=budget,movable=movable)
                    except ValueError:continue
                    # Check against all actual occupants, including any object
                    # that crosses a row/segment boundary.
                    boxes={n:[xy[0],xy[1],xy[0]+dimensions(before['masters'][trial[n]['master']],trial[n]['orient'])[0],
                              xy[1]+dimensions(before['masters'][trial[n]['master']],trial[n]['orient'])[1]] for n,xy in proposed.items()}
                    if any(rect_overlap(box,other['box']) for n,box in boxes.items() for other in local_occupants
                           if other['name'] not in proposed and tier(other['master'],suffixes)==dest):continue
                    working[name]['orient']=chosen
                    changes=proposed;evidence={'method':'bounded_local_row_pack','row':row['name'],'movable_neighbors':sorted(movable-{name})}
                    break
                if changes is not None:break
            if changes is None:raise OrdinaryPlacementFailure(name)
        for moved,xy in changes.items():
            obj=working[moved];width,height=dimensions(before['masters'][obj['master']],obj['orient'])
            if moved not in targets and obj['xy']==xy:continue
            obj['xy']=xy;obj['box']=[xy[0],xy[1],xy[0]+width,xy[1]+height]
            occupied[moved]=obj
            placements[moved]={'xy':xy,'orient':obj['orient'],'row':evidence['row']}
        occupied[name]=working[name]
        repairs.append({'target':name,**evidence})
    collateral={n:{'before_xy':before['instances'][n]['xy'],'after_xy':working[n]['xy'],
        'master':working[n]['master'],'orient':working[n]['orient'],'reference':'fixed_B_origin',
        'reference_displacement_um':manhattan(before['instances'][n]['xy'],working[n]['xy'])/dbu}
        for n in placements if n not in targets and working[n]['xy']!=before['instances'][n]['xy']}
    row_check=audit_rows({**after,'instances':working})
    if not row_check['passed']:raise ValueError('row repair audit failed: '+repr(row_check['errors'][:8]))
    for name,record in placements.items():
        record.update(before_xy=list(before['instances'][name]['xy']),before_orient=before['instances'][name]['orient'],
            master=working[name]['master'],kind='reassignment' if name in targets else 'collateral',
            reference='fixed_B_origin',reference_displacement_um=manhattan(before['instances'][name]['xy'],record['xy'])/dbu)
    return {'instances':working,'placements':placements,'ordinary_repair':collateral,'repair_steps':repairs,'row_audit':row_check}
