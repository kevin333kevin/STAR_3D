#!/usr/bin/env python3
"""Build the patched OpenROAD without replacing an upstream installation."""
import argparse
from pathlib import Path
import shutil
import subprocess
from common import REPO, artifact, run, write


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--flow',choices=['open3dbench','taiwei'],required=True)
    p.add_argument('--workspace',type=Path,required=True)
    p.add_argument('--jobs',type=int,default=4)
    p.add_argument('--image',default='star3d/open3dbench:8396d086')
    p.add_argument('--cmake-arg',action='append',default=[])
    a=p.parse_args()
    if a.jobs<1:p.error('--jobs must be positive')
    w=a.workspace.resolve()
    if a.flow=='open3dbench':
        context=w/'Open3DBench/OpenROAD-3D-test'
        ignore=context/'.dockerignore'
        expected=(REPO/'open3dbench/dockerignore').read_bytes()
        if ignore.exists() and ignore.read_bytes()!=expected:
            raise ValueError('Existing .dockerignore differs; use a fresh reproduction checkout')
        ignore.write_bytes(expected)
        run(['docker','build','--build-arg','BUILD_JOBS='+str(a.jobs),
            '--build-arg','DEP_BUILD_JOBS='+str(a.jobs),'-f',REPO/'open3dbench/Dockerfile','-t',a.image,context])
        cid=subprocess.check_output(['docker','create',a.image],text=True).strip()
        target=context/'release-tools/openroad'
        target.parent.mkdir(exist_ok=True)
        try:
            run(['docker','cp',cid+':/opt/openroad-src/build/src/openroad',target])
        finally:
            run(['docker','rm',cid])
        target.chmod(0o555)
        write(context/'release-tools/build.json',dict(artifact=artifact(target),image=a.image))
    else:
        root=w/'TaiWei/ORFS-Research/tools/OpenROAD'
        build=root/'build-cell-reassignment'
        # Install upstream build dependencies first. Prefixes are explicit user inputs.
        run(['cmake','-S',root,'-B',build,'-DCMAKE_BUILD_TYPE=Release',
             '-DENABLE_TESTS=OFF','-DBUILD_GUI=OFF','-DBUILD_PYTHON=OFF',
             '-DLINK_TIME_OPTIMIZATION=OFF',*a.cmake_arg])
        run(['cmake','--build',build,'--target','openroad','--parallel',a.jobs])
        target=w/'TaiWei/TaiWei-pin-3d/cell_reassignment/tools/openroad-cts-sinks'
        target.parent.mkdir(exist_ok=True)
        if target.exists():raise ValueError('Output binary exists; preserve it and choose a fresh workspace')
        shutil.copy2(build/'src/openroad',target);target.chmod(0o555)
        write(target.parent/'build.json',dict(artifact=artifact(target),source=str(root),cmake_args=a.cmake_arg))
    print('Built independent executable:',target)


if __name__=='__main__':
    main()
