"""Control distribution discovery from Liberty control pins and actual nets.

No instance/port name heuristics and no routed input.
"""
import re
from collections import defaultdict, deque
from pathlib import Path

from .audit import _cell_blocks
from .inventory import component_groups


def control_master_pins(data, libraries):
    result={}
    for library in libraries:
        for master,body in _cell_blocks(Path(library).read_text()).items():
            master=master.strip('"')
            if master not in data['masters']:
                continue
            pins=data['masters'][master]['pins']
            roles={}
            for role,expression in re.findall(r'\b(clear|preset|clocked_on|clocked_on_also)\s*:\s*"([^"]+)"\s*;',body):
                for pin in re.findall(r'[A-Za-z_][A-Za-z0-9_.$\[\]\\/]*',expression):
                    if pin in pins and pins[pin]['io']=='INPUT':
                        roles.setdefault(pin,set()).add(role)
            if roles:
                result[master]={p:sorted(r) for p,r in roles.items()}
    return result


def discover_controls(data, master_roles, clock_nets=()):
    groups=component_groups(data)
    pin_groups={}
    inputs=defaultdict(set)
    for index,group in enumerate(groups):
        for endpoint in group['endpoints']:
            if endpoint['kind']=='I':
                pin_groups[(endpoint['name'],endpoint['pin'])]=index
                if endpoint['io']=='INPUT':
                    inputs[endpoint['name']].add(index)
    queue=deque()
    terminals=[]
    for name,inst in data['instances'].items():
        for pin,roles in master_roles.get(inst['master'],{}).items():
            key=(name,pin)
            if key in pin_groups:
                queue.append(pin_groups[key])
                terminals.append({'instance':name,'pin':pin,'roles':roles})
    clock_nets=set(clock_nets)
    for index,group in enumerate(groups):
        if clock_nets.intersection(group['nets']):
            queue.append(index)
    visited=set();distribution=set();roots=set()
    while queue:
        index=queue.popleft()
        if index in visited:
            continue
        visited.add(index)
        for endpoint in groups[index]['endpoints']:
            if endpoint['kind']=='B' and endpoint['io']=='INPUT':
                roots.add(endpoint['name'])
            if endpoint['kind']!='I' or endpoint['io']!='OUTPUT':
                continue
            name=endpoint['name'];inst=data['instances'][name]
            distribution.add(name)
            if inst.get('sequential') or inst.get('block') or inst['master'] in master_roles:
                continue
            queue.extend(inputs.get(name,()))
    protected_nets={n for i in visited for n in groups[i]['nets']}
    protected_hbts={n for i in visited for n in groups[i]['hbts']}
    touching={e['name'] for i in visited for e in groups[i]['endpoints'] if e['kind']=='I'}
    return {'schema':'general_reassign_control_scope_v1',
        'control_terminals':terminals,'distribution_instances':sorted(distribution),
        'protected_incident_instances':sorted(touching),'protected_hbts':sorted(protected_hbts),
        'protected_nets':sorted(protected_nets),'primary_control_roots':sorted(roots),
        'method':'Liberty clear/preset/clocked_on input roles plus actual native clock nets; backward combinational fanin, stop at sequential/macros',
        'does_not_propagate_downstream_data_fanout':True}
