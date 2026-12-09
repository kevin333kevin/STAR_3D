#!/usr/bin/env python3
"""Build and install only the V180 native tree helper used by both flows."""
import argparse
from pathlib import Path
import shutil
import sys
from common import REPO, run, sha, write

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--workspace',type=Path,required=True)
    p.add_argument('--flow',choices=['open3dbench','taiwei'],required=True)
    a=p.parse_args()
    run([sys.executable,'-B',REPO/'native/tools/build_native.py','--only','v180'])
    source=REPO/'native/source/v180/src/general_reassign/electrical/tree_server'
    root=a.workspace.resolve()/('Open3DBench'if a.flow=='open3dbench'else'TaiWei')
    targets=[]
    for cpp in root.rglob('tree_server.cpp'):
        if sha(cpp)!=sha(source.with_suffix('.cpp')):
            raise ValueError('Native helper source differs: '+str(cpp))
        target=cpp.with_suffix('');shutil.copyfile(source,target);target.chmod(0o755)
        targets.append(dict(path=str(target.relative_to(root)),sha256=sha(target)))
    if not targets:raise ValueError('Install the source overlay first')
    write(root/'.star3d-native.json',dict(artifacts=targets,python=sys.version))

if __name__=='__main__':main()
