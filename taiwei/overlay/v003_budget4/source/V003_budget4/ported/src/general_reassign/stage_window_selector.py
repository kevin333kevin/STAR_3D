"""Pre-cutoff stage-exposure allocation; scores are not predicted gains.

Candidates are original coverage-ranked logical-net windows with unique
component and exact driver_pin. Stage rows must come from validated native
ordinary_stages: endpoint -> list of equal-worst path-tag stage-row lists.
Unsupported endpoints are omitted, never invented as zero-delay traces.
"""
import math


def select_windows(candidates, endpoint_slacks, stage_rows, limit=8):
    if limit < 1:
        return [], {'reason': 'zero_budget'}
    if len({row['component'] for row in candidates}) != len(candidates):
        raise ValueError('candidate components must be unique before stage selection')
    negative = {e:-float(s) for e,s in endpoint_slacks.items()
                if s is not None and math.isfinite(float(s)) and float(s)<0}
    valid = {e:tags for e,tags in stage_rows.items() if e in negative and tags
             and all(rows and all(math.isfinite(float(r['delay_ns'])) and r['delay_ns']>=0 for r in rows)
                     and sum(r['delay_ns'] for r in rows)>0 for rows in tags)}
    worst = {e for e,d in negative.items() if d == max(negative.values(),default=0)}
    by_pin = {}
    for e,tags in valid.items():
        pins = {r['output_pin'] for rows in tags for r in rows}
        for pin in pins:
            fractions = [sum(r['delay_ns'] for r in rows if r['output_pin']==pin)/
                         sum(r['delay_ns'] for r in rows) for rows in tags]
            by_pin.setdefault(pin,{})[e] = min(fractions)
    total = sum(negative.values()) or 1.
    scores = {}
    for row in candidates:
        if 'exposure_output_pins' in row:
            # A fixed PI has no cell arc. Score its ordinary receiver stages
            # against the same full-path denominator as ordinary drivers.
            pins = set(row['exposure_output_pins'])
            fractions = {e: min(sum(r['delay_ns'] for r in rows if r['output_pin'] in pins) /
                                sum(r['delay_ns'] for r in rows) for rows in tags)
                         for e, tags in valid.items()
                         if any(r['output_pin'] in pins for rows in tags for r in rows)}
        else:
            fractions = by_pin.get(row['driver_pin'],{})
        scores[row['component']] = {
            'wns_exposure': sum(fractions.get(e,0.) for e in worst)/max(1,len(worst)),
            'weighted_stage_exposure': sum(negative[e]*f for e,f in fractions.items())/total,
            'matched_negative_endpoints': len(fractions)}
    # Fixed 1/2 coverage, 1/4 worst-path, remainder weighted-stage allocation.
    # Fractions are configuration-independent structural coverage quotas.
    ccount=math.ceil(limit*.5);wcount=math.ceil((limit-ccount)*.5)
    counts={'coverage':ccount,'wns':wcount,'weighted_stage':limit-ccount-wcount}
    ordered = {'coverage':list(candidates),
        'wns':sorted(candidates,key=lambda r:(-scores[r['component']]['wns_exposure'],r['component'])),
        'weighted_stage':sorted(candidates,key=lambda r:(-scores[r['component']]['weighted_stage_exposure'],r['component']))}
    selected=[];seen=set();lanes={}
    for lane,count in counts.items():
        if count <= 0:
            continue
        for row in ordered[lane]:
            if row['component'] in seen:continue
            if lane!='coverage' and scores[row['component']]['wns_exposure' if lane=='wns' else 'weighted_stage_exposure']<=0:continue
            seen.add(row['component']);selected.append(row);lanes[row['component']]=lane
            count-=1
            if count==0:break
    for row in candidates:
        if len(selected)>=limit:break
        if row['component'] not in seen:
            seen.add(row['component']);selected.append(row);lanes[row['component']]='coverage_fill'
    return selected,{'lanes':lanes,'scores':{r['component']:scores[r['component']]for r in selected},
                    'supported_debt_fraction':sum(negative[e]for e in valid)/total,
                    'exposure_is_not_predicted_gain':True}
