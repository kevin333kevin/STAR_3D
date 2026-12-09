#!/usr/bin/env python3
"""Fresh fixed-iteration routing and actual-wire PPA, with immutable evidence.

One invocation runs one design/role, never modifies its input, and refuses any
existing run directory. Pipeline success does not imply DRC/timing signoff or
complete RC annotation: those diagnostics are separate, explicit fields.
"""
from __future__ import annotations

import argparse
from collections import Counter
import gzip
import json
import math
from pathlib import Path
import re
import shutil
import sys
import time
import traceback
from types import SimpleNamespace

import experiment_common as c
import normalize_hbts as nh
import rc_annotation_audit as rc_audit

TOOLS = Path(__file__).resolve().parent
DRT_ARGS = ("-droute_end_iter 1 -bottom_routing_layer metal2 "
            "-top_routing_layer metal20 -save_guide_updates -verbose 1 "
            "-drc_report_iter_step 1")
GRT_ARGS = "-allow_congestion -verbose -congestion_iterations 5"
TEMPLATES = {"fresh_route_contract.tcl": "fresh_route_contract.tcl",
             "fresh_liberty_coverage.tcl": "fresh_liberty_coverage.tcl",
             "fresh_global_route.tcl": "global_route.tcl",
             "fresh_detail_route.tcl": "detail_route.tcl",
             "fresh_rcx.tcl": "fresh_rcx.tcl", "fresh_sta.tcl": "fresh_sta.tcl",
             "fresh_route_ppa.mk": "fresh_route_ppa.mk"}
REQUIRED_METRICS = ("max_tns_ns", "max_worst_slack_ns", "max_wns_ns",
                    "min_tns_ns", "min_worst_slack_ns", "min_wns_ns",
                    "max_violating_endpoints", "min_violating_endpoints",
                    "power_total_w", "power_internal_w", "power_switching_w",
                    "power_leakage_w", "design_area_um2", "hbt_count")


def inventory(input_db, destination, binary):
    destination.mkdir(parents=True, exist_ok=False)
    args = SimpleNamespace(binary=binary, image=c.IMAGE, timeout=1200)
    data = nh.run_openroad(args, input_db, destination, "dump")
    with gzip.open(destination / "inventory.json.gz", "wt") as stream:
        json.dump(data, stream)
    c.write_json(destination / "input.json", c.artifact(input_db))
    return data


def hbt_gate(input_db, report, clocks, ports, binary):
    args = [sys.executable, str(TOOLS / "normalize_hbts.py"), "--input", str(input_db),
            "--report", str(report), "--binary", str(binary), "--port-tier-map", str(ports),
            "--spacing-um", "1", "--coordinate-quantum-um", "0.01", "--check-only"]
    for clock in clocks:
        args += ["--public-clock-net", clock]
    c.command_run(args, report.with_suffix(".driver.log"))
    result = c.read_json(report)
    if result["status"] != "checked" or not all(result["checks"].values()):
        raise RuntimeError(f"Read-only HBT gate failed: {report}")
    return result


def tsv(path):
    return dict(line.split("\t", 1) for line in path.read_text().splitlines() if line)


def numeric_metrics(path):
    result = {}
    for key, value in tsv(path).items():
        number = float(value)
        # STA's no-path sentinel is not a real slack and must never be 0.
        if not math.isfinite(number) or abs(number) >= 1e20:
            result[key] = None
        else:
            result[key] = int(number) if key.endswith(("count", "endpoints")) else number
    absent = [key for key in REQUIRED_METRICS if result.get(key) is None]
    if absent:
        raise ValueError(f"Missing/non-finite required PPA metrics: {absent}")
    return result


def warnings_from_logs(paths):
    codes = Counter()
    lines = []
    errors = []
    for path in paths:
        for line in path.read_text(errors="replace").splitlines():
            match = re.search(r"\[WARNING\s+([A-Z]+-\d+)\]", line)
            if match:
                codes[match.group(1)] += 1
                lines.append({"log": str(path), "text": line})
            if re.search(r"\[ERROR\s+[A-Z]+-\d+\]", line):
                errors.append({"log": str(path), "text": line})
    rc_lookup = [line for line in lines if re.search(
        r"(SPEF|spef|parasitic|not found|not connected|unannotated|disconnected)", line["text"])]
    return {"warning_counts": dict(sorted(codes.items())), "warnings": lines,
            "errors": errors, "rc_or_lookup_warning_count": len(rc_lookup),
            "rc_or_lookup_warnings": rc_lookup}


def spef_summary(path):
    """Keep SPEF-unit strings and counts, not a guessed timing conversion."""
    names, nets = {}, []
    units = {}
    mode = None
    cap_count = res_count = conn_count = 0
    with path.open(errors="strict") as stream:
        for line in stream:
            words = line.split()
            if not words:
                continue
            key = words[0]
            if key in ("*T_UNIT", "*C_UNIT", "*R_UNIT", "*L_UNIT"):
                units[key[1:]] = " ".join(words[1:])
            if key == "*NAME_MAP":
                mode = "names"
            elif key == "*D_NET":
                raw = words[1]
                nets.append(names.get(raw, raw))
                mode = None
            elif key in ("*CAP", "*RES", "*CONN"):
                mode = key
            elif key == "*END":
                mode = None
            elif mode == "names" and re.fullmatch(r"\*\d+", key):
                names[key] = " ".join(words[1:])
            elif mode == "*CAP" and key.isdigit():
                cap_count += 1
            elif mode == "*RES" and key.isdigit():
                res_count += 1
            elif mode == "*CONN" and key in ("*P", "*I"):
                conn_count += 1
    return {"units": units, "dnet_count": len(nets), "unique_dnet_count": len(set(nets)),
            "capacitor_count": cap_count, "resistor_count": res_count,
            "connection_count": conn_count, "names": nets}


def annotation_summary(artifacts, diagnostics, data=None, public_clocks=()):
    raw = (artifacts / "parasitic_annotation.rpt").read_text()
    unannotated = re.search(r"Found (\d+) unannotated drivers\.", raw)
    partial = re.search(r"Found (\d+) partially unannotated drivers\.", raw)
    if unannotated is None or partial is None:
        raise RuntimeError("Incomplete OpenSTA parasitic annotation diagnostics")
    spef = spef_summary(artifacts / "fixed_iter1.spef")
    if not spef["dnet_count"] or not spef["resistor_count"]:
        raise RuntimeError("No actual detailed-wire parasitic network in SPEF")
    wires = []
    for line in (artifacts / "wire_inventory.tsv").read_text().splitlines():
        name, kind, terminals, wired = line.split("\t")
        wires.append({"name": bytes.fromhex(name).decode(), "sigtype": kind,
                      "terminals": int(terminals), "has_detailed_wire": wired == "1"})
    candidates = {n["name"] for n in wires if n["terminals"] > 1 and n["has_detailed_wire"]}
    multi = {n["name"] for n in wires if n["terminals"] > 1}
    # SPEF escaping is preserved. Any ambiguous name-match remains a disclosed
    # diagnostic, not silently counted as covered.
    spef_names = set(spef.pop("names"))
    missing = sorted(candidates - spef_names)
    complete = (int(unannotated[1]) == 0 and int(partial[1]) == 0 and not missing
                and diagnostics["rc_or_lookup_warning_count"] == 0)
    result = {"status": "complete" if complete else "requires_review",
            "complete_annotation_confirmed": complete,
            "unannotated_drivers": int(unannotated[1]),
            "partially_unannotated_drivers": int(partial[1]),
            "multiterm_non_pg_nets": len(multi),
            "multiterm_nets_with_detailed_wire": len(candidates),
            "multiterm_nets_without_detailed_wire": sorted(multi - candidates),
            "wired_multiterm_net_names_missing_from_spef": missing,
            "spef": spef}
    if data is not None:
        loaded = rc_audit.audit(data, artifacts / "fixed_iter1.spef",
                               artifacts / "parasitic_annotation.rpt", candidates,
                               diagnostics, public_clocks)
        result["load_level_diagnostics"] = loaded
        result["loaded_signal_coverage_complete"] = loaded["loaded_signal_coverage_complete"]
        result["wired_multiterm_net_names_missing_from_spef"] = loaded["wired_nets_missing_spef_after_exact_encoding"]
        # Coverage and numerical extraction warnings are separate. RCX loops
        # remain visible even when every real load has extracted RC.
        extraction_warnings = any(code.startswith(("RCX-", "STA-")) for code in diagnostics["warning_counts"])
        result["complete_annotation_confirmed"] = loaded["loaded_signal_coverage_complete"] and not extraction_warnings
        result["status"] = ("incomplete_loaded_signal_coverage" if not loaded["loaded_signal_coverage_complete"] else
                            "complete_loaded_signal_coverage_with_extraction_warnings" if extraction_warnings else
                            "complete_loaded_signal_coverage")
    return result


def environment_manifest(flow, artifacts):
    stages = {}
    for path in sorted(artifacts.glob("*.environment.tsv")):
        rows = [line.split("\t", 2) for line in path.read_text().splitlines()]
        env = {key: value for kind, key, value in rows if kind == "env"}
        files = []
        sources = [(kind, key, value) for kind, key, value in rows if kind in ("lib", "source")]
        sources.append(("rcx_rules", "RCX_RULES", env["RCX_RULES"]))
        for kind, key, value in sources:
            relative = Path(value).relative_to(c.FLOW_MOUNT)
            files.append({"kind": kind, "corner_or_key": key,
                          "loaded_container_path": value, **c.artifact(flow / relative)})
        stages[path.name.split(".")[0]] = {"environment": env, "files": files,
            "actual_runtime": {key: value for kind, key, value in rows if kind == "actual"}}
    return stages


def liberty_coverage(artifacts, required_stages):
    reports = {}
    for stage in required_stages:
        path = artifacts / (stage + ".liberty.summary.tsv")
        report = {key: int(value) for key, value in tsv(path).items()}
        report["summary_artifact"] = c.artifact(path)
        report["master_status_counts"] = [
            {"master": bytes.fromhex(name).decode(), "status": state, "count": int(count)}
            for name, state, count in (line.split("\t") for line in
                path.with_name(stage + ".liberty.masters.tsv").read_text().splitlines())]
        if report["passed"] != 1 or report["missing_or_mismatched_instances"] != 0:
            raise RuntimeError(f"Actual Liberty linkage incomplete in {stage}: {report}")
        reports[stage] = report
    return reports


def route_one(input_db, sdc, design, role, run_id, threads=8):
    if not isinstance(threads, int) or threads < 1:
        raise ValueError("threads must be a positive integer")
    input_db, sdc = Path(input_db).resolve(strict=True), Path(sdc).resolve(strict=True)
    job = c.OUT / "fresh_route" / run_id / design / role
    job.mkdir(parents=True, exist_ok=False)
    binary = c.fixed_binary()  # Capture once: another cohort may later freeze a new binary.
    catalog = c.read_json(c.OUT / "seed_catalog.json")["designs"][design]
    clocks, ports = catalog["public_clock_nets"], Path(catalog["port_tier_map"])
    tools_used = [Path(__file__), TOOLS / "experiment_common.py", TOOLS / "normalize_hbts.py",
                  TOOLS / "normalize_hbts.tcl", TOOLS / "rc_annotation_audit.py"] + [TOOLS / name for name in TEMPLATES]
    status = {"schema_version": 1, "design": design, "role": role, "run_id": run_id,
              "status": "running", "started_unix": time.time(),
              "input_odb": c.artifact(input_db), "input_sdc": c.artifact(sdc),
              "binary": c.artifact(binary), "port_tier_map": c.artifact(ports),
              "binary_manifest": getattr(c, "PINNED_BINARY_INFO", {}).get("manifest"),
              "public_clock_nets": clocks, "tools": [c.artifact(path) for path in tools_used],
              "contract": {"requested_iterations": [0, 1], "fixed_selected_iteration": 1,
                           "select_best_iteration": False, "detailed_route_args": DRT_ARGS,
                           "global_route_args": GRT_ARGS, "checkpoint_gate": 0,
                           "rc_source": "OpenRCX from fixed iter1 detailed dbWire",
                           "guide_rc_fallback": False, "hotspot": False,
                           "post_route_physical_rewrite": False, "threads": threads,
                           "clock_policy": "ideal with existing benchmark reset-port false paths",
                           "power_policy": "OpenSTA vectorless input activity 0.1 duty 0.5; watts",
                           "area_policy": "sum of physical master area excluding fillers; um^2"}}
    c.write_json(job / "input_manifest.json", status)
    metrics = {"schema_version": 1, "design": design, "role": role, "run_id": run_id,
               "ppa_status": "not_evaluated", "route_iteration": None,
               **{key: None for key in REQUIRED_METRICS}}
    try:
        hbt_gate(input_db, job / "input_hbt_gate.json", clocks, ports, binary)
        before = inventory(input_db, job / "input_inventory", binary)
        before_geometry, _, _ = c.geometry(before)
        c.write_json(job / "input_geometry.json", before_geometry)
        if not c.geometry_passed(before_geometry):
            raise RuntimeError("Input ordinary-cell geometry gate failed")

        flow = c.prepare_flow(job / "flow", design)
        results = c.result_dir(flow, design)
        artifacts = flow / "fresh_ppa"
        artifacts.mkdir()
        checkpoints = flow / "checkpoints"
        checkpoints.mkdir()
        for source, destination in TEMPLATES.items():
            shutil.copy2(TOOLS / source, flow / "scripts" / destination)
        shutil.copy2(input_db, results / "4_cts.odb")
        shutil.copy2(sdc, results / "4_cts.sdc")
        overrides = {"DETAILED_ROUTE_ARGS": DRT_ARGS, "GLOBAL_ROUTE_ARGS": GRT_ARGS,
                     "OR_ARGS": f"-threads {threads}", "NUM_CORES": str(threads),
                     "FRESH_NUM_THREADS": str(threads),
                     "MIN_ROUTING_LAYER": "metal2", "MAX_ROUTING_LAYER": "metal20",
                     "IDEAL_CLOCK": "1", "DRT_CHECKPOINT_DIR": c.FLOW_MOUNT + "/checkpoints",
                     "DRT_CHECKPOINT_GATE": "0", "FRESH_ARTIFACT_DIR": c.FLOW_MOUNT + "/fresh_ppa",
                     "SDC_FILE": c.FLOW_MOUNT + "/" + str((results / "4_cts.sdc").relative_to(flow))}

        def make(targets, logfile):
            if c.sha(binary) != status["binary"]["sha256"]:
                raise RuntimeError("Captured experiment binary changed")
            command = c.make_args(design, binary, *targets, overrides=overrides)
            return c.command_run(c.docker(flow, command), job / logfile)

        # Expand do-route in this same make process. The source flow's
        # UNSET_AND_MAKE wrapper clears MAKEFLAGS before recursion, losing
        # command-line iteration/thread overrides to design defaults.
        make(["do-5_1_grt", "do-5_2_route", "do-5_route", "do-5_route.sdc"], "route.log")
        actual = sorted(int(re.search(r"route_iter(\d+)", p.name)[1])
                        for p in checkpoints.glob("route_iter*.odb"))
        status["observed_iterations"] = actual
        status["checkpoints"] = [c.artifact(p) for p in sorted(checkpoints.iterdir()) if p.is_file()]
        if 1 not in actual:
            # Record actual convergence evidence; never invent an iter1 PPA.
            last = checkpoints / f"route_iter{actual[-1]}.route.json" if actual else None
            sidecar = c.read_json(last) if last and last.exists() else {}
            status["early_convergence_reported"] = sidecar.get("detailedroute__route__drc_errors") == 0
            status["status"] = "incomplete_missing_fixed_iteration"
            raise RuntimeError(f"Fixed iteration 1 missing; observed {actual}")
        if actual != [0, 1]:
            raise RuntimeError(f"Detailed-route budget contract violated: {actual}")
        selected = checkpoints / "route_iter1.odb"
        route_metrics = c.read_json(checkpoints / "route_iter1.route.json")
        if route_metrics.get("iteration") != 1:
            raise RuntimeError("Checkpoint/route sidecar iteration mismatch")
        status["selected_checkpoint"] = c.artifact(selected)
        metrics.update(route_iteration=1, route=route_metrics,
                       route_drc_clean=route_metrics["detailedroute__route__drc_errors"] == 0)
        shutil.copy2(selected, results / "fixed_iter1.odb")
        shutil.copy2(selected, job / "routed.odb")
        shutil.copy2(sdc, job / "routed.sdc")

        hbt_gate(job / "routed.odb", job / "routed_hbt_gate.json", clocks, ports, binary)
        after = inventory(job / "routed.odb", job / "routed_inventory", binary)
        geometry, _, _ = c.geometry(after)
        c.write_json(job / "routed_geometry.json", geometry)
        invariants = {"row_site_and_overlap_clean": c.geometry_passed(geometry),
                      "instances_masters_locations_status_unchanged": before["instances"] == after["instances"],
                      "hbt_pin_connections_unchanged": before["hbt_pins"] == after["hbt_pins"],
                      "port_shapes_unchanged": before["port_shapes"] == after["port_shapes"],
                      "logical_endpoint_groups_unchanged": nh.logical_fingerprint(before) == nh.logical_fingerprint(after)}
        c.write_json(job / "routing_invariants.json", invariants)
        if not all(invariants.values()):
            raise RuntimeError(f"Routing unexpectedly changed placement/netlist: {invariants}")

        make(["-f", "Makefile", "-f", "scripts/fresh_route_ppa.mk", "fresh-rcx"], "rcx.log")
        make(["-f", "Makefile", "-f", "scripts/fresh_route_ppa.mk", "fresh-sta"], "sta.log")
        numbers = numeric_metrics(artifacts / "metrics.tsv")
        diagnostics = warnings_from_logs([job / "rcx.log", job / "sta.log"])
        c.write_json(job / "rc_annotation_warnings.json", diagnostics)
        if diagnostics["errors"]:
            raise RuntimeError("RCX/STA reported errors despite process success")
        annotation = annotation_summary(artifacts, diagnostics, after, clocks)
        c.write_json(job / "rc_annotation_load_level.json", annotation.pop("load_level_diagnostics"))
        c.write_json(job / "rc_annotation_coverage.json", annotation)
        if not annotation["loaded_signal_coverage_complete"]:
            raise RuntimeError("Real loaded-signal RC coverage is incomplete; no guide/zero-RC fallback is allowed")
        environment = environment_manifest(flow, artifacts)
        c.write_json(job / "environment_manifest.json", environment)
        coverage = liberty_coverage(artifacts, ("global_route", "detailed_route", "rcx", "sta"))
        c.write_json(job / "liberty_coverage.json", coverage)
        lib_signatures = {tuple((f["corner_or_key"], f["sha256"]) for f in stage["files"]
                               if f["kind"] == "lib") for stage in environment.values()}
        if len(lib_signatures) != 1 or not next(iter(lib_signatures)):
            raise RuntimeError("Liberty inputs differ between routing/extraction/STA stages")
        metrics.update(numbers)
        metrics.update(ppa_status="ok", rc_annotation_status=annotation["status"],
                       liberty_linkage_complete=True,
                       loaded_signal_rc_coverage_complete=True,
                       timing_policy=tsv(artifacts / "timing_policy.tsv"),
                       units={"timing": "ns", "power": "W", "area": "um^2", "wirelength": "um"},
                       setup_clean=numbers["max_violating_endpoints"] == 0,
                       hold_clean=numbers["min_violating_endpoints"] == 0,
                       signoff_clean=(metrics["route_drc_clean"] and annotation["complete_annotation_confirmed"]
                                      and numbers["max_violating_endpoints"] == 0
                                      and numbers["min_violating_endpoints"] == 0))
        # No process writes the selected checkpoint; extraction only touches
        # its own in-memory database. Verify this instead of trusting convention.
        tool_hashes = {Path(item["path"]).name: item["sha256"] for item in status["tools"]}
        immutable = {"input_odb": c.sha(input_db) == status["input_odb"]["sha256"],
                     "input_sdc": c.sha(sdc) == status["input_sdc"]["sha256"],
                     "binary": c.sha(binary) == status["binary"]["sha256"],
                     "selected_checkpoint": c.sha(selected) == status["selected_checkpoint"]["sha256"],
                     "evaluation_odb_equals_selected": c.sha(results / "fixed_iter1.odb") == c.sha(selected),
                     "output_odb_equals_selected": c.sha(job / "routed.odb") == c.sha(selected),
                     "loaded_sdc_equals_input": c.sha(results / "4_cts.sdc") == c.sha(sdc),
                     "flow_tools_unchanged": all(c.sha(flow / "scripts" / dst) == tool_hashes[src]
                                                 for src, dst in TEMPLATES.items())}
        c.write_json(job / "immutability_checks.json", immutable)
        if not all(immutable.values()):
            raise RuntimeError(f"Immutable evaluation contract failed: {immutable}")
        status.update(status="passed", ppa_status="ok", rc_annotation_status=annotation["status"],
                      physical_gates_passed=True, routing_invariants=invariants,
                      output_odb=c.artifact(job / "routed.odb"), output_sdc=c.artifact(job / "routed.sdc"),
                      spef=c.artifact(artifacts / "fixed_iter1.spef"),
                      evaluation_artifacts=[c.artifact(p) for p in sorted(artifacts.iterdir()) if p.is_file()])
    except Exception:
        if status["status"] == "running":
            status["status"] = "failed"
        status.update(traceback=traceback.format_exc(), ppa_status="error")
        metrics["ppa_status"] = "error"
    finally:
        status["finished_unix"] = time.time()
        c.write_json(job / "metrics.json", metrics)
        c.write_json(job / "status.json", status)
    print(json.dumps({key: status.get(key) for key in
                     ("design", "role", "run_id", "status", "ppa_status", "rc_annotation_status")}), flush=True)
    return status


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", type=Path, required=True)
    ap.add_argument("--sdc", type=Path, required=True)
    ap.add_argument("--design", required=True, choices=list(c.DESIGNS))
    ap.add_argument("--role", required=True, choices=["baseline", "method"])
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--threads", type=int, default=8,
                    help="Explicit matched routing/RCX/STA thread count for both arms (default: 8)")
    ap.add_argument("--binary-manifest", type=Path,
                    help="Immutable manifest for this cohort; default preserves the original pilot binary")
    args = ap.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", args.run_id):
        ap.error("run-id must be a safe, nonempty directory component")
    if args.threads < 1:
        ap.error("threads must be positive")
    c.configure_binary(args.binary_manifest)
    result = route_one(args.input, args.sdc, args.design, args.role, args.run_id, args.threads)
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
