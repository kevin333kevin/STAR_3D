"""One existing Liberty parse per invocation, shared by feature consumers."""
from pathlib import Path
from .electrical.liberty_tables import Library


def libraries_for(runtime):
    libraries = runtime.get('_shared_libraries')
    if libraries is None:
        parsed = [Library(p) for p in sorted(Path(runtime['bundle']).glob('lib_*.lib'))]
        libraries = {master: lib for lib in parsed for master in lib.cells}
        runtime['_shared_libraries'] = libraries
    return libraries
