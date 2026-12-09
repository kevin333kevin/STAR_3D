"""Generate paired-closure proposals and bound initial-pool admission."""
from fractions import Fraction
from .bulk_inputs import native_frontier_inputs
from .bulk_core import derive_frontiers
from .inventory import component_groups
from .paired_closure import PairedClosureSearch
from .search_policy import merge_equivalent_descriptors

FAMILY = 'paired_closure_exchange'

def normalize(data, eligible, controls, slacks, entry, paths=()):
    suffixes=entry['tier_master_suffixes']
    norm=native_frontier_inputs(data,slacks,suffixes=suffixes,eligible=eligible,
        protected=controls['protected_incident_instances'],capacity_fraction=entry['constraints']['tier_capacity'])
    frontiers, diagnostics=derive_frontiers(norm['endpoint_sources'],norm['predecessors'],norm['cells'],norm['pairs'],
        protected=norm['protected'],max_depth=12,max_frontier_cells=64,max_visited_nodes=512)
    endpoints=sorted(e for e,v in slacks['max'].items() if v<0)
    masks={}
    for i,e in enumerate(endpoints):
        for n in frontiers.get(e,()):
            masks[n]=masks.get(n,0)|(1<<i)
    # Native data-path incidence keeps the actual traversed input branch.
    # Complete endpoint values supply the debt; repeated path rows count once.
    bits={e:1<<i for i,e in enumerate(endpoints)}
    observed_masks={}
    for path in paths:
        bit=bits.get(path.get('endpoint'),0)
        if path.get('mode')!='max' or not bit:
            continue
        for name in path.get('cells',()):
            observed_masks[name]=observed_masks.get(name,0)|bit
    cells=norm['cells']
    for n,c in cells.items():
        target=data['masters'].get(c['paired_master'],{})
        c['paired_area_dbu2']=target.get('width',0)*target.get('height',0)
        c['fixed']=c.get('status') in {'LOCKED','FIRM','COVER'}
        oldpins=data['masters'].get(c['master'],{}).get('pins',{})
        newpins=target.get('pins',{})
        if oldpins != newpins or not oldpins:
            c['eligible']=False
    nets={}
    for g in component_groups(data):
        members=sorted({p['name'] for p in g['endpoints'] if p['kind']=='I'})
        ordinary_tiers={cells[n]['tier'] for n in members}
        fixed=set(); port_unknown=False
        if len(g['hbts'])==1:
            hp=data['hbt_pins'][g['hbts'][0]]
            side={hp['BOT']['net']:'bottom',hp['TOP']['net']:'upper'}
        elif not g['hbts'] and len(ordinary_tiers)==1:
            side={net:next(iter(ordinary_tiers)) for net in g['nets']}
        else:
            side={}
        for p in g['endpoints']:
            if p['kind']=='B':
                if p['net'] in side: fixed.add(side[p['net']])
                else: port_unknown=True
        drivers=[p['name'] for p in g['endpoints'] if p['kind']=='I' and p['io']=='OUTPUT']
        supported=(bool(members) and not port_unknown and len(g['hbts'])<=1 and len(drivers)==1
                   and None not in (ordinary_tiers|fixed)
                   and all(p['io'] in ('INPUT','OUTPUT') for p in g['endpoints'])
                   and all(data['nets'][n]['sigtype']=='SIGNAL' for n in g['nets'])
                   and len(g['hbts'])==int(len(ordinary_tiers|fixed)>1))
        nets[g['key']]={'members':members,'fixed_tiers':sorted(fixed),'hbt_count':len(g['hbts']),
            'driver':drivers[0] if len(drivers)==1 else None,'supported':supported,
            'protected':bool(set(g['nets']) & set(controls['protected_nets'])
                             or set(g['hbts']) & set(controls['protected_hbts']))}
    core=data['core']; area=(core[2]-core[0])*(core[3]-core[1])
    limits={t:int(area*Fraction(str(v))) for t,v in entry['constraints']['tier_capacity'].items()}
    search=PairedClosureSearch(cells,nets,norm['baseline_area'],limits,masks,[-slacks['max'][e] for e in endpoints],
                               local_radius_dbu=int((entry['constraints'].get('ordinary_max_displacement_um') or 50)*data['dbu']),
                               observed_masks=observed_masks)
    return search,{'negative_endpoints':len(endpoints),'frontier_limits':{'depth':12,'cells':64,'visited_nodes':512},
                   'eligible_movable_count':len(search.eligible),'component_count':len(nets),
                   'reported_negative_path_cells':len(observed_masks),
                   'unsupported_component_count':sum(not n['supported'] for n in nets.values())}


def propose_paired_closures(data, endpoints, *, eligible, control_scope, entry, paths=()):
    solver, graph = normalize(data, eligible, control_scope, endpoints, entry, paths)
    result = solver.search()
    descriptors = []
    for ordinal, proposal in enumerate(result['proposals']):
        cid = 'paired_closure_' + str(ordinal)
        descriptors.append({
            'candidate_id':cid,
            # Compatibility token for existing lineage plumbing, NOT a hash.
            'descriptor_digest':cid,
            'family':FAMILY, 'targets':proposal['targets'], 'lane':'tns',
            'lane_score':proposal['primary_observed_pressure_ns'] or proposal['primary_pressure_ns'],
            'source':'current_fresh_B_paired_logical_closures',
            'rationale':'reported negative-path primary incidence before graph pressure; whole-net paired closure requires fresh whole-candidate measurement',
            'capacity_seed_id':cid, 'capacity_variant':0,
            'paired_closure_evidence':{**{k:v for k,v in proposal.items() if k!='targets'},
                'initial_ordinal':ordinal, 'initial_attempt_slot':(1,5,9)[ordinal],
                'fixed_B_reconstruction':True, 'native_measurement_required':True}})
    return {'descriptors':descriptors, 'graph':graph,
            **{k:v for k,v in result.items() if k!='proposals'},
            'native_calls':0, 'timing_gain_predicted':False}


def admit_initial_paired(pool, proposals, *, cap):
    """Inject AFTER ordinary donor expansion; reserve existing pool slots only.

    The paired core has already checked joint capacity, so its closure maps do
    not enter the ordinary-donor beam or acquire donor-variant hash identities.
    Exact duplicate maps retain the paired descriptor and existing lineage.
    Feedback refresh appends into remaining room and never truncates this pool.
    """
    paired = proposals['descriptors'][:3]
    merged = merge_equivalent_descriptors(paired + pool['descriptors'])
    final = merged[:max(0,cap)]
    admitted = [d['candidate_id'] for d in final if d.get('family') == FAMILY]
    families = list(pool.get('families',[]))
    if admitted and FAMILY not in families:
        families.append(FAMILY)
    return {**pool, 'families':families, 'descriptors':final,
            'paired_closure_admission':{'generated':len(paired), 'admitted_ids':admitted,
                'stage':'after_existing_capacity_expansion', 'pool_cap':cap,
                'pool_count':len(final), 'initial_attempt_slots':[1,5,9],
                'adds_native_budget':False}}
