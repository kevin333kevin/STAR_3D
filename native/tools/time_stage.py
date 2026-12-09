#!/usr/bin/env python3
"""Linux wall-second stage recorder; use at existing flow boundaries on the target."""
import argparse
import csv
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import subprocess
import sys
import time
import uuid


def append_record(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + '\n')
        fh.flush()
        fcntl.flock(fh, fcntl.LOCK_UN)


def summarize(records, csv_path, json_path):
    rows = [json.loads(line) for line in records.read_text().splitlines() if line.strip()]
    groups = {}
    for row in rows:
        group = groups.setdefault(row['run_id'], {'leaf_work_s': 0.0, 'root_wall_s': None})
        if row['kind'] == 'leaf':
            group['leaf_work_s'] += row['wall_s']
        if row['kind'] == 'root':
            if group['root_wall_s'] is not None:
                raise ValueError('Multiple root records for run_id: ' + row['run_id'])
            group['root_wall_s'] = row['wall_s']
    fields = ['run_id', 'record_id', 'parent_id', 'stage', 'kind', 'platform', 'design', 'algorithm', 'iteration',
              'candidate_id', 'started_utc', 'wall_s', 'returncode', 'status']
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open('w', newline='') as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps({'unit': 'seconds', 'runs': groups, 'stages': rows,
        'accounting': 'Root is elapsed wall time. Sum leaves only as work; parallel leaves overlap. Do not sum roots/parents/children.'},
        indent=2, ensure_ascii=False, allow_nan=False) + '\n')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='mode', required=True)
    run = sub.add_parser('run')
    run.add_argument('--records', type=Path, required=True)
    for name in ('stage', 'run-id'):
        run.add_argument('--' + name, required=True)
    run.add_argument('--kind', choices=['leaf', 'parent', 'root'], default='leaf')
    run.add_argument('--record-id', default=None)
    for name in ('parent-id', 'platform', 'design', 'iteration'):
        run.add_argument('--' + name, default='')
    run.add_argument('--candidate-id', '--candidate', dest='candidate_id', default='')
    run.add_argument('--algorithm', choices=['none', 'v180'], default='none')
    run.add_argument('command', nargs=argparse.REMAINDER)
    export = sub.add_parser('export')
    export.add_argument('--records', type=Path, required=True)
    export.add_argument('--csv', type=Path, required=True)
    export.add_argument('--json', type=Path, required=True)
    args = ap.parse_args()
    if args.mode == 'export':
        summarize(args.records, args.csv, args.json)
        return 0
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command:
        ap.error('A command after -- is required')
    record = {name: getattr(args, name) for name in ('stage', 'run_id', 'kind', 'parent_id', 'platform',
                                                    'design', 'algorithm', 'iteration', 'candidate_id')}
    record.update(record_id=args.record_id or uuid.uuid4().hex,
                  started_utc=datetime.now(timezone.utc).isoformat(), command=command)
    start = time.perf_counter()
    try:
        code = subprocess.run(command).returncode
        status = 'ok' if code == 0 else ('signal' if code < 0 else 'failed')
    except OSError as exc:
        code, status = 127, 'launch_failed'
        record['error'] = str(exc)
    record.update(wall_s=time.perf_counter() - start, returncode=code, status=status)
    append_record(args.records, record)
    return code if code >= 0 else 128 - code


if __name__ == '__main__':
    sys.exit(main())
