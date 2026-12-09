#!/usr/bin/env python3
"""Observe an existing command without changing its arguments or exit status."""
import argparse
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import time
import uuid

from time_stage import append_record, summarize


def tool_executable(command):
    index=0
    if Path(command[index]).name=='env':
        index+=1
        while index<len(command) and re.match(r'^[A-Za-z_][A-Za-z0-9_]*=',command[index]):index+=1
    if index<len(command) and Path(command[index]).name=='time':
        index+=1
        while index<len(command) and command[index].startswith('-'):
            flag=command[index];index+=1
            if flag in ('-f','-o','--format','--output'):index+=1
    return command[index] if index<len(command) else command[0]


def metadata(stage, kind, record_id, parent_id):
    env = os.environ
    return dict(run_id=env.get('CELL_REASSIGN_RUN_ID', env.get('FLOW_VARIANT', 'standalone')),
                platform=env.get('CELL_REASSIGN_PLATFORM', env.get('PLATFORM', '')),
                design=env.get('DESIGN_NICKNAME', env.get('DESIGN_NAME', '')),
                algorithm=env.get('CELL_REASSIGN_ALGORITHM', 'none'),
                iteration=env.get('CELL_REASSIGN_ITERATION', ''),
                candidate_id=env.get('CELL_REASSIGN_CANDIDATE_ID', ''),
                stage=stage, kind=kind, record_id=record_id, parent_id=parent_id,
                started_utc=datetime.now(timezone.utc).isoformat())


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--stage', required=True)
    ap.add_argument('--kind', choices=['root', 'parent', 'leaf'], default='parent')
    ap.add_argument('command', nargs=argparse.REMAINDER)
    args = ap.parse_args()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command:
        ap.error('missing command')
    path = os.environ.get('CELL_REASSIGN_STAGE_RECORDS')
    if not path:
        os.execvp(command[0], command)
    record_id = uuid.uuid4().hex
    record = metadata(args.stage, args.kind, record_id, os.environ.get('CELL_REASSIGN_PARENT_ID', ''))
    record['command'] = command
    record['tool_executable'] = tool_executable(command)
    env = dict(os.environ, CELL_REASSIGN_PARENT_ID=record_id,CELL_REASSIGN_TOOL_EXE=record['tool_executable'])
    start = time.monotonic()
    try:
        code = subprocess.run(command, env=env).returncode
        record['status'] = 'ok' if code == 0 else 'failed'
    except OSError as exc:
        code = 127
        record.update(status='launch_failed', error=str(exc))
    record.update(returncode=code, wall_s=time.monotonic() - start)
    try:
        append_record(Path(path), record)
        summarize(Path(path), Path(path).with_name('stage_times.csv'), Path(path).with_name('stage_times.json'))
    except Exception as exc:
        print('stage timing export failed: ' + str(exc), file=sys.stderr)
        if code == 0:
            return 1
    return code if code >= 0 else 128 - code


if __name__ == '__main__':
    sys.exit(main())
