#!/usr/bin/env python3
"""Offline native builds from this package; never invokes OpenROAD or Docker."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import sysconfig
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--only', choices=['v180'], default='v180')
    args = ap.parse_args()
    if sys.implementation.name != 'cpython' or sys.version_info[:2] != (3, 9):
        ap.error('Use CPython 3.9 with development headers. The supported flow environment is CPython 3.9.')
    cxx = shlex.split(os.environ.get('CXX', 'g++'))
    flags = ['-O3', '-ffp-contract=off', '-std=c++17']
    receipts = []

    def build(sources, destination, extra):
        start = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix='native-build-') as tmp:
            binary = Path(tmp) / destination.name
            command = cxx + flags + extra + list(map(str, sources)) + ['-o', str(binary)]
            print('Building', destination.relative_to(ROOT), flush=True)
            subprocess.run(command, check=True)
            destination.write_bytes(binary.read_bytes())
            destination.chmod(0o755)
        receipts.append({'output': str(destination.relative_to(ROOT)), 'wall_s': time.perf_counter() - start,
                         'sha256': hashlib.sha256(destination.read_bytes()).hexdigest(),
                         'flags': flags + extra, 'sources': [str(p.relative_to(ROOT)) if p.is_relative_to(ROOT) else p.name for p in sources]})

    if args.only in ('all', 'v180'):
        helper = ROOT / 'source/native_helpers'
        original = helper / 'openroad'
        electrical = ROOT / 'source/v180/src/general_reassign/electrical'
        includes = [original / 'src/stt/include', original / 'src/odb/include',
                    original / 'src/utl/include', helper / 'vendor/include']
        extra = ['-pthread', '-DLEMON_ONLY_TEMPLATES'] + ['-I' + str(p) for p in includes]
        with tempfile.TemporaryDirectory(prefix='flute-tables-') as tmp:
            generated = []
            for name, symbol in [('POWV9', 'powv9'), ('POST9', 'post9')]:
                data = original / ('src/stt/src/flt/etc/' + name + '.dat')
                cpp = Path(tmp) / (name + '.cpp')
                # Byte-for-byte data encoding of original MakeDatVar.tcl, without its shell dependency.
                encoded = base64.b64encode(data.read_bytes()).decode('ascii')
                cpp.write_text('#include <string>\nnamespace stt::flt {\nstd::string ' + symbol + ' = "' + encoded + '";\n}\n')
                generated.append(cpp)
            build([electrical / 'tree_server.cpp', original / 'src/stt/src/pdr/src/pd.cpp',
                   original / 'src/stt/src/flt/flute.cpp'] + generated,
                  electrical / 'tree_server', extra)
    builddir = ROOT / 'build'
    builddir.mkdir(exist_ok=True)
    receipt = {'python': sys.version, 'abi': sysconfig.get_config_var('SOABI'),
               'compiler': subprocess.check_output(cxx + ['--version'], text=True).splitlines()[0],
               'builds': receipts}
    (builddir / 'native_build.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print('Built', len(receipts), 'native artifacts. No EDA flow was run.')


if __name__ == '__main__':
    main()
