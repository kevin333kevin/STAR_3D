"""Shared release tooling. Standard library only; no EDA work on import."""
from pathlib import Path
import hashlib
import json
import subprocess

REPO = Path(__file__).resolve().parents[1]
V180 = Path('OpenROAD-3D-test/experiments/general_method_v1/development/v180_generalization_20260927')


def read(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    temp.write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + '\n')
    temp.replace(path)


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def artifact(path, kind='file', key=None):
    path = Path(path).resolve(strict=True)
    return dict(path=str(path), sha256=sha(path), bytes=path.stat().st_size,
                kind=kind, key=key or path.name)


def run(command, **kwargs):
    print('+ ' + ' '.join(map(str, command)), flush=True)
    return subprocess.run(list(map(str, command)), check=True, **kwargs)


def repositories(flow):
    names = {'open3dbench': ['open3dbench', 'open3dbench_openroad'],
             'taiwei': ['taiwei', 'orfs', 'taiwei_openroad']}[flow]
    lock = read(REPO/'upstream.lock.json')['repositories']
    return [(name, lock[name]) for name in names]
