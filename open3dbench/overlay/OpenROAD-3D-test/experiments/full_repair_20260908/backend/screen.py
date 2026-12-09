#!/usr/bin/env python3
"""Independent global-route RC screening; no repair or detailed routing."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys
import time
import traceback

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import evaluate as e
import ppa_helpers as ppa
import rc_annotation_audit as rc


def global_route_screen(input_db, sdc, design, dest, binary=None, reference_odb=None):
    import runtime
    import physical
    input_db, sdc = [Path(p).resolve(strict=True) for p in (input_db, sdc)]
    binary = Path(binary or runtime.BINARY).resolve(strict=True)
    reference_odb = Path(reference_odb or runtime.source_input(design)[0]).resolve(strict=True)
    dest = Path(dest).resolve()
    dest.mkdir(parents=True, exist_ok=False)
    result = {"design": design, "status": "running", "metrics": {}, "gates": {},
              "started_unix": time.time(), "input_odb": e.artifact(input_db),
              "input_sdc": e.artifact(sdc), "reference_odb": e.artifact(reference_odb),
              "binary": e.artifact(binary), "image": runtime.IMAGE,
              "rc_source": "independent fresh global_route, estimate_parasitics -global_routing",
              "repair_invocations": 0, "detailed_route_invocations": 0,
              "contract": {"threads": 8, "global_route_args": e.GRT_ARGS,
                           "constraint_policy": "exact supplied SDC; ideal clock; no new exceptions"},
              "tools": [e.artifact(HERE / n) for n in e.TEMPLATES]}
    e.write_json(dest / "status.json", result)
    e.write_json(dest / "metrics.json", {"ppa_status": "not_evaluated"})
    try:
        if design not in e.DESIGNS:
            raise ValueError("Unsupported design")
        clocks_path = HERE.parents[1] / "cell_reassignment_0901_20_method_test/repair_hbt_20260906/seed_catalog.json"
        clocks = json.loads(clocks_path.read_text())["designs"][design]["public_clock_nets"]
        before = physical.inventory(input_db, dest / "input_inventory", binary=binary, image=runtime.IMAGE)
        reference = before if input_db == reference_odb else physical.inventory(
            reference_odb, dest / "original_reference_inventory", binary=binary, image=runtime.IMAGE)
        capacity = physical.capacity_source(design)
        initial = physical.audit(before, capacity_limits=capacity["limits"], clock_nets=clocks)
        e.write_json(dest / "input_legality.json", initial)
        if not initial["passed"]:
            raise RuntimeError("Global-route screen requires a legal placement/HBT input")
        flow = Path(runtime.prepare_flow(dest / "flow", design))
        results = flow / "results/nangate45_3D" / design / "lol"
        artifacts = flow / "fresh_ppa"
        artifacts.mkdir()
        for src, target in e.TEMPLATES.items():
            shutil.copy2(HERE / src, flow / "scripts" / target)
        shutil.copy2(input_db, results / "4_cts.odb")
        shutil.copy2(sdc, results / "4_cts.sdc")
        folder, method = e.DESIGNS[design]
        overrides = {"DETAILED_ROUTE_ARGS": e.DRT_ARGS, "GLOBAL_ROUTE_ARGS": e.GRT_ARGS,
                     "OR_ARGS": "-threads 8", "NUM_CORES": "8", "FRESH_NUM_THREADS": "8",
                     "MIN_ROUTING_LAYER": "metal2", "MAX_ROUTING_LAYER": "metal20", "IDEAL_CLOCK": "1",
                     "DRT_CHECKPOINT_DIR": e.MOUNT + "/checkpoints", "DRT_CHECKPOINT_GATE": "0",
                     "FRESH_ARTIFACT_DIR": e.MOUNT + "/fresh_ppa",
                     "SDC_FILE": e.MOUNT + "/" + str((results / "4_cts.sdc").relative_to(flow))}
        argv = ["make", "-j1", "-f", "Makefile", "-f", "scripts/backend.mk",
                f"DESIGN_CONFIG=designs/nangate45_3D/{folder}/config_lol.mk", "DEF_VARIANT=default",
                f"METHOD={method}", "PLACE_LOL_ROOT=/opt/Place-LoL", f"OPENROAD_EXE={binary}"]
        argv += [f"{key}={value}" for key, value in overrides.items()]
        runtime.command(runtime.docker(flow, argv + ["grt-screen"]), dest / "screen.log")
        numbers = ppa.numeric_metrics(artifacts / "metrics.tsv")
        result["metrics"] = numbers
        e.write_json(dest / "metrics.json", {**numbers, "ppa_status": "screen_diagnostic"})
        shutil.copy2(results / "5_1_grt.odb", dest / "grt.odb")
        result["checkpoint"] = e.artifact(dest / "grt.odb")
        after = physical.inventory(dest / "grt.odb", dest / "grt_inventory", binary=binary, image=runtime.IMAGE)
        actual_clocks = [bytes.fromhex(v).decode() for v in (artifacts / "clock_nets.hex").read_text().splitlines()]
        invariants = e.routing_invariants(before, after, actual_clocks)
        geometry = physical.audit(after, reference=before, capacity_limits=capacity["limits"], clock_nets=actual_clocks)
        unconstrained = e.unconstrained_audit(after, artifacts, reference)
        missing, partial = rc.annotation_names(artifacts / "parasitic_annotation.rpt")
        annotation = rc.classify_unannotated(after, missing, actual_clocks)
        annotation.update(partially_unannotated_drivers=partial)
        annotation["passed"] = (not partial and annotation["counts"]["signal_with_loads"] == 0
                                and annotation["counts"]["unresolved"] == 0)
        environment = e.environment_manifest(flow, artifacts, stages=("global_route", "grt_screen"))
        liberty = {stage: {k: int(v) for k, v in ppa.tsv(
            artifacts / f"{stage}.liberty.summary.tsv").items()}
            for stage in ("global_route", "grt_screen")}
        warnings = ppa.warnings_from_logs([dest / "screen.log"])
        for name, obj in (("routing_invariants", invariants), ("grt_legality", geometry),
                          ("unconstrained_endpoints", unconstrained), ("rc_annotation_coverage", annotation),
                          ("liberty_coverage", liberty),
                          ("environment_manifest", environment), ("warnings", warnings)):
            e.write_json(dest / (name + ".json"), obj)
        units = json.loads((artifacts / "units.json").read_text())
        gates = {"placement_hbt_legal": geometry["passed"], "routing_invariants": invariants["passed"],
                 "loaded_signal_estimated_rc_complete": annotation["passed"],
                 "liberty_complete": all(v["passed"] == 1 for v in liberty.values()),
                 "unconstrained_endpoints_explained": unconstrained["passed"],
                 "actual_clock_roots_match": set(actual_clocks) == set(clocks),
                 "timing_units_ns": units.get("time") == "ns", "no_tool_errors": not warnings["errors"],
                 "input_odb_immutable": e.artifact(input_db) == result["input_odb"],
                 "input_sdc_immutable": e.artifact(sdc) == result["input_sdc"],
                 "loaded_sdc_exact": e.artifact(results / "4_cts.sdc")["sha256"] == result["input_sdc"]["sha256"],
                 "binary_immutable": e.artifact(binary) == result["binary"]}
        result.update(status="passed" if all(gates.values()) else "failed", gates=gates,
                      failure_reasons=[k for k, v in gates.items() if not v])
        e.write_json(dest / "metrics.json", {**numbers, "ppa_status": "screen_ok" if all(gates.values()) else "screen_invalid",
                     "gates": gates, "units": {"timing": "ns", "power": "W", "area": "um^2"}})
    except Exception:
        result.update(status="failed", traceback=traceback.format_exc())
    finally:
        result["finished_unix"] = time.time()
        e.write_json(dest / "status.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--sdc", type=Path, required=True)
    parser.add_argument("--design", choices=list(e.DESIGNS), required=True)
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--reference-odb", type=Path)
    args = parser.parse_args()
    result = global_route_screen(args.input, args.sdc, args.design, args.dest, args.binary, args.reference_odb)
    print(json.dumps({k: result.get(k) for k in ("status", "metrics", "failure_reasons", "traceback")}, indent=2))
    raise SystemExit(0 if result["status"] == "passed" else 1)
