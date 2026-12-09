"""FIRST new-HBT anchor from complete per-tier terminal HPWL, not obstacles."""
from .inventory import tier
from .electrical.geometry_inputs import placed_pin_xy


def optimal_box(terminals, offsets):
    """Two unweighted HPWL terms: middle two shifted interval endpoints.

    HPWL_t = terminal_span_t + distance(origin, shifted terminal interval).
    The two-coordinate objective is separable and convex. Integer endpoints
    give an integer optimum at the deterministic floor midpoint of its box.
    """
    if len(terminals)!=2 or set(terminals)!=set(offsets) or any(not ps for ps in terminals.values()):
        raise ValueError('two nonempty terminal sides required')
    bounds=[];side_ranges={}
    for t,points in terminals.items():
        side_ranges[t]=[[min(p[a] for p in points),max(p[a] for p in points)] for a in (0,1)]
    for axis in (0,1):
        endpoints=sorted(v-offsets[t][axis] for t in terminals for v in side_ranges[t][axis])
        bounds.append([endpoints[1],endpoints[2]])
    xy=[(lo+hi)//2 for lo,hi in bounds]
    def hpwl_at(origin):
        return sum(max(r[1],origin[a]+offsets[t][a])-min(r[0],origin[a]+offsets[t][a])
                   for t,rs in side_ranges.items() for a,r in enumerate(rs))
    return dict(xy=xy,optimal_origin_box=[bounds[0][0],bounds[1][0],bounds[0][1],bounds[1][1]],
                tier_terminal_ranges=side_ranges,min_sum_tier_hpwl_dbu=hpwl_at(xy))


def driver_center(data,group,hbt_master):
    drivers=[p for p in group['endpoints'] if p['kind']=='I' and p['io']=='OUTPUT']
    if len(drivers)!=1:raise ValueError('existing topology requires one ordinary driver')
    box=data['instances'][drivers[0]['name']]['box'];m=data['masters'][hbt_master]
    return [(box[0]+box[2]-m['width'])//2,(box[1]+box[3]-m['height'])//2]


def first_anchor(data,group,targets,*,suffixes,hbt_master,hbt_orient='R0',geometry=None):
    """Caller invokes only during FIRST plan generation, before serialization.

    Current endpoint poses are the passed pre-plan inventory poses. A changed
    master uses its actual target model pin shapes, at that same pose. This
    function never reads failures, free regions, blockers or ordinary ledgers.
    """
    if group['hbts']:
        if len(group['hbts'])!=1:raise ValueError('existing topology rejects multi-HBT component')
        n=group['hbts'][0]
        return dict(xy=list(data['instances'][n]['xy']),reference='retained_B_origin',hbt=n,
                    status='retained_reference',replacement_also_preserves_B=True)
    fallback=driver_center(data,group,hbt_master)
    def unknown(reason):
        return dict(xy=fallback,reference='current_driver_bbox_center',status='fallback',reason=reason)
    if any(p['kind']!='I' for p in group['endpoints']):return unknown('port_tier_or_external_pin_geometry_not_declared')
    if geometry is None:return unknown('missing_actual_master_pin_geometry')
    if geometry.get('dbu',data['dbu'])!=data['dbu']:return unknown('geometry_dbu_mismatch')
    sides={'bottom':'BOT','upper':'TOP'}
    if set(suffixes)!=set(sides):return unknown('unsupported_tier_to_HBT_pin_mapping')
    terminals={t:[] for t in sides};evidence=[]
    try:
        hm=geometry['masters'][hbt_master]
        if hm.get('pin_geometry_complete') is False:raise ValueError('incomplete_HBT_pin_geometry')
        offsets={t:placed_pin_xy(hm,pin,[0,0],hbt_orient) for t,pin in sides.items()}
        for p in group['endpoints']:
            inst=data['instances'][p['name']];master=targets.get(p['name'],inst['master']);t=tier(master,suffixes)
            if t not in terminals or p['io'] not in ('INPUT','OUTPUT'):raise ValueError('unknown_signal_endpoint_role_or_tier')
            model=geometry['masters'][master];pin=model['pins'][p['pin']]
            if model.get('pin_geometry_complete') is False or pin['io']!=p['io']:
                raise ValueError('incomplete_or_mismatched_signal_pin_geometry')
            source_pin=geometry.get('pins',{}).get(p['name']+'/'+p['pin'])
            if source_pin is not None and not source_pin['valid']:raise ValueError('invalid_native_B_signal_pin')
            xy=placed_pin_xy(model,p['pin'],inst['xy'],inst['orient'])
            terminals[t].append(xy)
            evidence.append(dict(instance=p['name'],pin=p['pin'],master=master,tier=t,xy_dbu=xy,
                pose_source='current_pre_plan_inventory',target_master_applied=master!=inst['master']))
        out=optimal_box(terminals,offsets)
        # Verify the integer native getAvgXY offset model at the chosen origin.
        if any(placed_pin_xy(hm,sides[t],out['xy'],hbt_orient)!=[out['xy'][a]+offsets[t][a] for a in (0,1)] for t in sides):
            raise ValueError('non_translation_invariant_integer_pin_offset')
    except (KeyError,ValueError,TypeError,ZeroDivisionError) as exc:return unknown(str(exc))
    ranges=out['tier_terminal_ranges']
    old_hpwl=sum(max(v[1],fallback[a]+offsets[t][a])-min(v[0],fallback[a]+offsets[t][a])
                 for t,rs in ranges.items() for a,v in enumerate(rs))
    return dict(**out,status='terminal_hpwl_first_anchor',reference='first_terminal_geometry_hpwl',
        hbt_pin_offsets=offsets,terminals=evidence,driver_center_xy=fallback,
        driver_center_sum_tier_hpwl_dbu=old_hpwl,
        hpwl_is_geometric_proxy_not_RC_timing_or_repairability=True)
