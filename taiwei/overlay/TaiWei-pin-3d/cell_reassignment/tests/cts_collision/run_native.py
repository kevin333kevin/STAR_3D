#!/usr/bin/env python3
"""Exercise CTS sink identity on native homogeneous two-tier fixtures.

Each case starts from a fresh, generated input database. This harness never
routes signals or modifies a production checkpoint.
"""
import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import time

HERE = Path(__file__).resolve().parent
FLOW = HERE.parents[2]
CASES = {
    "small": {"sinks": 8, "args": ["-sink_clustering_enable"],
              "expect_leaf1": False, "expect_leaf2": False},
    "no_clustering": {"sinks": 204, "args": [],
                      "expect_leaf1": False, "expect_leaf2": False},
    "normal_clustering": {"sinks": 204, "args": ["-sink_clustering_enable"],
                          "expect_leaf1": True, "expect_leaf2": False},
    "singleton_clustering": {"sinks": 204,
                             "args": ["-sink_clustering_enable", "-sink_clustering_size", "1"],
                             "expect_leaf1": False, "expect_leaf2": False},
    "mixed_singleton_clustering": {
        "sinks": 205,
        "args": ["-sink_clustering_enable", "-sink_clustering_size", "4",
                 "-sink_clustering_max_diameter", "25"],
        "isolated_last": True, "debug_clustering": True,
        "expect_mixed_singleton": True,
        "expect_leaf1": True, "expect_leaf2": False},
    "second_level": {"sinks": 2052,
                     "args": ["-sink_clustering_enable", "-sink_clustering_size", "4",
                              "-sink_clustering_max_diameter", "25", "-sink_clustering_levels", "1"],
                     "expect_leaf1": True, "expect_leaf2": True},
}


def identity(path):
    path = Path(path).resolve()
    return {"path": str(path), "bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def generate(case_dir, case):
    count = case["sinks"]
    lines = ["module cts_collision(input clk, input d, input rst_n,",
             "                     output [%d:0] q);" % (count - 1)]
    poses = []
    for i in range(count):
        tier = "bottom" if i % 2 == 0 else "upper"
        lines.append("DFFR_X1_%s f_%04d (.CK(clk), .D(d), .RN(rst_n), .Q(q[%d]));" % (tier, i, i))
        # The first two pairs intentionally share XY and orientation across
        # real bottom/upper masters. The other cells have unique XY.
        slot = 0 if i in (0, 1) else 2 if i in (2, 3) else i
        col, row = slot % 40, slot // 40
        x_um = 4.18 + col * 3.99
        y_um = 4.2 + row * 1.4
        if case.get("isolated_last") and i == count - 1:
            # With a 25 um diameter limit this original CK must form a real
            # singleton, while the dense grid forms multi-sink clusters.
            x_um, y_um = 163.78, 120.4
        orient = "MX" if row % 2 == 0 else "R0"
        poses.append("f_%04d {%.6f %.6f %s %s}" % (i, x_um, y_um, orient, tier))
    lines.append("endmodule")
    (case_dir / "fixture.v").write_text("\n".join(lines) + "\n")
    (case_dir / "fixture.sdc").write_text(
        "create_clock -name fixture_clock -period 5.0 [get_ports clk]\n"
        "set_input_delay 0.1 -clock fixture_clock [get_ports {d rst_n}]\n"
        "set_output_delay 0.1 -clock fixture_clock [all_outputs]\n")
    height = 4.2 + (math.ceil(count / 40) + 4) * 1.4
    if case.get("isolated_last"):
        height = max(height, 133.0)
    args = case["args"] + ["-buf_list", "BUF_X4_bottom", "-repair_clock_nets"]
    text = ("set fixture_count %d\nset fixture_width 170.0\nset fixture_height %.6f\n"
            "set fixture_debug_clustering %d\n"
            "set fixture_cts_args {%s}\nset fixture_poses {\n%s\n}\n") % (
                count, height, int(case.get("debug_clustering", False)),
                " ".join(args), "\n".join(poses))
    (case_dir / "fixture_config.tcl").write_text(text)
    return args


def read_tsv(path):
    with Path(path).open() as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def validate(case_dir, case, process_returncode):
    errors = []
    before_path, after_path = case_dir / "before.tsv", case_dir / "after.tsv"
    if not before_path.is_file() or not after_path.is_file():
        return {"passed": False, "errors": ["Native before/after inventory is incomplete"],
                "returncode": process_returncode}
    before = {row["instance"]: row for row in read_tsv(before_path)}
    after = {row["instance"]: row for row in read_tsv(after_path)}
    if len(before) != case["sinks"] or before.keys() != after.keys():
        errors.append("Original sequential instance identities were lost or added")
    lost = []
    missing_paths = []
    for name, old in before.items():
        new = after.get(name)
        if new is None:
            continue
        for key in ("master", "master_class", "x_dbu", "y_dbu", "orient", "status", "d_net", "rn_net"):
            if old[key] != new[key]:
                errors.append("%s changed protected original field %s" % (name, key))
        if not new["ck_net"]:
            lost.append(name)
        try:
            value = float(new["setup_slack_ns"])
            if not math.isfinite(value) or abs(value) > 1e20:
                missing_paths.append(name)
        except (ValueError, KeyError):
            missing_paths.append(name)
    if lost:
        errors.append("Native CK disconnected on %d original sinks" % len(lost))
    if missing_paths:
        errors.append("Native constrained D path missing on %d original sinks" % len(missing_paths))
    pairs = []
    for bottom, upper in [("f_0000", "f_0001"), ("f_0002", "f_0003")]:
        pair = {"bottom": bottom, "upper": upper}
        if bottom in before and upper in before:
            xy_fields = ("ck_x_dbu", "ck_y_dbu")
            pair["same_native_ck_xy"] = all(before[bottom][k] == before[upper][k] for k in xy_fields)
            pair["real_bottom_upper_masters"] = (before[bottom]["master"].endswith("_bottom")
                                                  and before[upper]["master"].endswith("_upper"))
            pair["owner_view_classes"] = (before[bottom]["master_class"] == "CORE"
                                            and before[upper]["master_class"] == "COVER")
            pair["same_source_clock"] = before[bottom]["ck_net"] == before[upper]["ck_net"] == "clk"
            pair["both_ck_connected_after"] = all(after.get(n, {}).get("ck_net") for n in (bottom, upper))
            if not all(pair[k] for k in ("same_native_ck_xy", "real_bottom_upper_masters",
                                        "owner_view_classes", "same_source_clock", "both_ck_connected_after")):
                errors.append("Collocated real-tier pair failed: %s/%s" % (bottom, upper))
        else:
            errors.append("Collocated pair missing from native inventory")
        pairs.append(pair)
    facts_path = case_dir / "facts.tsv"
    facts = {}
    if facts_path.exists():
        for line in facts_path.read_text().splitlines():
            key, value = line.split("\t", 1)
            facts[key] = int(value)
    for key, expected in (("leaf1_buffer_count", case["expect_leaf1"]),
                          ("leaf2_buffer_count", case["expect_leaf2"])):
        if key not in facts or bool(facts[key]) != expected:
            errors.append("The requested native path was not exercised: %s=%s" % (key, facts.get(key)))
    log = (case_dir / "native.log").read_text(errors="replace")
    cluster_histogram = {}
    for match in re.finditer(r"\bSolution\s+\d+\[(\d+)\]:", log):
        size = match.group(1)
        cluster_histogram[size] = cluster_histogram.get(size, 0) + 1
    if case.get("expect_mixed_singleton"):
        if not cluster_histogram.get("1") or not any(
                int(size) > 1 and count for size, count in cluster_histogram.items()):
            errors.append("Native selected solution did not contain singleton and multi-sink clusters")
        if sum(int(size) * count for size, count in cluster_histogram.items()) != case["sinks"]:
            errors.append("Native selected cluster solution did not account for every input sink")
    if "[WARNING CTS-0179]" in log:
        errors.append("Latency balancing reported missing CK timing paths")
    if "CTS_COLLISION_NATIVE_COMPLETE" not in log:
        errors.append("Native validation did not complete")
    if process_returncode != 0:
        errors.append("Native process failed with returncode %d" % process_returncode)
    return {"passed": not errors, "errors": errors, "returncode": process_returncode,
            "original_sink_count": len(before), "lost_ck_instances": lost,
            "missing_constrained_d_paths": missing_paths, "pairs": pairs,
            "native_path_facts": facts, "native_cluster_histogram": cluster_histogram}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--openroad", type=Path, required=True,
                        help="Explicit rebuilt binary; never substitutes the installed binary")
    parser.add_argument("--platform-dir", type=Path, default=FLOW / "platforms/nangate45_3D")
    parser.add_argument("--out", type=Path, required=True, help="Fresh fixture output directory")
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--timeout-s", type=float, default=1800)
    parser.add_argument("--case", choices=list(CASES), action="append")
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    binary = args.openroad.resolve()
    platform = args.platform_dir.resolve()
    out = args.out.resolve()
    if args.threads < 1 or args.timeout_s <= 0:
        parser.error("threads and timeout must be positive")
    out.mkdir(parents=True, exist_ok=False)
    files = [platform / name for name in (
        "lef/NangateOpenCellLibrary.tech21.lef",
        "lef_bottom/NangateOpenCellLibrary.macro.mod.bottom.lef",
        "lef_upper/NangateOpenCellLibrary.macro.mod.upper.cover.lef",
        "lib_bottom/NangateOpenCellLibrary_typical.bottom.lib",
        "lib_upper/NangateOpenCellLibrary_typical.upper.lib", "setRC.tech21.tcl")]
    run = {"binary": identity(binary) if binary.is_file() else {"path": str(binary), "not_built_yet": True},
           "inputs": [identity(path) for path in files] + [identity(HERE / "fixture.tcl"), identity(__file__)],
           "threads": args.threads, "cases": []}
    failed = False
    for name in args.case or list(CASES):
        case_dir = out / name
        case_dir.mkdir()
        case = CASES[name]
        cts_args = generate(case_dir, case)
        record = {"case": name, "fixture_sink_count": case["sinks"], "cts_args": cts_args,
                  "input_identity": [identity(case_dir / f) for f in ("fixture.v", "fixture.sdc", "fixture_config.tcl")]}
        if not args.prepare_only:
            env = dict(os.environ, FIXTURE_HOME=str(case_dir), TARGET_PLATFORM=str(platform))
            command = [str(binary), "-no_init", "-threads", str(args.threads), "-exit", str(HERE / "fixture.tcl")]
            start = time.monotonic()
            try:
                with (case_dir / "native.log").open("w") as log:
                    proc = subprocess.run(command, env=env, cwd=str(case_dir), stdout=log,
                                          stderr=subprocess.STDOUT, timeout=args.timeout_s)
                returncode = proc.returncode
            except subprocess.TimeoutExpired:
                returncode = 124
                record["timeout"] = True
            except OSError as exc:
                returncode = 127
                record["launch_error"] = str(exc)
            record["wall_s"] = time.monotonic() - start
            record["command"] = command
            record["validation"] = validate(case_dir, case, returncode)
            failed = failed or not record["validation"]["passed"]
            print(json.dumps({"case": name, "wall_s": record["wall_s"], **record["validation"]}), flush=True)
        else:
            record["status"] = "prepared_not_executed"
        run["cases"].append(record)
        (out / "summary.json").write_text(json.dumps(run, indent=2) + "\n")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
