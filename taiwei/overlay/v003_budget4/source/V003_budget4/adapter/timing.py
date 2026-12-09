"""Monotonic seconds for host phases using the flow's existing ledger."""
from contextlib import contextmanager
from datetime import datetime, timezone
import sys
import os
import time
import uuid
from pathlib import Path

COMMON = Path(__file__).resolve().parents[2] / 'common'
sys.path.insert(0, str(COMMON))
from time_stage import append_record, summarize


@contextmanager
def phase(environment, stage, *, candidate='', kind='leaf'):
    start = time.monotonic()
    record = dict(record_id=uuid.uuid4().hex, stage=stage, kind=kind,
        run_id=environment.get('CELL_REASSIGN_RUN_ID',''),
        platform=environment.get('PLATFORM','nangate45_3D'),
        design=environment.get('CELL_REASSIGN_DESIGN',environment.get('DESIGN_NICKNAME',environment.get('DESIGN_NAME',''))), algorithm=environment.get('CELL_REASSIGN_ALGORITHM','v180'),
        iteration=environment.get('CELL_REASSIGN_ITERATION',''),
        candidate_id=environment.get('CELL_REASSIGN_CANDIDATE_ID',candidate) or candidate, parent_id=environment.get('CELL_REASSIGN_PARENT_ID',''),
        tool_executable=sys.executable, started_utc=datetime.now(timezone.utc).isoformat())
    previous_parent=environment.get('CELL_REASSIGN_PARENT_ID')
    previous_global=os.environ.get('CELL_REASSIGN_PARENT_ID')
    owns_global=os.environ.get('CELL_REASSIGN_RUN_ID')==environment.get('CELL_REASSIGN_RUN_ID')
    environment['CELL_REASSIGN_PARENT_ID']=record['record_id']
    if owns_global:os.environ['CELL_REASSIGN_PARENT_ID']=record['record_id']
    try:
        yield record
    except BaseException:
        record.update(status='failed',returncode=1)
        raise
    else:
        record.update(status='ok',returncode=0)
    finally:
        if previous_parent is None:environment.pop('CELL_REASSIGN_PARENT_ID',None)
        else:environment['CELL_REASSIGN_PARENT_ID']=previous_parent
        if owns_global:
            if previous_global is None:os.environ.pop('CELL_REASSIGN_PARENT_ID',None)
            else:os.environ['CELL_REASSIGN_PARENT_ID']=previous_global
        record['wall_s'] = time.monotonic()-start
        if environment.get('CELL_REASSIGN_STAGE_RECORDS'):
            path = Path(environment['CELL_REASSIGN_STAGE_RECORDS'])
            append_record(path,record)
            summarize(path,path.with_suffix('.csv'),path.with_suffix('.json'))
