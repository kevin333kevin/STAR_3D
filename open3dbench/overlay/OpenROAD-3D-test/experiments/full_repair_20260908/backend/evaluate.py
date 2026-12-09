#!/usr/bin/env python3
"""One immutable iter5 detailed-route/OpenRCX/fresh-STA evaluation.

No repair, placement edits, topology normalization, or SDC exceptions occur in
this backend. A failed legality/connection gate retains diagnostic PPA numbers.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys
import time
import traceback

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import ppa_helpers as ppa
import rc_annotation_audit as rc

DESIGNS = {"aes": ("aes_cipher_top", "cadb1051"),
           "dynamic_node": ("dynamic_node_top_wrap", "cadb1051"),
           "ibex": ("ibex_core", "cadb1021")}
DRT_ARGS = ("-droute_end_iter 5 -bottom_routing_layer metal2 "
            "-top_routing_layer metal20 -save_guide_updates -verbose 1 "
            "-drc_report_iter_step 1 -or_seed 0 -or_k 0")
GRT_ARGS = "-allow_congestion -verbose -congestion_iterations 5"
TEMPLATES = {"fresh_global_route.tcl": "global_route.tcl",
             "fresh_detail_route.tcl": "detail_route.tcl",
             **{n: n for n in ("fresh_route_contract.tcl", "fresh_rcx.tcl",
                 "fresh_sta.tcl", "fresh_sta_literal_names_v2.tcl",
                 "fresh_reports.tcl", "fresh_grt_screen.tcl",
                 "fresh_liberty_coverage.tcl", "backend.mk")}}
MOUNT = "/opt/open3dbench/flow"


def artifact(path):
    path = Path(path).resolve(strict=True)
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            h.update(block)
    return {"path": str(path), "sha256": h.hexdigest(), "bytes": path.stat().st_size}


def write_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")
    temporary.replace(path)


def wiring_signature(data):
    return {name: {"sigtype": net["sigtype"], "pins": sorted(
        (json.dumps(pin, sort_keys=True) for pin in net["pins"]))}
        for name, net in data["nets"].items()}


def routing_invariants(before, after, clock_nets):
    """Keep endpoint identity strict and admit only actual clock metadata promotion."""
    checks = {key + "_unchanged": before[key] == after[key]
              for key in ("instances", "hbt_pins", "port_shapes")}
    checks["all_exact_net_endpoints_unchanged"] = set(before["nets"]) == set(after["nets"])
    changes = []
    for name in sorted(set(before["nets"]) | set(after["nets"])):
        b, a = before["nets"].get(name), after["nets"].get(name)
        if b is None or a is None:
            checks["all_exact_net_endpoints_unchanged"] = False
            continue
        pins_equal = sorted(json.dumps(p, sort_keys=True) for p in b["pins"]) == sorted(
            json.dumps(p, sort_keys=True) for p in a["pins"])
        checks["all_exact_net_endpoints_unchanged"] &= pins_equal
        if b["sigtype"] != a["sigtype"]:
            changes.append({"net": name, "before": b["sigtype"], "after": a["sigtype"],
                            "exact_endpoints_unchanged": pins_equal,
                            "allowed": b["sigtype"] == "SIGNAL" and a["sigtype"] == "CLOCK"
                                and name in clock_nets and pins_equal})
    checks["metadata_changes_are_exact_clock_promotions"] = all(c["allowed"] for c in changes)
    return {"passed": all(checks.values()), "checks": checks, "metadata_changes": changes}


def drc_audit(path, route_log=None, complete_total=None):
    """Report geometry/Short diagnostics, including native per-category truncation."""
    counts, shorts = Counter(), []
    text = path.read_text()
    for record in re.split(r"(?m)^violation type: ", text)[1:]:
        kind = record.splitlines()[0].strip()
        counts[kind] += 1
        if re.search(r"\bshort\b", kind, re.I):
            shorts.append(record.strip())
    if text.strip() and not counts:
        raise RuntimeError("Unrecognized DRT DRC report format")
    result = {"violation_counts": dict(counts), "total_drc_markers": sum(counts.values()),
            "short_marker_count": len(shorts), "short_markers": shorts,
            "shorts_clean": not shorts, "policy": "measurement_only"}
    pairs = sum(len(set(re.findall(r"net:([^\s]+)", s.splitlines()[1]))) > 1 for s in shorts)
    result.update(distinct_net_pair_count=pairs, one_net_or_obstruction_count=len(shorts)-pairs)
    if complete_total is not None:
        capped = sorted(k for k, v in counts.items() if v == 10000)
        reported = sum(counts.values())
        if reported > complete_total or (reported < complete_total and not capped):
            raise ValueError("Unexplained native report/sidecar count mismatch")
        full = {}
        segment = Path(route_log).read_text().split("Start 5th optimization iteration.")[-1]
        for line in segment.splitlines():
            row = re.fullmatch(r"([A-Za-z][A-Za-z .]*)\s+((?:\d+\s+)*\d+)\s*", line)
            if row and len(row[2].split()) > 8:
                full[row[1].strip()] = sum(map(int, row[2].split()))
        if sum(full.values()) != complete_total:
            raise ValueError("Final console category counts do not reproduce selected iter5 DRC total")
        result.update(complete_total_drc=complete_total,
                      complete_short_marker_count_console=full.get("Short", 0),
                      complete_console_category_counts=full,
                      report_truncated=reported < complete_total,
                      counts_are_lower_bounds=reported < complete_total,
                      native_marker_category_limit=10000, categories_at_limit=capped,
                      omitted_native_report_markers=complete_total-reported)
    return result


def connection_audit(data, spef, wire_inventory, public_clocks):
    """Check every required endpoint against real extracted resistor graphs."""
    required, no_wire, exempt = {}, [], []
    wires = {}
    for line in Path(wire_inventory).read_text().splitlines():
        name, kind, terminals, wired = line.split("\t")
        wires[bytes.fromhex(name).decode()] = wired == "1"
    clocks = set(public_clocks)
    for name, net in data["nets"].items():
        if net["sigtype"] in ("POWER", "GROUND") or len(net["pins"]) < 2:
            continue
        # Exceptions come only from the declared exact clock roots, never a
        # name pattern or all nets whose sigtype happens to be CLOCK.
        if name in clocks and not wires.get(name):
            exempt.append({"net": name, "reason": "declared ideal clock, no detailed wire"})
            continue
        required[name] = net
        if not wires.get(name):
            no_wire.append(name)
    _, graphs = rc.parse_spef(Path(spef), {rc.spef_encode(n) for n in required})
    failed = []
    for name, net in required.items():
        result = rc.loop_load_coverage(net, graphs.get(rc.spef_encode(name)))
        if not result["passed"]:
            failed.append({"net": name, **result})
    return {"passed": not failed and not no_wire,
            "required_multiterm_nets": len(required), "checked_spef_graphs": len(graphs),
            "missing_detailed_wire_nets": no_wire,
            "failed_endpoint_graphs": failed, "explicit_ideal_clock_exceptions": exempt,
            "method": "All non-PG multi-terminal nets: exact ODB endpoints in SPEF CONN and RES driver/load connectivity; native DRT shorts audited separately."}


def environment_manifest(flow, artifacts, stages=("global_route", "detailed_route", "rcx", "sta")):
    records = {}
    for stage in stages:
        rows = [line.split("\t", 2) for line in
                (artifacts / (stage + ".environment.tsv")).read_text().splitlines()]
        environment = {k: v for t, k, v in rows if t == "env"}
        loaded = [(t, k, v) for t, k, v in rows if t in ("lib", "source")]
        loaded.append(("rules", "RCX_RULES", environment["RCX_RULES"]))
        files = [{"kind": t, "key": k,
                  **artifact(flow / Path(v).relative_to(MOUNT))} for t, k, v in loaded]
        records[stage] = {"environment": environment, "files": files,
                         "actual": {k: v for t, k, v in rows if t == "actual"}}
    signatures = {tuple(sorted((f["kind"], f["key"], f["sha256"]) for f in v["files"]))
                  for v in records.values()}
    if len(signatures) != 1 or not next(iter(signatures)):
        raise RuntimeError("Library/RC/source input SHA differ across route, RCX and fresh STA")
    return records


def unconstrained_audit(data, artifacts, reference=None):
    raw = (artifacts / "unconstrained_endpoints.rpt").read_text()
    match = re.search(r"There (?:are|is) (\d+) unconstrained endpoint", raw)
    names = [line.strip() for line in raw.splitlines() if line.startswith("  ")]
    if (raw.strip() and match is None) or (match and int(match[1]) != len(names)):
        raise RuntimeError("Unconstrained endpoint count and exact names disagree")
    constants = {bytes.fromhex(name).decode(): dict(sim=sim, case=case, explicit_logic=logic)
                 for name, sim, case, logic in (line.split("\t") for line in
                    (artifacts / "port_constants.tsv").read_text().splitlines())}
    rows = []
    for name in names:
        ports = [(net_name, net) for net_name, net in data["nets"].items()
                 if any(pin["kind"] == "B" and pin["name"] == name for pin in net["pins"])]
        proof = constants.get(name, {})
        row = {"endpoint": name, "constant_evidence": proof,
               "proven_constant": proof.get("sim") in ("0", "1")}
        if len(ports) == 1:
            net_name, net = ports[0]
            drivers = [{**pin, "master": data["instances"][pin["name"]]["master"]}
                       if pin["kind"] == "I" else pin
                       for pin in net["pins"] if rc.is_driver(pin)]
            row.update(net=net_name, net_endpoints=net["pins"], drivers=drivers,
                       undriven=not drivers)
            old = (reference or {}).get("nets", {}).get(net_name)
            row["inherited_undriven_output"] = bool(not drivers and old is not None
                and any(pin["kind"] == "B" and pin["name"] == name and pin["io"] == "OUTPUT"
                        for pin in net["pins"])
                and not any(rc.is_driver(pin) for pin in old["pins"])
                and sorted(json.dumps(p, sort_keys=True) for p in old["pins"]) == sorted(
                    json.dumps(p, sort_keys=True) for p in net["pins"]))
        rows.append(row)
    return {"passed": all(row["proven_constant"] or row.get("inherited_undriven_output") for row in rows),
            "endpoint_names": names, "endpoints": rows,
            "policy": "Live simulated constants and exact pre-existing undriven outputs are recorded; newly missing/unexplained required endpoints fail."}


def evaluate(input_db, sdc, design, dest, binary, reference_odb=None):
    import runtime
    import physical
    input_db, sdc, binary = [Path(p).resolve(strict=True) for p in (input_db, sdc, binary)]
    dest = Path(dest).resolve()
    dest.mkdir(parents=True, exist_ok=False)
    status = {"design": design, "status": "running", "started_unix": time.time(),
              "input_odb": artifact(input_db), "input_sdc": artifact(sdc),
              "binary": artifact(binary), "image": runtime.IMAGE,
              "contract": {"fixed_iteration": 5, "threads": 8, "drt_args": DRT_ARGS,
                           "grt_args": GRT_ARGS, "rc_source": "actual detailed dbWire OpenRCX",
                           "guide_rc_fallback": False, "constraint_policy": "exact input SDC",
                           "additional_false_paths": [], "repair_calls": 0},
              "tools": [artifact(HERE / f) for f in TEMPLATES]}
    metrics = {"design": design, "ppa_status": "not_evaluated", "route_iteration": None,
               **{k: None for k in ppa.REQUIRED_METRICS}}
    write_json(dest / "status.json", status)
    write_json(dest / "metrics.json", metrics)
    try:
        if design not in DESIGNS:
            raise ValueError("Unsupported design")
        catalog_path = HERE.parents[1] / "cell_reassignment_0901_20_method_test/repair_hbt_20260906/seed_catalog.json"
        catalog = json.loads(catalog_path.read_text())["designs"][design]
        clocks = catalog["public_clock_nets"]
        status["clock_source"] = artifact(catalog_path)
        status["public_clock_nets"] = clocks
        before = physical.inventory(input_db, dest / "input_inventory", binary=binary, image=runtime.IMAGE)
        reference_odb = Path(reference_odb or runtime.source_input(design)[0]).resolve(strict=True)
        reference = before if reference_odb == input_db else physical.inventory(
            reference_odb, dest / "original_reference_inventory", binary=binary, image=runtime.IMAGE)
        status["original_reference_odb"] = artifact(reference_odb)
        capacity = physical.capacity_source(design)
        status["capacity_source"] = capacity
        initial_audit = physical.audit(before, capacity_limits=capacity["limits"], clock_nets=clocks)
        write_json(dest / "input_legality.json", initial_audit)
        if not initial_audit["passed"]:
            raise RuntimeError("Input physical legality gate failed")
        flow = Path(runtime.prepare_flow(dest / "flow", design))
        results = flow / "results/nangate45_3D" / design / "lol"
        artifacts, checkpoints = flow / "fresh_ppa", flow / "checkpoints"
        artifacts.mkdir()
        checkpoints.mkdir()
        for source, target in TEMPLATES.items():
            shutil.copy2(HERE / source, flow / "scripts" / target)
        shutil.copy2(input_db, results / "4_cts.odb")
        shutil.copy2(sdc, results / "4_cts.sdc")
        folder, method = DESIGNS[design]
        overrides = {"DETAILED_ROUTE_ARGS": DRT_ARGS, "GLOBAL_ROUTE_ARGS": GRT_ARGS,
                     "OR_ARGS": "-threads 8", "NUM_CORES": "8", "FRESH_NUM_THREADS": "8",
                     "MIN_ROUTING_LAYER": "metal2", "MAX_ROUTING_LAYER": "metal20",
                     "IDEAL_CLOCK": "1", "DRT_CHECKPOINT_DIR": MOUNT + "/checkpoints",
                     "DRT_CHECKPOINT_GATE": "0", "FRESH_ARTIFACT_DIR": MOUNT + "/fresh_ppa",
                     "SDC_FILE": MOUNT + "/" + str((results / "4_cts.sdc").relative_to(flow))}

        def make(targets, log):
            if artifact(binary) != status["binary"]:
                raise RuntimeError("Frozen binary changed")
            argv = ["make", "-j1", f"DESIGN_CONFIG=designs/nangate45_3D/{folder}/config_lol.mk",
                    "DEF_VARIANT=default", f"METHOD={method}", "PLACE_LOL_ROOT=/opt/Place-LoL",
                    f"OPENROAD_EXE={binary}"]
            argv += [f"{key}={value}" for key, value in overrides.items()]
            argv += list(targets)
            return runtime.command(runtime.docker(flow, argv), dest / log)

        make(["do-5_1_grt", "do-5_2_route", "do-5_route", "do-5_route.sdc"], "route.log")
        iterations = sorted(int(re.fullmatch(r"route_iter(\d+)\.odb", p.name)[1])
                            for p in checkpoints.glob("route_iter*.odb"))
        status["observed_iterations"] = iterations
        if iterations != list(range(6)) or not (checkpoints / "route_iter5.ready").exists():
            raise RuntimeError(f"Fixed iter5 checkpoint contract failed; observed {iterations}")
        selected = checkpoints / "route_iter5.odb"
        route = json.loads((checkpoints / "route_iter5.route.json").read_text())
        if route["iteration"] != 5:
            raise RuntimeError("Checkpoint/sidecar mismatch")
        status["selected_checkpoint"] = artifact(selected)
        shutil.copy2(selected, results / "fixed_iter5.odb")
        shutil.copy2(selected, dest / "routed.odb")
        shutil.copy2(sdc, dest / "routed.sdc")
        metrics.update(route_iteration=5, route=route)
        after = physical.inventory(dest / "routed.odb", dest / "routed_inventory", binary=binary, image=runtime.IMAGE)
        routed_audit = physical.audit(after, reference=before, capacity_limits=capacity["limits"], clock_nets=clocks)
        write_json(dest / "routed_legality.json", routed_audit)
        drc_file = flow / "reports/nangate45_3D" / design / "lol/5_route_drc.rpt"
        try:
            drc = drc_audit(drc_file, dest / "route.log", route["detailedroute__route__drc_errors"])
            drc["report_audit_status"] = "passed"
        except Exception:
            # DRC reporting must not suppress independently extracted PPA.
            # Preserve the known sidecar total, leaving unproven details null.
            drc = {"report_audit_status": "failed", "traceback": traceback.format_exc(),
                   "complete_total_drc": route["detailedroute__route__drc_errors"],
                   "complete_short_marker_count_console": None, "short_marker_count": None,
                   "counts_are_lower_bounds": None, "report_truncated": None,
                   "policy": "DRC diagnostics only; report parsing failure does not invalidate PPA."}
        write_json(dest / "routing_drc.json", drc)
        make(["-f", "Makefile", "-f", "scripts/backend.mk", "legal-rcx"], "rcx.log")
        names = ppa.name_preflight(after, artifacts / "raw_iter5.spef")
        write_json(dest / "spef_name_preflight.json", names)
        ppa.derive_spef(artifacts / "raw_iter5.spef", artifacts / "fixed_iter5.spef")
        make(["-f", "Makefile", "-f", "scripts/backend.mk", "legal-sta"], "sta.log")
        numbers = ppa.numeric_metrics(artifacts / "metrics.tsv")
        metrics.update(numbers, ppa_status="diagnostic")
        # Publish actual final STA numbers before postprocessing. A later gate
        # failure must not erase useful diagnostic PPA or replace it with 0.
        write_json(dest / "metrics.json", metrics)
        diagnostics = ppa.warnings_from_logs([dest / "rcx.log", dest / "sta.log"])
        write_json(dest / "rc_sta_warnings.json", diagnostics)
        actual_clocks = [bytes.fromhex(n).decode() for n in
                         (artifacts / "clock_nets.hex").read_text().splitlines()]
        invariants = routing_invariants(before, after, actual_clocks)
        write_json(dest / "routing_invariants.json", invariants)
        unconstrained = unconstrained_audit(after, artifacts, reference)
        write_json(dest / "unconstrained_endpoints.json", unconstrained)
        metrics["unconstrained_endpoint_names"] = unconstrained["endpoint_names"]
        wire_rows = [line.split("\t") for line in (artifacts / "wire_inventory.tsv").read_text().splitlines()]
        wired = {bytes.fromhex(name).decode() for name, _, n, present in wire_rows
                 if int(n) > 1 and present == "1"}
        coverage = rc.audit(after, artifacts / "fixed_iter5.spef",
                            artifacts / "parasitic_annotation.rpt", wired, diagnostics, clocks)
        write_json(dest / "rc_annotation_coverage.json", coverage)
        connectivity = connection_audit(after, artifacts / "fixed_iter5.spef",
                                        artifacts / "wire_inventory.tsv", clocks)
        write_json(dest / "routing_connectivity.json", connectivity)
        environment = environment_manifest(flow, artifacts)
        write_json(dest / "environment_manifest.json", environment)
        liberty = {stage: {k: int(v) for k, v in ppa.tsv(
            artifacts / f"{stage}.liberty.summary.tsv").items()}
            for stage in ("global_route", "detailed_route", "rcx", "sta")}
        write_json(dest / "liberty_coverage.json", liberty)
        units = json.loads((artifacts / "units.json").read_text())
        spef = ppa.spef_summary(artifacts / "fixed_iter5.spef")
        spef.pop("names")
        immutable = {"input_odb": artifact(input_db) == status["input_odb"],
                     "input_sdc": artifact(sdc) == status["input_sdc"],
                     "loaded_sdc_exact": artifact(results / "4_cts.sdc")["sha256"] == status["input_sdc"]["sha256"],
                     "selected_checkpoint": artifact(selected) == status["selected_checkpoint"],
                     "evaluation_odb_exact": artifact(results / "fixed_iter5.odb")["sha256"] == status["selected_checkpoint"]["sha256"],
                     "binary": artifact(binary) == status["binary"]}
        write_json(dest / "immutability.json", immutable)
        gates = {"placement_hbt_legal": routed_audit["passed"],
                 "routing_invariants": invariants["passed"],
                 "required_endpoints_connected": connectivity["passed"],
                 "loaded_signal_rc_complete": coverage["loaded_signal_coverage_complete"],
                 "liberty_complete": all(v["passed"] == 1 for v in liberty.values()),
                 "no_rc_sta_errors": not diagnostics["errors"],
                 "timing_units_ns": units.get("time") == "ns",
                 "real_extracted_rc": spef["resistor_count"] > 0 and spef["capacitor_count"] > 0,
                 "unconstrained_endpoints_explained": unconstrained["passed"],
                 "clock_net_classification_unchanged": set(actual_clocks) == set(clocks),
                 "immutable": all(immutable.values())}
        metrics.update(ppa_status="ok" if all(gates.values()) else "diagnostic_illegal",
                       units={"timing": "ns", "power": "W", "area": "um^2"},
                       legal=all(gates.values()), gates=gates, spef=spef,
                       ordinary_drc_count=(drc["complete_total_drc"] - drc["complete_short_marker_count_console"]
                           if drc["complete_short_marker_count_console"] is not None else None),
                       short_marker_count=drc["short_marker_count"],
                       complete_short_marker_count=drc["complete_short_marker_count_console"],
                       complete_drc_count=drc["complete_total_drc"],
                       drc_diagnostics=drc,
                       timing_policy=ppa.tsv(artifacts / "timing_policy.tsv"))
        status.update(status="passed" if all(gates.values()) else "diagnostic_illegal",
                      gates=gates, failure_reasons=[key for key, passed in gates.items() if not passed],
                      spef=artifact(artifacts / "fixed_iter5.spef"))
    except Exception:
        status.update(status="failed", traceback=traceback.format_exc())
        if metrics["ppa_status"] == "not_evaluated":
            metrics["ppa_status"] = "error"
    finally:
        status.update(finished_unix=time.time(), ppa_status=metrics["ppa_status"])
        write_json(dest / "metrics.json", metrics)
        write_json(dest / "status.json", status)
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--sdc", type=Path, required=True)
    parser.add_argument("--design", choices=list(DESIGNS), required=True)
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--reference-odb", type=Path)
    args = parser.parse_args()
    result = evaluate(args.input, args.sdc, args.design, args.dest, args.binary, args.reference_odb)
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
