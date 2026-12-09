"""Bind untouched native STA scalars to their actual OpenDB pin identities."""
import re
from pathlib import Path
from general_reassign.common import write_json

POINT=re.compile(r'(\s[\^v]\s+)(.+)(\s+\([^()]*\)\s*)$')


def normalize_measurement(directory,data):
    directory=Path(directory)
    marker=directory/'native_name_binding.json'
    if marker.exists():return
    names=dict(data.get('sta_port_names',{}))
    for sta,actual in data.get('sta_instance_names',{}).items():
        for pin in data['all_iterms'][actual]:
            key=sta+'/'+pin
            if key in names and names[key]!=actual+'/'+pin:raise ValueError('ambiguous native pin name: '+key)
            names[key]=actual+'/'+pin
    changed=0
    for name in ('setup_paths.rpt','hold_paths.rpt'):
        path=directory/name;raw=path.read_text();(directory/(path.stem+'.native.rpt')).write_text(raw)
        output=[]
        for line in raw.splitlines(keepends=True):
            match=POINT.search(line)
            if match:
                key=match[2].strip();actual=names.get(key,key)
                if key!=actual:changed+=1;line=line[:match.start(2)]+actual+line[match.end(2):]
            output.append(line)
        path.write_text(''.join(output))
    for name in ('endpoints.tsv','endpoint_classification.tsv'):
        path=directory/name;raw=path.read_text();(directory/(path.stem+'.native.tsv')).write_text(raw)
        lines=raw.splitlines();output=[lines[0]]
        for line in lines[1:]:
            fields=line.split('\t');native=bytes.fromhex(fields[1]).decode();actual=names.get(native,native)
            changed+=native!=actual;fields[1]=actual.encode().hex();output.append('\t'.join(fields))
        path.write_text('\n'.join(output)+'\n')
    write_json(marker,dict(schema='target_native_sta_to_odb_name_binding_v1',
        authority='sta_to_db_inst and sta_to_db_port on actual loaded target DB',
        mapped_instances=len(data.get('sta_instance_names',{})),mapped_pins_and_ports=len(names),
        rewritten_identity_tokens=changed,numerical_values_changed=False,
        native_instance_to_db=data.get('sta_instance_names',{}),native_port_to_db=data.get('sta_port_names',{})))
