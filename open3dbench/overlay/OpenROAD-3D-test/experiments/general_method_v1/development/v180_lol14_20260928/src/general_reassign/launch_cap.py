"""Cap-only nomination from same-invocation LaunchBoundaries feature caches.

No model, scheduling, capacity solver, state, file IO or timing-gain estimate.
"""
from collections import defaultdict
from math import isfinite

EPS = 1e-9  # Same tolerance as v35 LaunchBoundaries.measure.


def input_load(near_caps, remote_count, hbt_input_cap):
    return sum(near_caps) + (hbt_input_cap if remote_count else 0)


# Static cap/arc-metadata adapter ported from v35; no LUT lookup.
class LaunchBoundaries:
    def __init__(self,data,groups,paths,endpoints,libraries,suffixes,tier_of,hbt_masters):
        self.data=data;self.libs=libraries;self.suffixes=suffixes;self.tier=tier_of
        self.cap_cache={};self.boundaries={};self.unknown=[]
        pin_group={p['name']+'/'+p['pin']:g for g in groups for p in g['endpoints'] if p['kind']=='I'}
        # Infer input direction from actual B connections, never master names.
        choices=defaultdict(set)
        for g in groups:
            drivers=[p for p in g['endpoints'] if p['io']=='OUTPUT']
            if len(drivers)!=1 or drivers[0]['kind']!='I' or len(g['hbts'])!=1:continue
            driver=drivers[0];h=g['hbts'][0];hm=data['instances'][h]['master']
            dt=tier_of(data['instances'][driver['name']]['master'],suffixes)
            for pin,meta in data['hbt_pins'][h].items():
                if meta.get('net')==driver['net'] and data['masters'][hm]['pins'][pin]['io']=='INPUT':
                    choices[dt].add((hm,pin))
        self.hbt_inputs={t:next(iter(c)) for t,c in choices.items() if len(c)==1}
        for path in paths:
            if path.get('mode')!='max' or endpoints.get(path['endpoint'],0)>=0:continue
            ordinary=[p for p in path['points'] if p['master'] not in hbt_masters]
            if len(ordinary)<2:continue
            a,b=ordinary[:2]
            if '/' not in a['pin'] or '/' not in b['pin']:continue
            an,ap=a['pin'].rsplit('/',1);bn,bp=b['pin'].rsplit('/',1)
            inst=data['instances'].get(an,{})
            if an!=bn or not inst.get('sequential') or a['master']!=inst.get('master') or b['master']!=inst.get('master'):continue
            try:
                # Arc metadata only, never delay/transition LUT lookup.
                arcs=libraries[inst['master']].pin(inst['master'],bp).children('timing')
                edge='rising_edge' if a['polarity']=='rise' else 'falling_edge'
                if not any(x.attrs.get('timing_type')==edge and ap in str(x.attrs.get('related_pin','')).split()
                           and x.children('cell_'+b['polarity']) for x in arcs):continue
                g=pin_group[b['pin']];key=(a['pin'],b['pin'],a['polarity'],b['polarity'])
                value=self.boundaries.setdefault(key,{'component':g,'driver':an,'master':inst['master'],'endpoints':set()})
                value['endpoints'].add(path['endpoint'])
            except (KeyError,ValueError) as exc:self.unknown.append({'pin':b['pin'],'reason':str(exc)})
        self.base={}
        for key,b in self.boundaries.items():
            try:self.base[key]=self.partition(b,{},key[3])
            except (KeyError,ValueError,TypeError) as exc:self.base[key]={'unknown':str(exc)}

    def cap(self,master,pin,transition):
        key=(master,pin,transition)
        if key not in self.cap_cache:self.cap_cache[key]=self.libs[master].input_cap_ff(master,pin,transition)
        return self.cap_cache[key]

    def partition(self,boundary,targets,transition):
        d=self.data;g=boundary['component'];driver=boundary['driver']
        if targets.get(driver,boundary['master'])!=boundary['master']:raise ValueError('launch driver is not fixed')
        dt=self.tier(boundary['master'],self.suffixes)
        drivers=[p for p in g['endpoints'] if p['io']=='OUTPUT']
        if len(drivers)!=1 or len(g['hbts'])>1:raise ValueError('not a single-driver single-HBT component')
        near=[];remote=[];caps=[]
        for p in g['endpoints']:
            if p['kind']!='I':raise ValueError('external receiver capacitance/tier unknown')
            if p['io']=='OUTPUT':continue
            if p['io']!='INPUT':raise ValueError('bidirectional receiver')
            master=targets.get(p['name'],d['instances'][p['name']]['master'])
            tier=self.tier(master,self.suffixes)
            if tier is None:raise ValueError('receiver tier unknown')
            full=p['name']+'/'+p['pin']
            if tier==dt:near.append(full);caps.append(self.cap(master,p['pin'],transition))
            else:remote.append(full)
        hm,hp=self.hbt_inputs.get(dt,(None,None))
        if remote and hm is None:raise ValueError('HBT input direction absent or ambiguous in B')
        hcap=self.cap(hm,hp,transition) if remote else 0
        return {'near_receivers':near,'remote_receivers':remote,'near_pin_cap_ff':sum(caps),
            'hbt_present':bool(remote),'hbt_input_master':hm if remote else None,'hbt_input_pin':hp if remote else None,
            'hbt_input_cap_ff':hcap,'direct_input_cap_ff':input_load(caps,len(remote),hcap)}

    def measure(self,targets):
        rows=[];unknown=list(self.unknown)
        for key,b in self.boundaries.items():
            base=self.base[key]
            try:
                if 'unknown' in base:raise ValueError(base['unknown'])
                after=self.partition(b,targets,key[3]);delta=after['direct_input_cap_ff']-base['direct_input_cap_ff']
                if abs(delta)>EPS or base['hbt_present']!=after['hbt_present']:
                    rows.append({'CK_pin':key[0],'Q_pin':key[1],'input_transition':key[2],'output_transition':key[3],
                        'component':b['component']['key'],'endpoint_incidence':sorted(b['endpoints']),
                        'B':base,'M':after,'delta_direct_input_cap_ff':delta,
                        'hbt_count_delta':int(after['hbt_present'])-int(base['hbt_present'])})
            except (ValueError,KeyError,TypeError) as exc:unknown.append({'Q_pin':key[1],'reason':str(exc)})
        deltas=[x['delta_direct_input_cap_ff'] for x in rows]
        return {'changed_boundaries':rows,'unknown_launch_boundaries':unknown,
            'decreased':sum(v < -EPS for v in deltas),'increased':sum(v > EPS for v in deltas),
            'largest_decrease_ff':max([-v for v in deltas]+[0]),'largest_increase_ff':max(deltas+[0]),
            'scope':'observed fixed launch components only','wire_RC_included':False,
            'total_load_prediction':None,'CKQ_prediction':None,'timing_gain_prediction':None}


def _number(value):
    value = float(value)
    if not isfinite(value):
        raise ValueError("non-finite capacitance")
    return value


def boundary_signature(row):
    """Structural tuple; no digest and no generated component/net identifier.

    Receiver order and endpoint/report repetition do not change the identity.
    Scope the cache to one B invocation; it is not a cross-design identifier.
    """
    parts = [row[k] for k in (
        "CK_pin", "Q_pin", "input_transition", "output_transition")]
    for side in ("B", "M"):
        p = row[side]
        parts.append((
            tuple(sorted(p["near_receivers"])),
            tuple(sorted(p["remote_receivers"])),
            p["hbt_input_master"], p["hbt_input_pin"],
            p["hbt_present"], _number(p["hbt_input_cap_ff"]),
        ))
    return tuple(parts)


def measure_descriptor(boundaries, descriptor):
    """Optional v35 adapter: static input caps only, no LUT evaluation.

    v35 stores parse-time unknowns on the index separately from per-map
    measurement unknowns. Preserve both so incomplete observations cannot
    become a fully known nomination. Caller owns caching and resources.
    """
    return boundaries.measure(descriptor["targets"])


def completed_signatures(features_by_id, completed_records):
    """Only validated completed early records retire a decreased partition.

    A completed record may have other increases/unknowns; its individually
    known decreased partitions still received native timing evidence.
    """
    seen = []
    for record in completed_records:
        if record.get("status") != "complete" or record.get("timing_passed") is not True:
            continue
        feature = features_by_id.get(record.get("candidate_id"), {})
        for row in feature.get("changed_boundaries", []):
            try:
                if _number(row["delta_direct_input_cap_ff"]) >= -EPS:
                    continue
                signature = boundary_signature(row)
            except (KeyError, TypeError, ValueError):
                continue
            if signature not in seen:
                seen.append(signature)
    return seen


def _priority(feature, descriptor, seen):
    if not feature or feature.get("unknown_launch_boundaries") != []:
        return None
    if feature.get("increased", 0):
        return None
    novel = []
    try:
        for row in feature["changed_boundaries"]:
            delta = _number(row["delta_direct_input_cap_ff"])
            signature = boundary_signature(row)
            if delta > EPS:
                return None
            if delta < -EPS and signature not in seen:
                novel.append((signature, -delta))
        if not novel:
            return None
        largest = max(amount for _, amount in novel)
        return (-largest, len(descriptor["targets"])), novel
    except (KeyError, TypeError, ValueError):
        return None


def nominate(features_by_id, descriptors, completed_records, nominal):
    """Return (chosen_descriptor, event); never mutate caller inputs.

    descriptors: existing complete maps, already capacity/eligibility filtered
    and in original S0 order within the permitted mechanism/lane/seed layer.
    nominal: original descriptor (even if its features are unavailable).
    completed_records: actual early search_result flags, not compact records
    with timing_passed omitted. Caller excludes paired/S1 and owns one shared
    exploration opportunity. The returned override does NOT consume it.
    """
    seen = completed_signatures(features_by_id, completed_records)
    choices = []
    for position, descriptor in enumerate(descriptors):
        value = _priority(features_by_id.get(descriptor["candidate_id"]), descriptor, seen)
        if value is not None:
            priority, novel = value
            choices.append((priority, position, descriptor, novel))
    base = {"selected_candidate_id": nominal["candidate_id"], "override": False,
            "eligible_nominations": len(choices), "completed_partition_count": len(seen),
            "priority": None, "new_boundary_signatures": [],
            "timing_gain_prediction": None}
    if not choices:
        return nominal, dict(base, reason="no_known_new_decrease")
    best = min(choices, key=lambda item: (item[0], item[1]))
    # Nominal wins an equal electrical/size priority, regardless of list order.
    nominal_choice = next((c for c in choices if c[2]["candidate_id"] == nominal["candidate_id"]), None)
    if nominal_choice is not None and nominal_choice[0] == best[0]:
        best = nominal_choice
    priority, _, selected, novel = best
    signatures = []
    for signature, _ in novel:
        if signature not in signatures:
            signatures.append(signature)
    override = selected["candidate_id"] != nominal["candidate_id"]
    return selected, dict(base, selected_candidate_id=selected["candidate_id"], override=override,
                priority=priority, new_boundary_signatures=signatures,
                reason="new_partition_nomination" if override else "nominal_retained")
