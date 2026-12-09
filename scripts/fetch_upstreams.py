#!/usr/bin/env python3
"""Fetch fixed upstream revisions into a new reproduction workspace."""
import argparse
from pathlib import Path
import subprocess
from common import repositories, run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--flow', choices=['open3dbench', 'taiwei'], required=True)
    parser.add_argument('--workspace', type=Path, required=True)
    args = parser.parse_args()
    for name, entry in repositories(args.flow):
        root = args.workspace.resolve()/entry['path']
        if root.exists() and not (root/'.git').exists() and any(root.iterdir()):
            raise ValueError('Refusing to replace non-repository directory: '+str(root))
        if not (root/'.git').exists():
            root.parent.mkdir(parents=True, exist_ok=True)
            run(['git', 'clone', '--no-checkout', entry['url'], root])
        dirty = subprocess.check_output(['git', '-C', str(root), 'status', '--porcelain'], text=True)
        # A new --no-checkout clone has an empty index and is safe to check out.
        has_index = (root/'.git/index').exists() if (root/'.git').is_dir() else True
        if dirty and has_index:
            raise ValueError('Working tree has changes; use a fresh workspace: '+str(root))
        found = subprocess.run(['git', '-C', str(root), 'cat-file', '-e', entry['commit']+'^{commit}'],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if found.returncode:
            run(['git', '-C', root, 'fetch', 'origin', entry['commit']])
        run(['git', '-C', root, 'checkout', '--detach', entry['commit']])
        if name in ('open3dbench_openroad', 'orfs', 'taiwei_openroad'):
            run(['git', '-C', root, 'submodule', 'update', '--init', '--recursive'])


if __name__ == '__main__':
    main()
