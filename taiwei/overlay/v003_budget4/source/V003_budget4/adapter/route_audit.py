"""Count observed native router entries, including failed attempts."""
import json
from pathlib import Path


def trace_path(environment):
    if environment.get('CELL_REASSIGN_ROUTER_RECORDS'):
        return Path(environment['CELL_REASSIGN_ROUTER_RECORDS'])
    return Path(environment['CELL_REASSIGN_STAGE_RECORDS']).with_name('router_calls.jsonl')


def route_calls(environment, candidate=None):
    path=trace_path(environment)
    rows=[json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path.exists() else []
    rows=[row for row in rows if row.get('run_id')==environment.get('CELL_REASSIGN_ROUTE_RUN_ID',environment.get('CELL_REASSIGN_RUN_ID'))]
    if candidate is not None:rows=[row for row in rows if row.get('candidate_id','')==candidate]
    entries=[row for row in rows if row.get('event')=='entered']
    return dict(detailed_route=sum(row['tool_call']=='detailed_route' for row in entries),
        step_dr=sum('step' in row['tool_call'] for row in entries),trace=str(path),
        candidate_id=candidate,observed_entries=entries)


def errors(calls, *, completed):
    result=[]
    if calls['step_dr']!=0:result.append('native step routing was entered')
    if calls['detailed_route']>1:result.append('native detailed_route entered more than once')
    if completed and calls['detailed_route']!=1:result.append('completed final must have exactly one native detailed_route entry')
    return result
