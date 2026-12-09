"""Driver-local launch evidence, never endpoint timing or dispatch policy."""
from collections import Counter


def freeze(value):
    """Exact structural key; no digest, tolerance binning or candidate identity."""
    if isinstance(value,dict):return tuple((k,freeze(v)) for k,v in sorted(value.items()))
    if isinstance(value,(list,tuple)):return tuple(freeze(v) for v in value)
    return value


def launch_key(observation, model):
    s=observation['stage'];p=model['pins'][s['output']]
    master=model['instances'][p['instance']]['B']['master']
    return freeze((s['input'],s['output'],s['input_transition'],s['output_transition'],master,
        s['timing_type'],s.get('when'),s.get('when_policy'),s.get('arc_choices'),
        s['B_input']['slew_ns'],s['B_output']['slew_ns'],s['B_output']['load_ff']))


def collect_launches(model,engine):
    groups={};invalid=[]
    for obs in model.get('launch_observations',[]):
        try:key=launch_key(obs,model)
        except (KeyError,ValueError,TypeError,IndexError) as exc:
            invalid.append({'status':'unsupported','reason':str(exc),'observations':[obs],
                            'delta_CKQ_delay_ns':None,'delta_Q_slew_ns':None})
            continue
        groups.setdefault(key,[]).append(obs)
    rows=[]
    for observations in groups.values():
        first=observations[0];s=first['stage'];op=s['output'];ip=s['input']
        row={'status':'unsupported','CK_pin':ip,'Q_pin':op,
            'input_transition':s['input_transition'],'output_transition':s['output_transition'],
            'timing_type':s['timing_type'],'when':s.get('when'),'when_policy':s.get('when_policy'),
            'observations':observations,'component':None,'fixed_entry_verified':False,
            'delta_CKQ_delay_ns':None,'delta_Q_slew_ns':None,
            'estimate_kind':'B_anchored_NLDM_driver_only','full_path_supported_by_this_feature':False}
        try:
            b,m=engine.state(op,'B'),engine.state(op,'M')
            row.update(B_master=b['master'],M_master=m['master'],B_input_slew_ns=s['B_input']['slew_ns'])
            if not all(x.get('fixed_entry_verified') for x in observations):
                raise ValueError('launch entry or pose not verified fixed')
            if s['timing_type'] not in ('rising_edge','falling_edge'):
                raise ValueError('launch lacks verified sequential edge timing')
            if s['input_transition']!=('rise' if s['timing_type']=='rising_edge' else 'fall'):
                raise ValueError('launch clock edge mismatch')
            if b!=m or engine.xy(ip,'B')!=engine.xy(ip,'M') or engine.xy(op,'B')!=engine.xy(op,'M'):
                raise ValueError('launch master/tier/pins are not fixed')
            row['fixed_entry_verified']=True
            row['component']=engine.output_component[op]
            _,d,extra,clamps=engine.stage(s,dict(s['B_input']))
            row.update(status='estimated',B_report_load_ff=d['B_load_ff'],anchored_M_load_ff=d['M_load_ff'],
                model_B_load_ff=d['model_B_load_ff'],model_M_load_ff=d['model_M_load_ff'],
                delta_load_ff=d['M_load_ff']-d['B_load_ff'],delta_CKQ_delay_ns=d['cell_delay_delta_ns'],
                B_Q_slew_ns=d['B_output_slew_ns'],M_Q_slew_ns=d['M_output_slew_ns'],
                delta_Q_slew_ns=d['M_output_slew_ns']-d['B_output_slew_ns'],
                extrapolated=extra,slew_clamps=clamps,electrical_identity_reused=d['electrical_identity_reused'])
        except (KeyError,ValueError,TypeError,IndexError) as exc:
            row['reason']=str(exc)
            # A successfully computed load survives a later launch LUT failure.
            # Never label it a delay estimate or substitute zero for unknown.
            work=engine.stage_workpoints.get(freeze((s,dict(s['B_input'])))) if row['fixed_entry_verified'] else None
            if work:
                row.update(work,status='load_only')
        rows.append(row)
    return rows+invalid


def finish_launches(rows,supported,unsupported,model):
    good={(x['endpoint'],x['id']) for x in supported}
    bad={(x.get('endpoint'),x['id']):x.get('reason','unsupported') for x in unsupported}
    completed=[]
    for source in rows:
        row={k:v for k,v in source.items() if k!='observations'}
        incidences={}
        for obs in source['observations']:
            tag=(obs['endpoint'],obs['id'])
            reason=bad.get(tag)
            status='unsupported' if reason is not None else 'supported_full_trace' if tag in good else 'unavailable'
            if obs.get('tail_parse_status')=='unsupported':
                status='unsupported';reason=obs.get('tail_parse_reason','tail parse unsupported')
            incidences[tag]={'endpoint':tag[0],'id':tag[1],'status':status,'reason':reason}
        row['trace_incidences']=[incidences[k] for k in sorted(incidences)]
        row['endpoint_incidence']=sorted({e for e,_ in incidences})
        row['unsupported_successors']=[x for x in row['trace_incidences'] if x['status']!='supported_full_trace']
        comp=model['components'].get(row.get('component'),{})
        receivers=set(comp.get('receivers',[]))
        proven={p for t in supported for c,p in t.get('covered_receivers',[]) if c==row.get('component')}
        row['unknown_receiver_incidences']=sorted(receivers-proven)
        row['receiver_count']=len(receivers)
        row['receiver_coverage_scope']='component_any_supported_trace'
        completed.append(row)
    return completed


def partial_launch_features(rows):
    """Expose deduplicated signed vectors; no fabricated slack, TNS or key."""
    return {'groups':rows,'status_counts':dict(Counter(x['status'] for x in rows)),
        'endpoint_incidence_count':len({e for x in rows for e in x['endpoint_incidence']}),
        'full_support_unchanged':True,'dispatch_connected':False,
        'interpretation':'driver-local signed estimates; successor timing may remain unknown'}
