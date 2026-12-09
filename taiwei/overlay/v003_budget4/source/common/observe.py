#!/usr/bin/env python3
"""Persistent monotonic-clock recorder for Tcl command boundaries."""
import json
import os
from pathlib import Path
import sys
import time
import uuid

from stage_process import metadata
from time_stage import append_record


def main():
    starts = {}
    path = Path(os.environ['CELL_REASSIGN_STAGE_RECORDS'])
    for line in sys.stdin:
        fields = line.rstrip('\n').split('\t')
        action = fields[0]
        if action == 'begin':
            stage, parent, command_hex = fields[1:]
            token = uuid.uuid4().hex
            record = metadata(stage, 'leaf', token, parent)
            record['command'] = bytes.fromhex(command_hex).decode('utf-8')
            record['tool_executable']=os.environ.get('CELL_REASSIGN_TOOL_EXE',os.environ.get('OPENROAD_EXE',''))
            starts[token] = (time.monotonic(), record)
            print(token, flush=True)
        elif action == 'end':
            token, code, kind = fields[1:]
            start, record = starts.pop(token)
            record.update(wall_s=time.monotonic()-start, returncode=int(code), kind=kind,
                          status='ok' if code == '0' else 'failed')
            append_record(path, record)
            print('ok', flush=True)
        elif action == 'router':
            append_record(path.with_name('router_calls.jsonl'),
                          dict(tool_call=fields[1], event=fields[2], argv=fields[3:],
                               run_id=os.environ.get('CELL_REASSIGN_RUN_ID'),
                               candidate_id=os.environ.get('CELL_REASSIGN_CANDIDATE_ID', ''),
                               tool_executable=os.environ.get('CELL_REASSIGN_TOOL_EXE',os.environ.get('OPENROAD_EXE','')),
                               pid=int(fields[-1]) if fields[-1].isdigit() else None))
            print('ok', flush=True)


if __name__ == '__main__':
    main()
