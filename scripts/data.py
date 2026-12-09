#!/usr/bin/env python3
"""Verify and safely extract data archives; project URLs are intentionally empty."""
import argparse
import json
from pathlib import Path
import subprocess
import tarfile
from common import REPO, read, sha

def extract(archive,out,expected):
    archive=Path(archive).resolve(strict=True);out=Path(out).resolve()
    if sha(archive)!=expected:raise ValueError('Archive SHA-256 mismatch: '+archive.name)
    out.mkdir(parents=True,exist_ok=True)
    # Stream decompression without making another uncompressed archive copy.
    proc=subprocess.Popen(['zstd','-dc',str(archive)],stdout=subprocess.PIPE)
    try:
        with tarfile.open(fileobj=proc.stdout,mode='r|')as tar:
            for m in tar:
                p=Path(m.name)
                if p.is_absolute()or'..'in p.parts or not(m.isfile()or m.isdir()):
                    raise ValueError('Unsafe archive member: '+m.name)
                target=out/p
                if target.exists()and target.is_symlink():raise ValueError('Refusing symlink: '+str(target))
                for parent in target.parents:
                    if parent==out.parent:break
                    if parent.is_symlink():raise ValueError('Refusing symlink ancestor: '+str(parent))
                if m.isfile()and target.exists():raise ValueError('Refusing to overwrite '+str(target))
                tar.extract(m,out,set_attrs=False)
        if proc.wait():raise ValueError('Decompression failed')
    finally:
        proc.stdout.close()
        if proc.poll()is None:proc.kill();proc.wait()

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--archive',type=Path)
    p.add_argument('--out',type=Path)
    p.add_argument('--show',action='store_true')
    a=p.parse_args();release=read(REPO/'release.json')
    if a.show:
        print(json.dumps(release,indent=2));return
    if not a.archive:
        if not release['zenodo_url']:p.error('The Zenodo URL is not configured. Set it after uploading, or use --archive and --out.')
        print('Download the archives listed at '+release['zenodo_url']+' and pass --archive and --out.');return
    if not a.out:p.error('--out is required')
    entries={r['filename']:r for r in release['archives']}
    if a.archive.name not in entries:p.error('Archive is not listed in this release')
    extract(a.archive,a.out,entries[a.archive.name]['sha256'])
    print('Verified and extracted '+a.archive.name)

if __name__=='__main__':main()
