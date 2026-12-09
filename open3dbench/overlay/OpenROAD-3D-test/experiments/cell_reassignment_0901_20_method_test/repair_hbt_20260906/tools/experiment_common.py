"""Input binding and runtime helpers for baseline preparation."""
from __future__ import annotations

import gzip
import hashlib
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import normalize_hbts as nh

OUT = Path(__file__).resolve().parents[1]
EXPERIMENT = OUT.parent
TREE = OUT.parents[2]
ANALYSIS = EXPERIMENT / "analysis_20260906"
IMAGE = "open3dbench/lol-refiner:8396d086-aesfix3"
FLOW_MOUNT = "/opt/open3dbench/flow"
DONT_USE = "TAPCELL_X1_upper FILLCELL_X1_upper AOI211_X1_upper OAI211_X1_upper TAPCELL_X1_bottom FILLCELL_X1_bottom AOI211_X1_bottom OAI211_X1_bottom"
GEOMETRY_IMPORT_LOCK = threading.Lock()
BINARY_PIN_LOCK = threading.RLock()
PINNED_BINARY_INFO = None
DESIGNS = {
    "aes": ("aes_cipher_top", "aes", "cadb1051"),
    "dynamic_node": ("dynamic_node_top_wrap", "dynamic_node", "cadb1051"),
    "ibex": ("ibex_core", "ibex", "cadb1021"),
    "jpeg": ("jpeg_encoder", "jpeg", "cadb1021"),
    "swerv": ("swerv", "swerv", "cadb1021"),
    "bp_fe": ("bp_fe_top", "bp_fe", "cadb0013"),
    "swerv_wrapper": ("swerv_wrapper", "swerv_wrapper", "cadb1049"),
    "bp_multi": ("bp_multi_top", "bp_multi", "cadb0013"),
    "ariane133": ("ariane133", "ariane133", "cadb0013"),
}


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text())


def write_json(path, data, *, exclusive=True):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x" if exclusive else "w") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False)
        stream.write("\n")


def relative_output(path):
    path = Path(path).resolve()
    path.relative_to(OUT)
    return path


def artifact(path):
    path = Path(path).resolve(strict=True)
    return {"path": str(path), "sha256": sha(path), "bytes": path.stat().st_size}


def configure_binary(manifest=None):
    """Pin one manifest for this process before launching design workers.

    The old default manifest remains immutable. New cohorts explicitly select
    binary.<sha256>.json; changing a manifest cannot silently change a live job.
    """
    global PINNED_BINARY_INFO
    with BINARY_PIN_LOCK:
        selected = Path(manifest or OUT / "binary.json").resolve(strict=True)
        info = read_json(selected)
        binary = Path(info["path"]).resolve(strict=True)
        if sha(binary) != info["sha256"]:
            raise RuntimeError("Frozen OpenROAD binary changed")
        info = {**info, "path": str(binary), "manifest": str(selected)}
        if PINNED_BINARY_INFO is not None:
            if PINNED_BINARY_INFO["sha256"] != info["sha256"] or PINNED_BINARY_INFO["path"] != info["path"]:
                raise RuntimeError("Cannot change a running process's pinned binary")
        else:
            PINNED_BINARY_INFO = info
        return binary


def fixed_binary():
    with BINARY_PIN_LOCK:
        if PINNED_BINARY_INFO is None:
            configure_binary()
        info = dict(PINNED_BINARY_INFO)
    binary = Path(info["path"])
    if sha(binary) != info["sha256"]:
        raise RuntimeError("Frozen OpenROAD binary changed")
    return binary


def freeze_binary(binary):
    """Archive a completed build for immutable tests; this is not certification."""
    binary = Path(binary).resolve(strict=True)
    digest = sha(binary)
    destination = OUT / "bin" / ("openroad-" + digest)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not destination.exists():
        shutil.copy2(binary, destination)
        destination.chmod(0o555)
    assert sha(destination) == digest
    info = artifact(destination)
    manifest = OUT / ("binary." + digest + ".json")
    if manifest.exists():
        if read_json(manifest) != info:
            raise RuntimeError("Existing binary manifest does not match artifact")
    else:
        write_json(manifest, info)
    if not (OUT / "binary.json").exists():
        write_json(OUT / "binary.json", info)
    return destination


def command_run(argv, log, *, cwd=None, env=None, check=True):
    log = relative_output(log)
    log.parent.mkdir(parents=True, exist_ok=True)
    meta = {"argv": list(map(str, argv)), "cwd": str(cwd) if cwd else None,
            "environment_overrides": env or {}, "started_unix": time.time(), "pid": os.getpid()}
    write_json(log.with_suffix(log.suffix + ".command.json"), meta)
    with log.open("x") as stream:
        p = subprocess.Popen(argv, cwd=cwd, env={**os.environ, **(env or {})},
                             stdout=stream, stderr=subprocess.STDOUT)
        write_json(log.with_suffix(log.suffix + ".process.json"), {"pid": p.pid, "started_unix": time.time()})
        rc = p.wait()
    write_json(log.with_suffix(log.suffix + ".result.json"),
               {"returncode": rc, "finished_unix": time.time(), "log": artifact(log)})
    if check and rc:
        raise RuntimeError(f"Command failed ({rc}); see {log}")
    return rc


def docker(flow, argv, env=None, *, binary=None):
    """Identical absolute paths plus the flow's conventional container alias."""
    command = ["docker", "run", "--rm", "--entrypoint", "/bin/bash",
               "-v", f"{TREE}:{TREE}:ro", "-v", f"{OUT}:{OUT}:rw",
               "-v", f"{TREE.parent / 'Place-LoL'}:/opt/Place-LoL:ro"]
    if flow is not None:
        command += ["-v", f"{flow}:{FLOW_MOUNT}:rw", "-w", FLOW_MOUNT]
    for name, value in (env or {}).items():
        command += ["-e", f"{name}={value}"]
    command += [IMAGE, "-lc", shlex.join(list(map(str, argv)))]
    return ["sg", "docker", "-c", shlex.join(command)]


def source_sdc(design):
    rows = read_json(ANALYSIS / "evidence.json")["rows"]
    row = next(r for r in rows if r["design"] == design and r["role"] == "baseline")
    if "input_sdc" in row["artifacts"]:
        return Path(row["artifacts"]["input_sdc"]["path"])
    return Path(row["input_manifest"]["source_sdc"])


def prepare_flow(destination, design):
    relative_output(destination)
    if Path(destination).exists():
        raise FileExistsError(destination)
    shutil.copytree(TREE / "flow", destination, ignore=shutil.ignore_patterns(
        "results", "logs", "reports", "objects", "__pycache__", ".pytest_cache"))
    from library_policy import install_complete_upper
    write_json(Path(destination) / "library_policy.json", install_complete_upper(destination, TREE / "flow"))
    shutil.copy2(OUT / "tools/fresh_liberty_coverage.tcl", Path(destination) / "scripts/fresh_liberty_coverage.tcl")
    for part in ("results", "logs", "reports"):
        (Path(destination) / part / "nangate45_3D" / design / "lol").mkdir(parents=True, exist_ok=True)
    return Path(destination)


def result_dir(flow, design):
    return Path(flow) / "results" / "nangate45_3D" / DESIGNS[design][1] / "lol"


def make_args(design, binary, *targets, overrides=None):
    folder, nickname, method = DESIGNS[design]
    args = ["make", "-j1", f"DESIGN_CONFIG=designs/nangate45_3D/{folder}/config_lol.mk",
            "DEF_VARIANT=default", f"METHOD={method}", "PLACE_LOL_ROOT=/opt/Place-LoL",
            f"OPENROAD_EXE={binary}", "OR_ARGS=-threads 1", "NUM_CORES=1",
            "DONT_USE_CELLS=" + DONT_USE,
            "SDC_FILE=" + str(source_sdc(design))]
    args += [f"{k}={v}" for k, v in (overrides or {}).items()]
    return args + list(targets)


def make(flow, design, targets, log, env=None, *, overrides=None, check=True):
    binary = fixed_binary()
    environment = {"FRESH_LIBERTY_COVERAGE_SCRIPT":FLOW_MOUNT + "/scripts/fresh_liberty_coverage.tcl", **(env or {})}
    return command_run(docker(flow, make_args(design, binary, *targets, overrides=overrides), environment),
                       log, check=check)


def normalize(input_db, output_db, report, clocks, ports, *, check_only=False):
    args = [sys.executable, str(OUT / "tools/normalize_hbts.py"), "--input", str(input_db),
            "--report", str(report), "--binary", str(fixed_binary()),
            "--port-tier-map", str(ports)]
    args += ["--check-only"] if check_only else ["--output", str(output_db)]
    for clock in clocks:
        args += ["--public-clock-net", clock]
    command_run(args, Path(report).with_suffix(".driver.log"))
    return read_json(report)


def inventory(input_db, destination):
    destination = relative_output(destination)
    destination.mkdir(parents=True, exist_ok=False)
    args = SimpleNamespace(binary=fixed_binary(), image=IMAGE, timeout=1200)
    data = nh.run_openroad(args, Path(input_db), destination, "dump")
    with gzip.open(destination / "inventory.json.gz", "wt") as stream:
        json.dump(data, stream)
    write_json(destination / "input.json", artifact(input_db))
    return data


def geometry_module():
    name = "repaired_experiment_original_legalizer"
    # Dataclasses require early sys.modules registration. Protect that partial
    # initialization from other design workers entering at the same time.
    with GEOMETRY_IMPORT_LOCK:
        if name not in sys.modules:
            spec = importlib.util.spec_from_file_location(name, EXPERIMENT / "run_no_overlap_legalization.py")
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            try:
                spec.loader.exec_module(module)
            except BaseException:
                sys.modules.pop(name, None)
                raise
        return sys.modules[name]


def geometry(data):
    m = geometry_module()
    insts = {n: m.Inst(n, v["master"], v["type"], tuple(v["box"]), tuple(v["xy"]),
                      v["orient"], v["status"], v["module"], 0)
             for n, v in data["instances"].items()}
    rows = [m.Row(str(i), tuple(r[:4]), tuple(r[4:6]), r[6]) for i, r in enumerate(data["rows"])]
    return m.geometry_audit(insts, rows), insts, rows


def geometry_passed(g):
    return all(g[k] == 0 for k in ("same_tier_overlap_count", "macro_overlap_count", "row_site_violation_count"))


def hbt_physical_signature(data):
    """Properties ordinary repair/legalization must not alter on existing HBTs."""
    keys = ("master", "box", "xy", "orient", "status", "module")
    return {n:{k:v[k] for k in keys} for n,v in data["instances"].items() if nh.is_hbt(v)}


def legalize(input_db, destination):
    """Restricted, symmetric row legalization; each failed trial is isolated."""
    destination = relative_output(destination)
    destination.mkdir(parents=True, exist_ok=False)
    data = inventory(input_db, destination / "before")
    g, insts, rows = geometry(data)
    write_json(destination / "geometry_before.json", g)
    output = destination / "legal.odb"
    if geometry_passed(g):
        shutil.copy2(input_db, output)
        write_json(destination / "status.json", {"passed": True, "changed": False, "output": artifact(output)})
        return output
    m = geometry_module()
    mandatory = set(g["row_site_violations"]) | {cell for cell, _ in g["macro_overlap_pairs"]}
    targets = m.exact_cover(insts, g["same_tier_overlap_pairs"], mandatory)
    target_file = destination / "targets.txt"
    target_file.write_text("".join(n + "\n" for n in sorted(targets)))
    trials = []
    for cap in (5, 10, 20, 50, 100, 180, 300):
        trial = destination / f"cap_{cap}"
        trial.mkdir()
        candidate = trial / "legal.odb"
        env = {"NO_OVERLAP_INPUT_DB": str(input_db), "NO_OVERLAP_TARGETS": str(target_file),
               "NO_OVERLAP_MAX_DISPLACEMENT_X_UM": str(cap), "NO_OVERLAP_MAX_DISPLACEMENT_Y_UM": str(cap),
               "NO_OVERLAP_TRIAL_REPORT": str(trial / "trial.txt"),
               "NO_OVERLAP_CHECK_REPORT": str(trial / "check.json"),
               "NO_OVERLAP_OUTPUT_DB": str(candidate)}
        rc = command_run(docker(None, [fixed_binary(), "-no_init", "-no_splash", "-exit",
                           EXPERIMENT / "no_overlap_legalize.tcl"], env), trial / "run.log", check=False)
        trials.append({"cap_um": cap, "returncode": rc})
        if rc or not candidate.is_file():
            continue
        after = inventory(candidate, trial / "after")
        ga, _, _ = geometry(after)
        write_json(trial / "geometry.json", ga)
        checks = {"geometry_passed": geometry_passed(ga),
                  "endpoint_groups_unchanged": nh.logical_fingerprint(data) == nh.logical_fingerprint(after),
                  "hbt_physical_properties_unchanged": hbt_physical_signature(data) == hbt_physical_signature(after),
                  "hbt_protection_unchanged": {n:v["dont_touch"] for n,v in data["instances"].items() if nh.is_hbt(v)} ==
                      {n:v["dont_touch"] for n,v in after["instances"].items() if nh.is_hbt(v)},
                  "masters_unchanged": {n:v["master"] for n,v in data["instances"].items()} ==
                      {n:v["master"] for n,v in after["instances"].items()}}
        if not all(checks.values()):
            raise RuntimeError(f"DPL postconditions failed: {checks}; {trial}")
        shutil.copy2(candidate, output)
        write_json(destination / "status.json", {"passed": True, "changed": True, "trials": trials,
                   "targets": sorted(targets), "checks": checks, "output": artifact(output)})
        return output
    write_json(destination / "status.json", {"passed": False, "trials": trials, "targets": sorted(targets)})
    raise RuntimeError(f"No legal row placement in bounded trials: {destination}")
