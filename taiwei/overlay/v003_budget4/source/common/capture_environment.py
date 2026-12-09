#!/usr/bin/env python3
"""Capture only variables referenced/exported by this flow, never shell secrets."""
import hashlib
import json
import os
from pathlib import Path
import re


def main():
    root = Path(os.environ['FLOW_HOME'])
    files = [root/'Makefile'] + list((root/'scripts_openroad').glob('*.tcl'))
    for key in ['DESIGN_CONFIG', 'PLATFORM_DIR']:
        value = os.environ.get(key)
        if value:
            p = Path(value)
            files += [p] if p.is_file() else list(p.glob('*.mk'))
    names = {'FLOW_HOME','DESIGN_CONFIG','DESIGN_NICKNAME','FLOW_VARIANT','NUM_CORES',
             'USE_FLOW','OPENROAD_EXE','YOSYS_EXE','PYTHON_EXE','LD_LIBRARY_PATH','PATH',
             'PIN3D_ALLOW_NET_FLOW','PIN3D_SPLIT_NET_FLOW','CELL_REASSIGN_ALGORITHM',
             'CELL_REASSIGN_DRT_PROFILE','CELL_REASSIGN_EXPORT_METRICS'}
    for path in files:
        text = path.read_text()
        names.update(re.findall(r'\bexport\s+([A-Z0-9_]+)', text))
        names.update(re.findall(r'(?:env\(|_get\s+|env_var_\w+\s+|source_env_var_if_exists\s+)([A-Z][A-Z0-9_]+)', text))
    env = {key:os.environ[key] for key in sorted(names) if key in os.environ and not re.search('SECRET|TOKEN|PASSWORD|CREDENTIAL', key)}
    identities = {}
    file_keys = ['OPENROAD_EXE','YOSYS_EXE','LIB_FILES','LEF_FILES','LEF_FILES_UPPER_COVER',
                 'LEF_FILES_BOTTOM_COVER','SDC_FILE','SET_RC_TCL','RCX_RULES','FASTROUTE_TCL',
                 'VERILOG_FILES','DESIGN_CONFIG','TECH_LEF','MAKE_TRACKS']
    for key in file_keys:
        for value in env.get(key,'').split():
            p = Path(value).resolve()
            if p.is_file():
                identities[str(p)] = dict(bytes=p.stat().st_size,sha256=hashlib.sha256(p.read_bytes()).hexdigest())
    flow_sources={str(p.resolve()):dict(bytes=p.stat().st_size,
        sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in files if p.is_file()}
    Path(os.environ['CELL_REASSIGN_ENV_OUTPUT']).write_text(json.dumps(
        dict(environment=env,files=identities,flow_source_files=flow_sources),indent=2)+'\n')


if __name__ == '__main__':
    main()
