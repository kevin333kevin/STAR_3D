"""Target checks supplement the retained source physical/timing checks."""
import csv
from collections import Counter
import math
from pathlib import Path
from general_reassign.audit import endpoint_audit as source_endpoint_audit
from general_reassign.electrical.liberty_tables import Library
from general_reassign.runner import read_metrics


def endpoint_audit(directory, baseline=None):
    directory = Path(directory)
    audit = source_endpoint_audit(directory)
    errors = []
    metrics=read_metrics(directory/'metrics.tsv')
    for key in ('setup_tns_ns','setup_wns_ns','hold_tns_ns','hold_wns_ns'):
        value=metrics.get(key)
        if not isinstance(value,(float,int)) or not math.isfinite(value):
            errors.append('missing/non-finite native timing metric: '+key)
    with (directory/'endpoint_classification.tsv').open() as input_file:
        rows=list(csv.DictReader(input_file,delimiter='\t'))
    native_unconstrained = {}
    for mode in ('max','min'):
        chosen = [r for r in rows if r['mode']==mode]
        names = [r['endpoint_hex'] for r in chosen]
        count = audit['meta'].get('native_endpoint_count')
        finite = [r for r in chosen if r['class']=='constrained']
        if len(names)!=len(set(names)) or len(names)!=count:
            errors.append(mode+': missing/duplicate native endpoint classification')
        if audit['meta'].get(mode+'_direct_queried_endpoints')!=count:
            errors.append(mode+': incomplete direct native query')
        if len(finite)!=audit['meta'].get(mode+'_direct_constrained_endpoints') or len(finite)!=audit['meta'].get(mode+'_constrained_unique_endpoints'):
            errors.append(mode+': native/report constrained endpoint count mismatch')
        if any(not math.isfinite(float(r['native_slack_ns'])) for r in finite):
            errors.append(mode+': non-finite constrained slack')
        native_unconstrained[mode] = sorted(r['endpoint_hex'] for r in chosen if r['class']=='native_unconstrained')
        if any(r['class'] not in {'constrained','no_fanout_output','native_unconstrained'} for r in chosen):
            errors.append(mode+': unclassified endpoint')
        if baseline is not None and native_unconstrained[mode]!=baseline['native_unconstrained'][mode]:
            errors.append(mode+': original constraint coverage changed')
    audit.update(errors=errors,native_unconstrained=native_unconstrained,
        classification_counts={mode:{kind:sum(r['mode']==mode and r['class']==kind for r in rows)
            for kind in ('constrained','no_fanout_output','native_unconstrained')} for mode in ('max','min')})
    audit['complete'] = audit['complete'] and audit['metrics_present'] and not errors
    return audit


def connectivity(before, after, targets):
    errors=[]
    if set(before['instances'])!=set(after['instances']):
        errors.append('instance identity/count changed')
    if before['all_iterms']!=after['all_iterms']:
        errors.append('signal/PG/disconnected pin-net roles changed')
    for name,old in before['instances'].items():
        observed=after['instances'].get(name,{})
        if observed.get('master')!=targets.get(name,old['master']):
            errors.append('master identity mismatch: '+name)
        for field in ('module','dont_touch','sequential','block','target_protected'):
            if observed.get(field)!=old.get(field):
                errors.append('instance property changed: '+name+':'+field)
        if (old.get('target_protected') or old.get('sequential') or old.get('block')
                or old.get('dont_touch') or old.get('status') in {'FIRM','LOCKED','COVER'}):
            for field in ('xy','orient','status','box'):
                if old.get(field)!=observed.get(field):
                    errors.append('protected pose/status changed: '+name+':'+field)
    return dict(passed=not errors,errors=errors,signal_and_pg_pin_net_identity_equal=before['all_iterms']==after['all_iterms'])


def signal_pin_directions(lib, cell):
    """Expand declared Liberty buses into the member names loaded by OpenSTA."""
    pins = {}
    for pin in cell.children('pin'):
        if len(pin.args) != 1 or pin.args[0] in pins:
            raise ValueError('ambiguous Liberty scalar pin identity')
        pins[pin.args[0]] = pin.attrs.get('direction', '').upper()
    types = {}
    for group in lib.root.children('type') + cell.children('type'):
        if len(group.args) != 1 or group.args[0] in types:
            raise ValueError('ambiguous Liberty bus type identity')
        types[group.args[0]] = group
    style = lib.root.attrs.get('bus_naming_style', '%s[%d]')
    if style.count('%s') != 1 or style.count('%d') != 1 or style.count('%') != 2:
        raise ValueError('unsupported Liberty bus naming style: ' + str(style))
    for bus in cell.children('bus'):
        if len(bus.args) != 1 or bus.children('pin'):
            raise ValueError('unsupported or ambiguous Liberty bus member declaration')
        bus_type = types.get(bus.attrs.get('bus_type'))
        if bus_type is None:
            raise ValueError('missing Liberty bus type: ' + str(bus.attrs.get('bus_type')))
        if (bus_type.attrs.get('base_type') != 'array'
                or bus_type.attrs.get('data_type') != 'bit'):
            raise ValueError('unsupported Liberty bus data type')
        first = int(bus_type.attrs['bit_from'])
        last = int(bus_type.attrs['bit_to'])
        width = int(bus_type.attrs['bit_width'])
        if width != abs(first - last) + 1 or width <= 0:
            raise ValueError('inconsistent Liberty bus width')
        direction = bus.attrs.get('direction', '').upper()
        if direction not in {'INPUT', 'OUTPUT', 'INOUT'}:
            raise ValueError('missing or unsupported Liberty bus direction')
        for index in range(min(first, last), max(first, last) + 1):
            name = style % (bus.args[0], index)
            if name in pins:
                raise ValueError('duplicate Liberty signal pin: ' + name)
            pins[name] = direction
    return pins


def liberty_coverage(data, paths):
    by_master={}
    for path in paths:
        lib=Library(path)
        for name,cell in lib.cells.items():
            if name in by_master: raise ValueError('ambiguous Liberty identity: '+name)
            by_master[name]=(lib,cell)
    errors=[]
    for master in sorted({i['master'] for i in data['instances'].values()}):
        if master not in by_master:
            errors.append('missing Liberty cell: '+master);continue
        lib,cell=by_master[master]
        pins=signal_pin_directions(lib,cell)
        for name,pin in data['masters'][master].get('pin_details',{}).items():
            if pin['sigtype'] in {'POWER','GROUND'}:
                continue  # Native PG pin/net coverage is checked independently.
            if name not in pins or pins[name]!=pin['io']:
                errors.append('missing/incompatible Liberty signal pin: '+master+'/'+name)
        if not all(math.isfinite(v) and v>0 for v in (lib.time_ns,lib.cap_ff)):
            errors.append('invalid Liberty units: '+master)
    counts=Counter(i['master'] for i in data['instances'].values())
    area=0.0;area_known=True;physical_matches=True
    for master,count in counts.items():
        if master not in by_master:area_known=False;continue
        try:value=float(by_master[master][1].attrs['area'])
        except (KeyError,TypeError,ValueError):area_known=False;continue
        if not math.isfinite(value) or value<0:area_known=False;continue
        area+=value*count
        dimensions=data['masters'][master]
        physical=dimensions['width']*dimensions['height']/data['dbu']**2
        if abs(value-physical)>1e-8:physical_matches=False
    return dict(complete=not errors,errors=errors,actual_masters_checked=len(counts),
                area=dict(liberty_area_library_units=area if area_known else None,
                    liberty_area_um2=area if area_known and physical_matches else None,
                    unit_verification='all used homogeneous Liberty cell areas equal loaded LEF width*height in um2' if area_known and physical_matches else 'library area retained in declared library units; um2 unverified'),
                pg_policy='native PG role and pin/net identity; original Nangate supply maps')


def design_summary(data, baseline=None):
    from general_reassign.inventory import tier
    suffixes=dict(bottom='_bottom',upper='_upper')
    masters=Counter(i['master'] for i in data['instances'].values())
    sides={side:dict(instance_count=0,physical_area_um2=0.0,master_count=0) for side in suffixes}
    for name,count in masters.items():
        side=tier(name,suffixes)
        if side in sides:
            master=data['masters'][name]
            sides[side]['instance_count']+=count
            sides[side]['master_count']+=1
            sides[side]['physical_area_um2']+=count*master['width']*master['height']/data['dbu']**2
    changed=[]
    if baseline is not None:
        changed=[dict(instance=name,source=old['master'],target=data['instances'][name]['master'])
            for name,old in baseline['instances'].items() if name in data['instances'] and old['master']!=data['instances'][name]['master']]
    return dict(tiers=sides,actual_master_counts=dict(sorted(masters.items())),
        moved_instance_count=len(changed),master_changes=changed,
        split_buffer_instances=sorted(name for name in data['instances'] if '__SPLITBUF__' in name),
        cross_tier_native_nets=sum(len({tier(data['instances'][p['name']]['master'],suffixes)
            for p in net['pins'] if p['kind']=='I'}-{None})>1 for net in data['nets'].values()))
