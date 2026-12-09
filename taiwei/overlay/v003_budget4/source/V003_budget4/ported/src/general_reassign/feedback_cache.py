"""Read-only observations reused during one adaptive repair trajectory."""
from functools import lru_cache
from pathlib import Path
from .inventory import parse


@lru_cache(maxsize=16)
def _parse_inventory(path, identity):
    return parse(Path(path))


def cached_feedback_inventory(path):
    p=Path(path).resolve()
    st=p.stat()
    return _parse_inventory(str(p),(st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns))
