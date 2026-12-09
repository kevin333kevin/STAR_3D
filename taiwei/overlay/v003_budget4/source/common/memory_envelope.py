"""Put all validation/controller invocations under one 128 GB cgroup."""
import os
from pathlib import Path
import subprocess
import sys

SLICE='taiwei-v180-validation.slice'
LIMIT=128000000000


def ensure_bound():
    entries=Path('/proc/self/cgroup').read_text().splitlines()
    unified=next((line.split(':',2)[2] for line in entries if line.startswith('0::')),None)
    if unified:
        ancestors=Path('/sys/fs/cgroup'+unified)
        for path in [ancestors,*ancestors.parents]:
            if path.name==SLICE:
                maximum=path.joinpath('memory.max').read_text().strip()
                if maximum=='max' or int(maximum)>LIMIT:
                    raise RuntimeError('shared validation memory limit exceeds 128 GB')
                return
    subprocess.run(['systemctl','--user','set-property','--runtime',SLICE,
                    'MemoryMax='+str(LIMIT),'MemorySwapMax=0'],check=True)
    # A scope inherits this invocation's working directory and environment.
    code=subprocess.run(['systemd-run','--user','--scope','--quiet','--slice='+SLICE,
                         '--property=MemoryMax=38000000000','--property=MemorySwapMax=0',
                         sys.executable,'-B',str(Path(sys.argv[0]).resolve()),*sys.argv[1:]],env=os.environ).returncode
    sys.exit(code)
