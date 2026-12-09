"""Run the target OpenROAD executable in isolated directories, with a ledger."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from general_reassign.common import write_json


class TargetRunner:
    def __init__(self, environment, flow, *, timeout_s=3600):
        self.environment = dict(environment)
        self.flow = Path(flow)
        self.timeout_s = timeout_s

    def run(self, script, work, *, label, environment=None):
        script = Path(script).resolve(strict=True)
        env = dict(self.environment, **(environment or {}))
        return self.run_command([env['OPENROAD_EXE'], '-no_init', '-threads',env['NUM_CORES'], '-exit', str(script)],
                                work,label=label,environment=env,script=str(script),kind='parent')

    def run_command(self, command, work, *, label, environment=None, script=None, kind='leaf'):
        work = Path(work)
        work.mkdir(parents=True,exist_ok=True)
        env = dict(self.environment, **(environment or {}))
        # Preserve inherited stage identity and shared cgroup; never launch a
        # sibling process outside the bounded design service.
        for key,value in os.environ.items():
            if key.startswith('CELL_REASSIGN_') and key not in env:
                env[key] = value
        if os.environ.get('CELL_REASSIGN_RUN_ID')==env.get('CELL_REASSIGN_RUN_ID') and os.environ.get('CELL_REASSIGN_PARENT_ID'):
            env['CELL_REASSIGN_PARENT_ID']=os.environ['CELL_REASSIGN_PARENT_ID']
        argv = [sys.executable, '-B', str(self.flow/'cell_reassignment/common/stage_process.py'),
                '--stage', label, '--kind',kind,'--', *map(str,command)]
        record = dict(label=label,command=argv,script=str(script),work=str(work),
                      tool_executable=str(command[0]),threads=int(env['NUM_CORES']),
                      started_unix=time.time(),status='started')
        write_json(work/'process.json',record)
        start = time.monotonic()
        with (work/'process.log').open('w') as log:
            proc = subprocess.Popen(argv,cwd=self.flow,env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
            try:
                code = proc.wait(timeout=self.timeout_s)
                record['status'] = 'ok' if code==0 else 'failed'
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid,signal.SIGTERM)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid,signal.SIGKILL);proc.wait()
                code = 124
                record['status'] = 'timeout'
        record.update(returncode=code,wall_s=time.monotonic()-start)
        write_json(work/'process.result.json',record)
        if code:
            raise RuntimeError(f'{label} failed ({code}); see {work / "process.log"}')
        return record


_BASELINE_INVENTORIES = {}


def read_inventory(path):
    from general_reassign.inventory import parse
    path=Path(path)
    if path.name=='inventory.log' and path.parent.name=='postcts':
        st=path.stat()
        key=(str(path.resolve()),st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)
        if key not in _BASELINE_INVENTORIES:
            _BASELINE_INVENTORIES[key]=parse(path)
        # Each preflight annotates its own root mapping. Nested baseline circuit
        # records remain read-only and are inherited by the forked policy arms.
        return dict(_BASELINE_INVENTORIES[key])
    return parse(path)
