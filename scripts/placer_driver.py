#!/usr/bin/env python3
"""Invoke an installed upstream placer through a JSON argument template."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess

METHODS = {'cadb1051', 'cadb1021', 'cadb0013', 'cadb1049'}


def load_entry(config, method):
    if method not in METHODS:
        raise ValueError('Unsupported table placer: ' + method)
    entry = json.loads(Path(config).read_text())['methods'][method]
    argv = entry.get('argv')
    if not isinstance(argv, list) or not argv or not all(isinstance(x, str) for x in argv):
        raise ValueError('Placer argv must be a nonempty list of strings')
    for token in ['{input}', '{output}']:
        if not any(token in x for x in argv):
            raise ValueError('Placer argv must contain ' + token)
    cwd = Path(entry['cwd']).expanduser().resolve(strict=True) if entry.get('cwd') else None
    if cwd and not cwd.is_dir():
        raise ValueError('Placer cwd must be a directory')
    program = Path(argv[0]).expanduser()
    if not program.is_absolute() and '/' in argv[0]:
        program = ((cwd or Path.cwd()) / program).resolve()
    if program.is_absolute():
        executable = str(program) if program.is_file() and os.access(program, os.X_OK) else None
    else:
        executable = shutil.which(argv[0])
    if not executable:
        raise ValueError('Upstream placer executable is unavailable: ' + argv[0])
    return dict(argv=[executable] + argv[1:], cwd=cwd)


def execute(config, input_path, output_path, method, design):
    entry = load_entry(config, method)
    source = Path(input_path).resolve(strict=True)
    target = Path(output_path).resolve()
    if target.exists():
        raise ValueError('Refusing to overwrite placer output: ' + str(target))
    mapping = {'{input}': str(source), '{output}': str(target), '{method}': method, '{design}': design}
    argv = []
    for word in entry['argv']:
        for before, after in mapping.items():
            word = word.replace(before, after)
        argv.append(word)
    # Preserve argument boundaries; no shell expansion or LLM interpretation.
    subprocess.run(argv, cwd=entry['cwd'], check=True)
    if not target.is_file() or target.stat().st_size == 0:
        raise ValueError('Upstream placer did not produce a nonempty native output')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('input', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('method', choices=sorted(METHODS))
    parser.add_argument('design')
    args = parser.parse_args()
    execute(args.config, args.input, args.output, args.method, args.design)


if __name__ == '__main__':
    main()
