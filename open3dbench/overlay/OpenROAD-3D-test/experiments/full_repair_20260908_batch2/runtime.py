"""Runtime support for legal, once-per-tier baseline preparation."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
TREE = ROOT / "OpenROAD-3D-test"
HISTORY = TREE / "experiments/cell_reassignment_0901_20_method_test"
OLD = HISTORY / "repair_hbt_20260906/tools"
BINARY_SHA = "b0b036a87d26068a66beaab597c651d9ddf9e819768950b7ccd03133ea9720a5"
BINARY = HERE / "bin" / ("openroad-" + BINARY_SHA)
IMAGE = "sha256:2057c140e168ac90f0d09012c063da380f3521c35174678e965f746d8fa61662"
FLOW_MOUNT = "/opt/open3dbench/flow"
DESIGNS = {"jpeg": ("jpeg_encoder", "cadb1021"),
           "swerv": ("swerv", "cadb1021"),
           "bp_fe": ("bp_fe_top", "cadb0013")}
FIRST_RUN = HERE.parent / "full_repair_20260908/runs/run1"
SHARED_RESULTS = HERE.parent / "full_repair_20260908"
DISCOVERY = HERE.parent / "full_repair_extension_discovery_20260908/catalog.json"
DONT_USE = "TAPCELL_X1_upper FILLCELL_X1_upper AOI211_X1_upper OAI211_X1_upper TAPCELL_X1_bottom FILLCELL_X1_bottom AOI211_X1_bottom OAI211_X1_bottom"


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def artifact(path):
    p = Path(path).resolve(strict=True)
    return {"path": str(p), "sha256": sha(p), "bytes": p.stat().st_size}


def write_json(path, data):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
    tmp.replace(p)


def source_input(design):
    if design in ('jpeg', 'swerv'):
        base = HISTORY / "inv_library_original_flow_20260908_jpeg_swerv/runs" / design / "complete/flow/results/nangate45_3D" / design / "lol"
        return base / "4_cts.odb", base / "4_cts.sdc"
    if design == 'bp_fe':
        base = HISTORY / "small_design_runs/preopt_bp_fe_cadb0013_v1/bp_fe/flow/results/nangate45_3D/bp_fe/lol"
        # Original DPL/merge snapshot precedes preopt; 4_cts was overwritten.
        return base / "my_cts.odb", base / "1_synth.sdc"
    raise ValueError(design)


def command(argv, log, *, check=True):
    log = Path(log)
    log.parent.mkdir(parents=True, exist_ok=True)
    started = time.time()
    write_json(log.with_suffix(".command.json"), {"argv": list(map(str, argv)), "started": started})
    with log.open("x") as stream:
        process = subprocess.Popen(list(map(str, argv)), stdout=stream, stderr=subprocess.STDOUT)
        write_json(log.with_suffix(".process.json"), {"pid": process.pid, "started": started})
        rc = process.wait()
    write_json(log.with_suffix(".result.json"), {"returncode": rc, "elapsed_s": time.time()-started})
    if check and rc:
        raise RuntimeError(f"command failed ({rc}): {log}")
    return rc


def docker(flow, argv, env=None):
    args = ["docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}",
            "--entrypoint", "/bin/bash", "-v", f"{ROOT}:{ROOT}:ro",
            "-v", f"{HERE}:{HERE}:rw", "-v", f"{ROOT / 'Place-LoL'}:/opt/Place-LoL:ro"]
    if flow is not None:
        args += ["-v", f"{Path(flow).resolve()}:{FLOW_MOUNT}:rw", "-w", FLOW_MOUNT]
    for k, v in (env or {}).items():
        args += ["-e", f"{k}={v}"]
    args += [IMAGE, "-lc", shlex.join(list(map(str, argv)))]
    return args


def prepare_flow(dest, design):
    dest = Path(dest).resolve()
    dest.relative_to(HERE)
    shutil.copytree(TREE / "flow", dest, ignore=shutil.ignore_patterns(
        "results", "logs", "reports", "objects", "__pycache__", ".pytest_cache"))
    sys.path.insert(0, str(OLD))
    from library_policy import install_complete_upper
    write_json(dest / "library_policy.json", install_complete_upper(dest, TREE / "flow"))
    shutil.copy2(OLD / "fresh_liberty_coverage.tcl", dest / "scripts/fresh_liberty_coverage.tcl")
    for name in ("results", "logs", "reports"):
        (dest / name / "nangate45_3D" / design / "lol").mkdir(parents=True)
    return dest


def make_args(design, targets, *, threads=1, overrides=None):
    folder, method = DESIGNS[design]
    args = ["make", "-j1", "-f", "Makefile", "-f", str(HERE / "stages.mk"),
            f"DESIGN_CONFIG=designs/nangate45_3D/{folder}/config_lol.mk",
            f"METHOD={method}", "DEF_VARIANT=default", "PLACE_LOL_ROOT=/opt/Place-LoL",
            f"OPENROAD_EXE={BINARY}", f"OR_ARGS=-threads {threads}",
            f"NPROC={threads}", f"NUM_CORES={threads}", "DONT_USE_CELLS=" + DONT_USE,
            "SDC_FILE=" + str(source_input(design)[1])]
    args += [f"{k}={v}" for k, v in (overrides or {}).items()]
    return args + list(targets)


def make(flow, design, targets, log, env=None, *, threads=1, overrides=None, check=True):
    return command(docker(flow, make_args(design, targets, threads=threads, overrides=overrides), env), log, check=check)


def read_metrics(path):
    out = {}
    for line in Path(path).read_text().splitlines():
        key, value = line.split("\t", 1)
        out[key] = float(value)
    return out
