#!/usr/bin/env python3
"""Check or apply the release overlay to pinned, isolated upstream checkouts."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
from common import REPO, read, repositories, sha, write


def patch_environment(root):
    env=dict(os.environ)
    for key in ['GIT_DIR','GIT_WORK_TREE','GIT_INDEX_FILE']:
        env.pop(key,None)
    # A flow copy is nested inside another repository. Without a discovery
    # ceiling, git apply can silently skip its paths as outside that subdirectory.
    env['GIT_CEILING_DIRECTORIES']=str(Path(root).resolve().parent)
    return env


def patch_state(root, patch):
    # A pure insertion can apply twice; prefer the reverse check for generic patches.
    for state, reverse in [('installed', True), ('pending', False)]:
        command = ['git', 'apply', '--check', '--whitespace=nowarn']
        if reverse:
            command.append('--reverse')
        result = subprocess.run(command+[str(patch.resolve())], cwd=root,env=patch_environment(root),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if result.returncode == 0:
            return state
    raise ValueError('Patch conflicts with current files: '+str(patch))


def upstream_digest(repository, relative):
    result = subprocess.run(['git', '-C', str(repository), 'show', 'HEAD:' + str(relative)],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return hashlib.sha256(result.stdout).hexdigest() if result.returncode == 0 else None


def check_file(source, target, before=None, upstream=None):
    expected = sha(source)
    if target.is_symlink():
        raise ValueError('Refusing to replace a symlink: '+str(target))
    if not target.exists():
        return 'add'
    actual = sha(target)
    if actual == expected:
        return 'installed'
    recognized = [before] if isinstance(before, str) else (before or [])
    if actual in recognized:
        return 'replace'
    if upstream and actual == upstream_digest(*upstream):
        return 'replace'
    raise ValueError('Unrecognized existing file; refusing overwrite: '+str(target))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--flow', choices=['open3dbench', 'taiwei'], required=True)
    parser.add_argument('--workspace', type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='default: read-only validation')
    mode.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    workspace = args.workspace.resolve()
    for name, entry in repositories(args.flow):
        root = workspace/entry['path']
        actual = subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True).strip()
        if actual != entry['commit']:
            raise ValueError(name+' revision mismatch: '+actual)
    if args.flow == 'open3dbench':
        project = workspace/'Open3DBench'
        flow = project/'OpenROAD-3D-test/flow'
        pristine_flow = project/'OpenROAD-3D/flow'
        native = project/'OpenROAD-3D-test/openroad-src'
        patches = [(native, REPO/'open3dbench/patches/openroad.patch')]
        # The library patch targets the isolated copy of the upstream flow.
        patches.append((flow if flow.exists() else pristine_flow,
                        REPO/'open3dbench/patches/0001-complete-upper-inverters.patch'))
    else:
        project = workspace/'TaiWei'
        patches = [(project/'TaiWei-pin-3d', REPO/'taiwei/patches/flow.patch'),
                   (project/'ORFS-Research/tools/OpenROAD', REPO/'taiwei/patches/openroad.patch'),
                   (project/'TaiWei-pin-3d', REPO/'taiwei/patches/input-parameters.patch')]
    patch_plan = [(root, patch, patch_state(root, patch)) for root, patch in patches]
    operations = []
    receipt=project/'.cell-reassignment-install.json'
    previously_installed={r['destination']:r['sha256'] for r in read(receipt)['files']} if receipt.exists() else {}
    for base, target_root in [(REPO/args.flow/'overlay', project),
                              (REPO/args.flow/'openroad-overlay',
                               native if args.flow == 'open3dbench' else project/'ORFS-Research/tools/OpenROAD')]:
        if not base.exists():
            continue
        for source in sorted(base.rglob('*')):
            if not source.is_file() or source.suffix in {'.so', '.a', '.pyc'} or source.name == 'tree_server' or '__pycache__' in source.parts:
                continue
            relative = source.relative_to(base)
            target = target_root/relative
            check_target = target
            upstream = (target_root, relative) if base.name == 'openroad-overlay' else None
            if base.name == 'overlay' and args.flow == 'open3dbench':
                upstream = (project, relative)
            elif base.name == 'overlay' and relative.parts[0] in ['TaiWei-pin-3d', 'ORFS-Research']:
                upstream = (project/relative.parts[0], Path(*relative.parts[1:]))
            if args.flow == 'open3dbench' and str(relative).startswith('OpenROAD-3D-test/flow/'):
                original = relative.relative_to('OpenROAD-3D-test/flow')
                upstream = (project, Path('OpenROAD-3D/flow') / original)
                if not flow.exists():
                    check_target = pristine_flow/original
            state = check_file(source, check_target,
                previously_installed.get(str(target)), upstream)
            operations.append((source, target, state))
    print('Verified revisions; patches:', {p.name: s for _, p, s in patch_plan})
    print('Overlay files:', len(operations), '; pending:', sum(s != 'installed' for _, _, s in operations))
    if not args.apply:
        return
    if args.flow == 'open3dbench' and not flow.exists():
        shutil.copytree(pristine_flow, flow, ignore=shutil.ignore_patterns('logs','reports','results','objects','__pycache__'))
        patch_plan[-1] = (flow, patch_plan[-1][1], patch_plan[-1][2])
    for root, patch, state in patch_plan:
        if state == 'pending':
            subprocess.run(['git', 'apply', '--whitespace=nowarn', str(patch)], cwd=root,
                           env=patch_environment(root),check=True)
            if patch_state(root,patch)!='installed':
                raise ValueError('Patch did not change the intended target: '+str(patch))
    for source, target, state in operations:
        if state != 'installed':
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    write(project/'.cell-reassignment-install.json', dict(flow=args.flow,
        release=str(REPO), files=[dict(destination=str(t), sha256=sha(s)) for s, t, _ in operations]))
    print('Installed:', project)


if __name__ == '__main__':
    main()
