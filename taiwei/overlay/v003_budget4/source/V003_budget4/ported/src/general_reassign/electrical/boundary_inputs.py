"""Fresh-B adapter for a partial, explicit HBT boundary electrical model."""
from pathlib import Path
import re
import sys

from ..inventory import component_groups,is_hbt,tier
from .geometry_inputs import placed_pin_xy
from .affected_support import trace_manifest, component_pin_incidence

def signal_rc(path):
    layers={};selected=None
    for raw in Path(path).read_text().splitlines():
        line=raw.split('#',1)[0].strip()
        if not line:continue
        match=re.fullmatch(r'set_layer_rc -layer (\S+) -resistance (\S+) -capacitance (\S+)',line)
        if match:
            layers[match[1]]={'resistance_kohm_um':float(match[2]),'capacitance_ff_um':float(match[3])}
            continue
        match=re.fullmatch(r'set_wire_rc -(signal|clock)\s+-layer (\S+)',line)
        if not match:raise ValueError('unsupported static RC statement: '+line)
        if match[1]=='signal':selected=match[2]
    return layers[selected]


def full_pin(pin):
    return pin['name']+'/'+pin['pin'] if pin['kind']=='I' else pin['name']


def build_model(data,geometry,targets,paths,endpoint_slacks,libraries,*,suffixes,rc,prospective_poses=None,prospective_hbts=None,terminal_geometry=None):
    """Unknown side timing remains explicit; this does not estimate full TNS."""
    poses=prospective_poses or {}
    hbt_poses=prospective_hbts or {}
    if geometry['dbu']!=data['dbu']:raise ValueError('geometry/inventory DBU mismatch')
    changed=set(targets)|{n for n,p in poses.items()
        if p['xy']!=data['instances'][n]['xy'] or p['orient']!=data['instances'][n]['orient']}
    groups=component_groups(data)
    group_by_pin={full_pin(p):g['key'] for g in groups for p in g['endpoints']}
    by_key={g['key']:g for g in groups}
    affected={g['key'] for g in groups if any(p['kind']=='I' and p['name'] in changed for p in g['endpoints'])}
    affected.update(hbt_poses)
    model={'instances':{},'pins':{},'components':{},'affected_components':[],
        'all_affected_components':sorted(affected),'unknown_input_components':[],
        'unsupported_input_traces':[], 'traces':[], 'launch_observations':[],
        'hbt_models':{'bottom':{'master':'HBT_BOTIN','input_pin':'BOT','output_pin':'TOP'},
                      'upper':{'master':'HBT_TOPIN','input_pin':'TOP','output_pin':'BOT'}},
        'wire_rc':{t:dict(rc) for t in suffixes},
        'assumptions':{'ordinary_poses':'explicit prospective poses' if poses else 'B bbox poses before local legalization',
                       'HBT_poses':'explicit prospective pin positions' if hbt_poses else 'retained B poses / new original B driver-center anchors before HBT repair',
                       'cap_units':'fF','time_units':'ns','geometry_units':'um',
                       'partial_reported_paths_only':True}}
    units=geometry['dbu']
    if terminal_geometry is not None and not hbt_poses:
        model['assumptions']['HBT_poses']='retained B poses / shared first-anchor policy with terminal geometry and driver-center fallback, before HBT repair'

    def add_pin(p):
        key=full_pin(p)
        if key in model['pins']:return key
        if p['kind']!='I':raise ValueError('BTerm requires explicit external capacitance and tier')
        name=p['name'];inst=data['instances'][name];master=targets.get(name,inst['master'])
        bt,mt=tier(inst['master'],suffixes),tier(master,suffixes)
        if bt is None or mt is None:raise ValueError('unknown ordinary tier')
        bpin=geometry['pins'].get(key)
        if not bpin or not bpin['valid']:raise ValueError('missing native pin geometry')
        pose=poses.get(name,inst)
        if master==inst['master'] and name not in poses:
            mxy=bpin['xy_dbu']
        else:
            mxy=placed_pin_xy(geometry['masters'][master],p['pin'],pose['xy'],pose['orient'])
        model['instances'][name]={'B':{'master':inst['master'],'tier':bt},'M':{'master':master,'tier':mt}}
        model['pins'][key]={'instance':name,'pin':p['pin'],
            'B':{'xy_um':[v/units for v in bpin['xy_dbu']]},'M':{'xy_um':[v/units for v in mxy]}}
        return key

    model['trace_incidence_manifest']=trace_manifest(paths,component_pin_incidence(data,groups),changed,affected)
    needed=set(affected)
    for ordinal,path in enumerate(paths):
        endpoint=path['endpoint']
        if path.get('mode')!='max' or endpoint_slacks.get(endpoint,0)>=0:continue
        trace={'id':'path_'+str(ordinal),'endpoint':endpoint,'B_slack_ns':path['slack_ns'],
               'complete_endpoint_slack_ns':endpoint_slacks[endpoint],
               'entry_fixed':True,'stages':[]}
        ordinary=[p for p in path['points'] if p['master'] not in ('HBT_BOTIN','HBT_TOPIN')]
        launch=None
        try:
            index=0
            while index+1<len(ordinary):
                a,b=ordinary[index:index+2]
                if '/' not in a['pin'] or '/' not in b['pin']:break
                an,ap=a['pin'].rsplit('/',1);bn,bp=b['pin'].rsplit('/',1)
                if an!=bn:break
                inst=data['instances'][an]
                if a['master']!=inst['master'] or b['master']!=inst['master']:
                    raise ValueError('path master does not match B')
                lib=libraries[inst['master']]
                if lib.time_ns!=1 or lib.cap_ff!=1:raise ValueError('path report adapter requires ns/fF units')
                arcs=[arc for arc in lib.pin(inst['master'],bp).children('timing')
                      if ap in str(arc.attrs.get('related_pin','')).split()
                      and arc.children('cell_'+b['polarity'])]
                def compatible(arc):
                    kind=arc.attrs.get('timing_type','combinational')
                    if kind in ('rising_edge','falling_edge'):
                        return a['polarity']==('rise' if kind=='rising_edge' else 'fall')
                    sense=arc.attrs.get('timing_sense')
                    return kind=='combinational' and (sense=='non_unate'
                        or sense=='positive_unate' and a['polarity']==b['polarity']
                        or sense=='negative_unate' and a['polarity']!=b['polarity'])
                arcs=[arc for arc in arcs if compatible(arc)]
                if not arcs:
                    raise ValueError('no compatible native pin/polarity arc: '+inst['master']+'/'+ap+'->'+bp)
                kinds={arc.attrs.get('timing_type','combinational') for arc in arcs}
                if len(kinds)!=1:raise ValueError('ambiguous path timing type')
                kind=arcs[0].attrs.get('timing_type','combinational')
                if not trace['stages']:
                    if not inst.get('sequential') or kind not in ('rising_edge','falling_edge'):
                        raise ValueError('no explicit fixed launch clock waveform')
                    if an in targets:raise ValueError('launch register cannot be a migration target')
                elif kind!='combinational':raise ValueError('unexpected internal sequential stage')
                if b['load_ff'] is None:raise ValueError('missing native output load')
                for name,pin in ((an,ap),(bn,bp)):
                    add_pin({'kind':'I','name':name,'pin':pin})
                trace['stages'].append({'input':a['pin'],'output':b['pin'],
                    'input_transition':a['polarity'],'output_transition':b['polarity'],
                    'timing_type':kind,'when':arcs[0].attrs.get('when') if len(arcs)==1 else None,
                    'when_policy':'unique_observed_arc' if len(arcs)==1 else 'requires_selection_if_electrically_changed',
                    'arc_choices':[{'when':arc.attrs.get('when'),'sense':arc.attrs.get('timing_sense')} for arc in arcs],
                    'B_input':{'arrival_ns':a['arrival_ns'],'slew_ns':a['slew_ns']},
                    'B_output':{'arrival_ns':b['arrival_ns'],'slew_ns':b['slew_ns'],'load_ff':b['load_ff']}})
                if len(trace['stages'])==1:
                    launch={'id':trace['id'],'endpoint':endpoint,'stage':trace['stages'][0],
                        'fixed_entry_verified':an not in changed,
                        'component':group_by_pin.get(b['pin']), 'tail_parse_status':'pending'}
                    model['launch_observations'].append(launch)
                needed.add(group_by_pin[b['pin']]);index+=2
            if index!=len(ordinary)-1 or not trace['stages']:
                raise ValueError('incomplete ordinary data-path stage sequence')
            terminal=ordinary[-1]
            if terminal['pin']!=endpoint:raise ValueError('trace does not reach native endpoint')
            name,pin=endpoint.rsplit('/',1)
            add_pin({'kind':'I','name':name,'pin':pin})
            trace['terminal']={'pin':endpoint,'transition':terminal['polarity'],
                'B':{'arrival_ns':terminal['arrival_ns'],'slew_ns':terminal['slew_ns']}}
            model['traces'].append(trace)
            if launch is not None:launch['tail_parse_status']='parsed'
        except (ValueError,KeyError) as exc:
            if launch is not None:
                launch.update(tail_parse_status='unsupported',tail_parse_reason=str(exc))
            model['unsupported_input_traces'].append({'id':trace['id'],'endpoint':endpoint,'reason':str(exc)})
            if trace['stages']:
                model.setdefault('partial_input_traces', []).append(
                    {**trace, 'unsupported_tail_reason': str(exc)})

    for key in sorted(needed):
        g=by_key[key]
        try:
            if len(g['hbts'])>1:raise ValueError('multi-HBT logical component')
            if any(p['kind']!='I' for p in g['endpoints']):raise ValueError('BTerm capacitance/tier not exported')
            if any(p['io'] not in ('INPUT','OUTPUT') for p in g['endpoints']):raise ValueError('bidirectional pin')
            drivers=[p for p in g['endpoints'] if p['io']=='OUTPUT']
            if len(drivers)!=1:raise ValueError('component lacks single ordinary driver')
            driver=drivers[0];receivers=[p for p in g['endpoints'] if p['io']=='INPUT']
            dkey=add_pin(driver);rkeys=[add_pin(p) for p in receivers]
            direct = data.get('interconnect_model') == 'taiwei_signal_nets'
            component={'driver':dkey,'receivers':rkeys,'hbt':{},
                       'direct_interconnect':direct}
            for state in ('B','M'):
                if direct:
                    component['hbt'][state] = None
                    continue
                dt=model['instances'][driver['name']][state]['tier']
                remote=[p for p in receivers if model['instances'][p['name']][state]['tier']!=dt]
                if state=='M' and key in hbt_poses:
                    if bool(remote)!=(hbt_poses[key] is not None):
                        raise ValueError('prospective HBT geometry disagrees with tier crossing')
                    component['hbt'][state]=hbt_poses[key]
                    continue
                if not remote:
                    component['hbt'][state]=None;continue
                hm=model['hbt_models'][dt]['master']
                if g['hbts']:
                    old=data['instances'][g['hbts'][0]];xy=old['xy'];orient=old['orient']
                    if state=='B':
                        component['hbt'][state]={p:[v/units for v in geometry['pins'][g['hbts'][0]+'/'+p]['xy_dbu']] for p in ('BOT','TOP')}
                        continue
                elif state=='B':raise ValueError('B crossing lacks HBT')
                else:
                    box=data['instances'][driver['name']]['box'];master=geometry['masters'][hm]
                    xy=[(box[0]+box[2]-master['width'])//2,(box[1]+box[3]-master['height'])//2];orient='R0'
                    if terminal_geometry is not None:
                        from ..terminal_anchor import first_anchor
                        anchor=first_anchor(data,g,targets,suffixes=suffixes,
                                            hbt_master=hm,geometry=terminal_geometry)
                        xy=anchor['xy']
                        component['new_anchor']=anchor
                component['hbt'][state]={p:[v/units for v in placed_pin_xy(geometry['masters'][hm],p,xy,orient)] for p in ('BOT','TOP')}
            model['components'][key]=component
            if key in affected:model['affected_components'].append(key)
        except (ValueError,KeyError) as exc:
            model['unknown_input_components'].append({'component':key,'affected':key in affected,'reason':str(exc)})
    return model
