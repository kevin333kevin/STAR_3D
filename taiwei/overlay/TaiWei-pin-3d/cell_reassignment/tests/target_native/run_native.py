#!/usr/bin/env python3
"""Native transaction, row readback, rollback, and Core/Cover integration checks.

Run only in the shared bounded validation slice. Every native invocation gets a
fresh process and an isolated output directory. No production checkpoint is an
output, and this harness never calls GRT, DRT, CTS, or extraction.
"""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import shlex
import sys
import time

HERE = Path(__file__).resolve().parent
FLOW = HERE.parents[2]
bootstrap = argparse.ArgumentParser(add_help=False)
bootstrap.add_argument('--adapter-root', type=Path, default=FLOW.parent / 'v003_budget4/source/V003_budget4')
ADAPTER = bootstrap.parse_known_args()[0].adapter_root.resolve()
sys.path[:0] = [str(ADAPTER / "ported/src"),
                str(ADAPTER),
                str(FLOW / "cell_reassignment/common")]

from adapter.audit import connectivity, endpoint_audit, liberty_coverage
from adapter.model import SUFFIXES, compatibility, function_table, topology_plan
from adapter.native import TargetRunner, read_inventory
from general_reassign.electrical.liberty_tables import Library
from general_reassign.geometry_contract import (ordinary_ledger, make_contract,
                                               audit_readback, geometry_signature)
from general_reassign.inventory import logical_signature
from general_reassign.placement import physical_audit
from general_reassign.row_geometry import fits
from general_reassign.runner import read_metrics
from time_stage import append_record, summarize


def identity(path):
    path = Path(path).resolve(strict=True)
    return {"path": str(path), "bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, ensure_ascii=False,
                                    allow_nan=False) + "\n")


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def semantic_state(path):
    rows = [line.split("\t") for line in Path(path).read_text().splitlines()]
    return {"instances": {bytes.fromhex(r[1]).decode(): r for r in rows if r[0] == "INSTANCE"},
            "other": sorted(r for r in rows if r[0] != "INSTANCE")}


def state_audit(before, after, targets=None, poses=None):
    targets, poses = targets or {}, poses or {}
    require(before["instances"].keys() == after["instances"].keys(), "Native instance identity lost")
    require(before["other"] == after["other"], "Native signal/PG/port/net edges, IDs or attributes changed")
    for name, old in before["instances"].items():
        expected = list(old)
        if name in targets:
            expected[3] = expected[12] = targets[name].encode().hex()
        if name in poses:
            expected[5:9] = [str(v) for v in poses[name]["xy"]] + [poses[name]["orient"], "PLACED"]
        require(after["instances"][name] == expected, "Native identity/Liberty/properties/pose mismatch: " + name)
        properties = bytes.fromhex(old[11]).decode()
        require(all(p in properties for p in ("fixture_string", "fixture_integer", "fixture_boolean", "fixture_double")),
                "Typed fixture property was not exercised: " + name)
    return {"passed": True, "instances": len(before["instances"]),
            "signal_pg_port_net_ids_and_properties_preserved": True,
            "native_instance_id_and_typed_properties_preserved": True,
            "native_target_liberty_identity_verified": True}


def physical(before, after, targets=None, ordinary=None):
    targets = targets or {}
    if ordinary is None:
        ordinary = {name: {"kind": "reassignment", "before_xy": before["instances"][name]["xy"],
            "before_orient": before["instances"][name]["orient"], "xy": after["instances"][name]["xy"],
            "orient": after["instances"][name]["orient"], "master": master}
            for name, master in targets.items()}
    return physical_audit(before, after, suffixes=SUFFIXES, targets=targets or {},
        displacement_cap_um=45.0, capacity_fraction={"bottom": 0.8, "upper": 0.8},
        hbt_budget_um=0.0, hbt_records={}, ordinary_records=ordinary or {},
        protected_instances={n for n, i in before["instances"].items() if i.get("target_protected")},
        protected_hbts=set())


def generate_fixture(directory, *, capacity=False):
    directory.mkdir()
    poses = []
    if capacity:
        lines = ["module target_native_fixture(input clk, input a, input b, output [11:0] q);"]
        for tier, offset in (("bottom", 0), ("upper", 6)):
            for i in range(6):
                name = "c_%s%d" % (tier[0], i)
                lines.append("BUF_X1_%s %s (.A(a), .Z(q[%d]));" % (tier, name, offset + i))
                poses.append((name, i * 0.57, 0, "PLACED", 0))
        width, height = 4.56, 1.4  # Six of eight actual BUF sites per tier: 75%.
    else:
        lines = ["module target_native_fixture(input clk, input a, input b, output [11:0] q);",
            "wire n_bu, n_ub, n_nand, split_original, split_branch;",
            "BUF_X1_bottom b_to_u (.A(a), .Z(n_bu));",
            "BUF_X1_upper u_to_b (.A(n_bu), .Z(n_ub));",
            "NAND2_X1_bottom nand_to_u (.A1(n_ub), .A2(b), .ZN(n_nand));",
            "NAND2_X1_upper nand_to_b (.A1(n_nand), .A2(a), .ZN(q[0]));",
            "BUF_X1_bottom \\stage[0]  (.A(n_nand), .Z(q[1]));",
            "BUF_X1_bottom protected_dnt (.A(a), .Z(q[2]));",
            "BUF_X1_bottom protected_firm (.A(a), .Z(q[3]));",
            "BUF_X1_upper protected_cover (.A(a), .Z(q[4]));",
            "BUF_X1_upper protected_locked (.A(a), .Z(q[5]));",
            "BUF_X1_bottom branch__SPLITBUF__identity (.A(split_original), .Z(split_branch));",
            "DFF_X1_bottom seq_bottom (.D(n_nand), .CK(clk), .Q(q[7]), .QN());",
            "DFF_X1_upper seq_upper (.D(n_nand), .CK(clk), .Q(q[8]), .QN());",
            "NOR2_X1_bottom non_equivalent (.A1(a), .A2(b), .ZN(q[9]));",
            "NAND2_X1_upper disconnected (.A1(a), .A2(), .ZN(q[10]));",
            "BUF_X1_upper split_driver (.A(a), .Z(split_original));",
            "NAND2_X1_bottom split_moved_sink (.A1(split_branch), .A2(b), .ZN(q[6]));",
            "NAND2_X1_upper split_retained_sink (.A1(split_original), .A2(b), .ZN(q[11]));"]
        poses = [("b_to_u", 0.0, 0, "PLACED", 0), ("u_to_b", 1.14, 0, "PLACED", 0),
            ("nand_to_u", 2.28, 0, "PLACED", 0), ("nand_to_b", 3.42, 0, "PLACED", 0),
            ("stage\\[0\\]", 4.56, 0, "PLACED", 0), ("protected_dnt", 5.70, 0, "PLACED", 1),
            ("protected_firm", 6.84, 0, "FIRM", 0), ("protected_cover", 7.98, 0, "COVER", 0),
            ("protected_locked", 9.12, 0, "LOCKED", 0),
            ("branch__SPLITBUF__identity", 10.26, 0, "PLACED", 0),
            ("seq_bottom", 0.0, 1, "PLACED", 0), ("seq_upper", 4.18, 1, "PLACED", 0),
            ("non_equivalent", 11.40, 0, "PLACED", 0), ("disconnected", 12.54, 0, "PLACED", 0),
            ("split_moved_sink", 13.68, 0, "PLACED", 0), ("split_driver", 14.82, 0, "PLACED", 0),
            ("split_retained_sink", 15.96, 0, "PLACED", 0)]
        width, height = 60.8, 4.2
    lines.append("endmodule")
    (directory / "fixture.v").write_text("\n".join(lines) + "\n")
    (directory / "fixture.sdc").write_text(
        "create_clock -name native_fixture_clk -period 5.0 [get_ports clk]\n"
        "set_input_delay 0.1 -clock native_fixture_clk [get_ports {a b}]\n"
        "set_output_delay 0.1 -clock native_fixture_clk [all_outputs]\n")
    config = "set fixture_width %.8f\nset fixture_height %.8f\nset fixture_poses {\n" % (width, height)
    config += "\n".join("{%s %.8f %d %s %d}" % (n.encode().hex(), x, row, status, protected)
                        for n, x, row, status, protected in poses) + "\n}\n"
    (directory / "fixture_config.tcl").write_text(config)
    manifest = "" if capacity else (
        "# Check the active split branch.\n"
        "record {original_net split_original branch_net split_branch "
        "split_inst branch__SPLITBUF__identity buffer_master BUF_X1_bottom "
        "driver_tier upper buffer_tier bottom retained_tier upper "
        "driver_pin split_driver/Z moved_sinks split_moved_sink/A1 "
        "retained_sinks split_retained_sink/A1}\n")
    (directory / "split_manifest.list").write_text(manifest)


class Harness:
    def __init__(self, args):
        self.args = args
        self.out = args.out.resolve()
        require(self.out.is_relative_to(HERE), "Outputs must stay in the authorized target_native directory")
        self.out.mkdir(parents=True, exist_ok=False)
        self.env = json.loads(args.environment.resolve().read_text())["environment"]
        self.env.update({"OPENROAD_EXE": str(args.openroad.resolve(strict=True)), "NUM_CORES": str(args.threads),
            "TARGET_HARNESS_HOME": str(HERE), "CELL_REASSIGN_RUN_ID": self.out.name,
            "CELL_REASSIGN_PLATFORM": "nangate45_3D", "CELL_REASSIGN_ALGORITHM": "v180",
            "CELL_REASSIGN_STAGE_RECORDS": str(self.out / "stage_times.jsonl"),
            "CELL_REASSIGN_PARENT_ID": self.out.name + "_root", "CELL_REASSIGN_CANDIDATE_ID": "",
            "CELL_REASSIGN_ITERATION": "", "DESIGN_NICKNAME": "target_native_aes",
            "DESIGN_NAME": "target_native_fixture", "CELL_REASSIGN_EXPORT_METRICS": "1"})
        for key, subdir in (("RESULTS_DIR", "results"), ("REPORTS_DIR", "reports"),
                            ("LOG_DIR", "logs"), ("OBJECTS_DIR", "objects")):
            path = self.out / subdir
            path.mkdir()
            self.env[key] = str(path)
        self.platform = Path(self.env["PLATFORM_DIR"])
        self.libs = [Path(p) for p in shlex.split(self.env["LIB_FILES"])]
        self.runner = TargetRunner(self.env, FLOW, timeout_s=args.timeout_s)
        self.summary = {"schema": "taiwei_native_transaction_fixture_v1", "cases": [],
            "native_calls": {"global_route": 0, "detailed_route": 0, "cts": 0, "rcx": 0},
            "tool": identity(self.env["OPENROAD_EXE"]), "threads": args.threads,
            "source_environment": identity(args.environment), "inputs": [], "passed": False}
        files = self.libs + [self.platform / path for path in (
            "lef/NangateOpenCellLibrary.tech21.lef",
            "lef_bottom/NangateOpenCellLibrary.macro.mod.bottom.lef",
            "lef_upper/NangateOpenCellLibrary.macro.mod.upper.lef",
            "lef_bottom/NangateOpenCellLibrary.macro.mod.bottom.cover.lef",
            "lef_upper/NangateOpenCellLibrary.macro.mod.upper.cover.lef", "setRC.tech21.tcl")]
        self.code = [*HERE.glob("*.tcl"), Path(__file__), FLOW / "cell_reassignment/common/apply.tcl",
            FLOW / "cell_reassignment/common/geometry.tcl", FLOW / "cell_reassignment/common/inventory.tcl",
            FLOW / "cell_reassignment/common/export_metrics.tcl",
            FLOW / "cell_reassignment/common/protection.tcl", FLOW / "cell_reassignment/common/split_audit.tcl",
            ADAPTER / "adapter/model.py",
            ADAPTER / "adapter/native.py", ADAPTER / "adapter/audit.py",
            ADAPTER / "ported/src/general_reassign/audit.py"]
        self.summary["inputs"] = [identity(p) for p in files + self.code]
        self.initial_hash = {i["path"]: i["sha256"] for i in self.summary["inputs"]}
        self.fixtures = {}

    def check(self, name, action):
        start = time.monotonic()
        record = {"case": name, "started_utc": datetime.now(timezone.utc).isoformat()}
        try:
            record["evidence"] = action()
            record["passed"] = True
        except Exception as exc:
            record.update(passed=False, error=type(exc).__name__ + ": " + str(exc))
        record["wall_s"] = time.monotonic() - start
        self.summary["cases"].append(record)
        write_json(self.out / "summary.json", self.summary)
        print(json.dumps({k: v for k, v in record.items() if k != "evidence"}, ensure_ascii=False), flush=True)
        return record

    def view_env(self, view):
        bottom = "NangateOpenCellLibrary.macro.mod.bottom%s.lef" % (".cover" if view == "upper_core" else "")
        upper = "NangateOpenCellLibrary.macro.mod.upper%s.lef" % (".cover" if view == "bottom_core" else "")
        return {"LEF_FILES": " ".join(str(self.platform / p) for p in (
            "lef/NangateOpenCellLibrary.tech21.lef", "lef_bottom/" + bottom, "lef_upper/" + upper))}

    def build(self, key, view="core_core", capacity=False):
        directory = self.out / "fixtures" / key
        directory.parent.mkdir(exist_ok=True)
        generate_fixture(directory, capacity=capacity)
        self.runner.run(HERE / "fixture.tcl", directory / "native", label="fixture_build_" + key,
            environment={**self.view_env(view), "TARGET_FIXTURE_HOME": str(directory)})
        data = read_inventory(directory / "inventory.log")
        data["interconnect_model"] = "taiwei_signal_nets"
        data["master_compatibility"] = compatibility(data, self.libs)
        phy = physical(data, data)
        require(phy["passed"], "Constructed native B is illegal: " + repr(phy["errors"]))
        lib = liberty_coverage(data, self.libs)
        require(lib["complete"], "Constructed native B has incomplete Liberty: " + repr(lib["errors"]))
        model = {"path": directory, "data": data, "state": semantic_state(directory / "state.tsv"),
            "sha256": identity(directory / "B.odb")["sha256"], "view": view}
        self.fixtures[key] = model
        for name in ("B.odb", "B.def", "B.v", "approved.sdc", "split_manifest.list"):
            (directory / name).chmod(0o444)
        write_json(directory / "compatibility.json", data["master_compatibility"])
        write_json(directory / "baseline_audit.json", {"physical": phy, "liberty": lib})
        return {"B_sha256": model["sha256"], "actual_instances": len(data["instances"]),
            "native_rows": len(data["rows"]), "master_pairs": len(data["master_compatibility"]["pairs"]),
            "physical": phy, "liberty": lib}

    def assert_immutable(self, fixture):
        require(identity(fixture["path"] / "B.odb")["sha256"] == fixture["sha256"], "Input B mutated")

    def readback(self, fixture, database, directory, label):
        self.runner.run(HERE / "readback.tcl", directory, label=label, environment={
            "TARGET_DB": str(database), "TARGET_SDC": str(fixture["path"] / "approved.sdc"),
            "TARGET_INVENTORY": str(directory / "inventory.log"), "TARGET_STATE": str(directory / "state.tsv")})
        return read_inventory(directory / "inventory.log"), semantic_state(directory / "state.tsv")

    def apply(self, fixture, directory, targets, *, expected_error=None, raw_changes=None):
        directory.mkdir(parents=True)
        data = fixture["data"]
        changes = raw_changes or [(n, data["instances"][n]["master"], m) for n, m in sorted(targets.items())]
        (directory / "changes.tsv").write_text("".join("\t".join(s.encode().hex() for s in change) + "\n" for change in changes))
        env = {"TARGET_DB": str(fixture["path"] / "B.odb"),
            "TARGET_SDC": str(fixture["path"] / "approved.sdc"), "TARGET_CHANGES": str(directory / "changes.tsv"),
            "TARGET_OUTPUT_DB": str(directory / "topology.odb"), "TARGET_INVENTORY": str(directory / "inventory.log"),
            "TARGET_FAILURE_DB": str(directory / "failed_isolated.odb"),
            "TARGET_FAILURE_INVENTORY": str(directory / "failed_inventory.log"),
            "TARGET_FAILURE_STATE": str(directory / "failed_state.tsv")}
        error = None
        try:
            self.runner.run(HERE / "apply_probe.tcl", directory / "process", label="fixture_apply_" + directory.name, environment=env)
        except RuntimeError as exc:
            error = str(exc)
        self.assert_immutable(fixture)
        if expected_error:
            require(error is not None, "Expected native transaction failure did not occur")
            log = (directory / "process/process.log").read_text()
            require(expected_error in log, "Native transaction failed at an unexpected interface: " + log[-2500:])
            require(not (directory / "topology.odb").exists(), "Failed transaction published a committed DB")
            require((directory / "failed_isolated.odb").is_file(), "Isolated failure state was not retained")
            return read_inventory(directory / "failed_inventory.log"), semantic_state(directory / "failed_state.tsv")
        require(error is None, error or "Native transaction failed")
        return read_inventory(directory / "inventory.log"), directory / "topology.odb"

    def geometry(self, fixture, topology_db, directory, poses, *, expected_error=None):
        directory.mkdir(parents=True)
        (directory / "poses.tsv").write_text("".join("\t".join([n.encode().hex(), *(str(x) for x in p["xy"]), p["orient"]]) + "\n"
            for n, p in sorted(poses.items())))
        env = {"TARGET_DB": str(topology_db), "TARGET_SDC": str(fixture["path"] / "approved.sdc"),
            "TARGET_POSES": str(directory / "poses.tsv"), "TARGET_SPLIT_MANIFEST": str(fixture["path"] / "split_manifest.list"),
            "TARGET_SPLIT_AUDIT": str(directory / "split_audit.list"), "TARGET_INVENTORY": str(directory / "inventory.log"),
            "TARGET_OUTPUT_DB": str(directory / "geometry.odb"), "TARGET_OUTPUT_DEF": str(directory / "4_cts.def"),
            "TARGET_OUTPUT_VERILOG": str(directory / "4_cts.v"),
            "TARGET_FAILURE_DB": str(directory / "failed_isolated.odb"),
            "TARGET_FAILURE_INVENTORY": str(directory / "failed_inventory.log"),
            "TARGET_FAILURE_STATE": str(directory / "failed_state.tsv")}
        error = None
        try:
            self.runner.run(HERE / "geometry_probe.tcl", directory / "process", label="fixture_geometry_" + directory.name, environment=env)
        except RuntimeError as exc:
            error = str(exc)
        self.assert_immutable(fixture)
        if expected_error:
            require(error is not None, "Expected native geometry protection failure did not occur")
            log = (directory / "process/process.log").read_text()
            require(expected_error in log, "Native geometry failed at an unexpected interface: " + log[-2500:])
            require(not (directory / "geometry.odb").exists(), "Failed geometry published a committed DB")
            require((directory / "failed_isolated.odb").is_file(), "Isolated geometry failure state was not retained")
            return read_inventory(directory / "failed_inventory.log"), semantic_state(directory / "failed_state.tsv")
        require(error is None, error or "Native geometry commit failed")
        if fixture["path"].name != "capacity":
            report = (directory / "split_audit.list").read_text()
            require("status valid" in report and "direct_split_preserved" in report,
                    "The real nonempty split manifest was not strictly valid: " + report)
        return read_inventory(directory / "inventory.log"), directory / "geometry.odb"

    def noop(self, key, case):
        fixture = self.fixtures[key]
        root = self.out / "cases" / case
        topology, database = self.apply(fixture, root / "apply", {})
        after, database = self.geometry(fixture, database, root / "geometry", {})
        loaded, state = self.readback(fixture, database, root / "readback", "fixture_noop_" + case)
        require(geometry_signature(fixture["data"]) == geometry_signature(loaded), "No-op geometry changed")
        require(logical_signature(fixture["data"]) == logical_signature(loaded), "No-op logic changed")
        return {"state_audit": state_audit(fixture["state"], state), "B_sha256": fixture["sha256"],
                "readback_db_sha256": identity(database)["sha256"], "physical": physical(fixture["data"], after)}

    def missing_master(self):
        f = self.fixtures["normal"]
        data, state = self.apply(f, self.out / "cases/missing_master/apply", {}, expected_error="master transaction identity mismatch: u_to_b",
            raw_changes=[("b_to_u", "BUF_X1_bottom", "BUF_X1_upper"),
                         ("u_to_b", "BUF_X1_upper", "THIS_MASTER_DOES_NOT_EXIST_upper")])
        require(data["instances"]["b_to_u"]["master"] == "BUF_X1_upper", "Native failure did not exercise a partial transaction")
        require(data["instances"]["u_to_b"]["master"] == "BUF_X1_upper", "Missing-master target unexpectedly changed")
        conn = connectivity(f["data"], data, {"b_to_u": "BUF_X1_upper"})
        require(conn["passed"], "Partial isolated transaction changed connectivity")
        return {"expected_native_error": "master transaction identity mismatch: u_to_b", "partial_native_first_swap_observed": True,
            "B_sha256_unchanged": f["sha256"], "committed_candidate_not_published": True, "isolated_connectivity": conn,
            "next_candidate": self.noop("normal", "after_missing_master_from_B")}

    def protected(self, name, native=True):
        f = self.fixtures["normal"]
        old = f["data"]["instances"][name]["master"]
        target = old.replace("_bottom", "_upper") if old.endswith("_bottom") else old.replace("_upper", "_bottom")
        try:
            topology_plan(f["data"], {name: target}, eligible_cells={name}, protected_nets=set(), candidate_id="protected")
        except ValueError as exc:
            host_error = str(exc)
        else:
            raise AssertionError("Host protected target accepted: " + name)
        require("protected target" in host_error, "Wrong host protection failure: " + host_error)
        result = {"host_error": host_error}
        if native:
            native_error = ("protected sequential transaction target: " if f["data"]["instances"][name]["sequential"]
                            else "protected transaction target: ") + name
            data, state = self.apply(f, self.out / "cases" / ("protected_" + name) / "apply", {name: target},
                expected_error=native_error)
            result["native_state"] = state_audit(f["state"], state)
            result["native_guard_rejected"] = True
        return result

    def non_equivalent(self):
        f = self.fixtures["normal"]
        a, b = "NAND2_X1_bottom", "NOR2_X1_upper"
        ma, mb = f["data"]["masters"][a], f["data"]["masters"][b]
        require(ma["pin_details"].keys() == mb["pin_details"].keys(), "Non-equivalence fixture did not have identical native pins")
        require((ma["width"], ma["height"], ma["site"]) == (mb["width"], mb["height"], mb["site"]),
                "Non-equivalence fixture did not have identical native geometry/site")
        libraries = [Library(p) for p in self.libs]
        cells = {n: c for lib in libraries for n, c in lib.cells.items() if n in {a, b}}
        expressions = [next(p.attrs["function"] for p in cells[n].children("pin") if p.attrs.get("direction") == "output") for n in (a, b)]
        tables = [function_table(expr, ["A1", "A2"]) for expr in expressions]
        require(tables[0] != tables[1], "Actual NAND/NOR Boolean functions unexpectedly equivalent")
        try:
            topology_plan(f["data"], {"nand_to_u": b}, eligible_cells={"nand_to_u"}, protected_nets=set(), candidate_id="non_equivalent")
        except ValueError as exc:
            error = str(exc)
        else:
            raise AssertionError("Non-equivalent target passed the verified transaction plan")
        require("unverified target master/pin/function" in error, "Wrong non-equivalent rejection")
        return {"source": a, "target": b, "same_native_pin_bijection_and_geometry": True,
            "actual_liberty_functions": expressions, "truth_tables_A1_A2": tables, "host_error": error}

    def protected_geometry(self, name):
        f = self.fixtures["normal"]
        i = f["data"]["instances"][name]
        poses = {name: {"xy": [i["xy"][0] + f["data"]["rows"][0]["spacing"], i["xy"][1]], "orient": i["orient"]}}
        native_error = ("protected sequential transaction target: " if i["sequential"] else "protected/missing geometry target: ") + name
        data, state = self.geometry(f, f["path"] / "B.odb", self.out / "cases" / ("geometry_protected_" + name), poses,
            expected_error=native_error)
        return {"native_guard_rejected": True, "native_state": state_audit(f["state"], state),
                "B_sha256_unchanged": f["sha256"]}

    def split_violation(self):
        f = self.fixtures["normal"]
        root = self.out / "cases/split_violation"
        topology, database = self.apply(f, root / "apply", {"split_moved_sink": "NAND2_X1_upper"})
        failed, state = self.geometry(f, database, root / "geometry", {}, expected_error="split branch ownership violated")
        require(failed["instances"]["split_moved_sink"]["master"] == "NAND2_X1_upper", "Split ownership failure did not exercise actual sink migration")
        log = (root / "geometry/process/process.log").read_text()
        require("moved_sinks_not_reachable" in log or "branch_net_still_mixed_fanout" in log or "extra_cross_tier_branch" in log,
                "Split failure was not caused by the new live branch violation")
        return {"strict_valid_original_manifest": str(f["path"] / "split_manifest.list"),
            "new_branch_ownership_violation_rejected": True, "candidate_geometry_not_published": True,
            "B_sha256_unchanged": f["sha256"], "next_candidate": self.noop("normal", "after_split_violation_from_B")}

    def candidate(self):
        f = self.fixtures["normal"]
        targets = {"b_to_u": "BUF_X1_upper", "u_to_b": "BUF_X1_bottom",
                   "nand_to_u": "NAND2_X1_upper", "nand_to_b": "NAND2_X1_bottom"}
        plan = topology_plan(f["data"], targets, eligible_cells=set(targets), protected_nets={"clk"}, candidate_id="bidirectional")
        root = self.out / "cases/bidirectional"
        topology, database = self.apply(f, root / "apply", targets)
        conn = connectivity(f["data"], topology, targets)
        require(conn["passed"], "Actual native bidirectional topology audit failed: " + repr(conn))
        poses = {n: {"xy": list(topology["instances"][n]["xy"]), "orient": topology["instances"][n]["orient"]} for n in targets}
        poses["b_to_u"]["xy"][0] += f["data"]["rows"][0]["spacing"]
        planned = deepcopy(topology)
        records = {}
        for n, pose in poses.items():
            i, old = planned["instances"][n], f["data"]["instances"][n]
            dx, dy = pose["xy"][0] - i["xy"][0], pose["xy"][1] - i["xy"][1]
            i.update(xy=list(pose["xy"]), box=[i["box"][0]+dx, i["box"][1]+dy, i["box"][2]+dx, i["box"][3]+dy],
                     orient=pose["orient"], status="PLACED")
            row = next(r for r in planned["rows"] if fits(i, planned["masters"][i["master"]], r))
            records[n] = {"xy": list(i["xy"]), "box": list(i["box"]), "orient": i["orient"], "row": row["name"],
                "master": i["master"], "kind": "reassignment", "before_xy": list(old["xy"]), "before_orient": old["orient"]}
        placement = {"instances": planned["instances"], "placements": records}
        records = ordinary_ledger(f["data"], topology, placement, targets, SUFFIXES)
        phy = physical(f["data"], planned, targets, records)
        require(phy["passed"], "Native-derived candidate geometry was illegal: " + repr(phy["errors"]))
        contract = make_contract(topology, planned, records, {}, targets=targets)
        write_json(root / "geometry_contract.json", contract)
        observed, database = self.geometry(f, database, root / "geometry", poses)
        readback_contract = audit_readback(contract, observed)
        loaded, state = self.readback(f, database, root / "readback", "bidirectional_native_readback")
        state_result = state_audit(f["state"], state, targets, poses)
        actual_phy = physical(f["data"], loaded, targets, records)
        require(actual_phy["passed"], "Native candidate readback physical audit failed")
        lib = liberty_coverage(loaded, self.libs)
        require(lib["complete"], "Native candidate readback Liberty missing")
        measurement = root / "placement_sta"
        self.runner.run(HERE / "placement_measure.tcl", measurement, label="bidirectional_fresh_placement_rc_sta", environment={
            "TARGET_DB": str(database), "TARGET_SDC": str(f["path"] / "approved.sdc"),
            "TARGET_INVENTORY": str(measurement / "inventory.log"), "TARGET_STATE": str(measurement / "state.tsv"),
            "OUTPUT_DIR": str(measurement / "measurement")})
        ep = endpoint_audit(measurement / "measurement")
        metrics = read_metrics(measurement / "measurement/metrics.tsv")
        require(ep["complete"], "Fresh native endpoint coverage failed: " + repr(ep))
        require(all(math.isfinite(metrics[k]) for k in ("setup_wns_ns", "setup_tns_ns", "hold_wns_ns", "hold_tns_ns")),
                "Fresh native setup/hold response was not finite")
        require(not any(ep["native_unconstrained"].values()), "Independent fixture introduced live unconstrained endpoints")
        require(identity(database)["sha256"] != f["sha256"], "Successful candidate did not produce a new physical database")
        self.assert_immutable(f)
        return {"topology_plan": plan, "transaction_audit": conn, "semantic_state": state_result,
            "geometry_readback": readback_contract, "physical": actual_phy, "liberty": lib,
            "fresh_endpoint_audit": ep, "fresh_placement_metrics": metrics,
            "input_B_sha256": f["sha256"], "new_candidate_db_sha256": identity(database)["sha256"],
            "fresh_measurement_process": str(measurement / "process.result.json"),
            "placement_rc_sta": True, "global_route": 0, "detailed_route": 0}

    def illegal_geometry(self, case, dx, expected):
        f = self.fixtures["normal"]
        root = self.out / "cases" / case
        topology, database = self.apply(f, root / "apply", {"b_to_u": "BUF_X1_upper"})
        inst = topology["instances"]["b_to_u"]
        poses = {"b_to_u": {"xy": [inst["xy"][0] + dx, inst["xy"][1]], "orient": inst["orient"]}}
        observed, database = self.geometry(f, database, root / "geometry", poses)
        audit = physical(f["data"], observed, {"b_to_u": "BUF_X1_upper"})
        require(not audit["passed"] and any(expected in e for e in audit["errors"]),
                "Illegal native geometry was not rejected for the intended reason: " + repr(audit["errors"]))
        self.assert_immutable(f)
        return {"expected_native_readback_rejection": expected, "actual_physical_audit": audit,
            "failure_candidate_retained_isolated": str(database), "B_sha256_unchanged": f["sha256"]}

    def capacity(self):
        f = self.fixtures["capacity"]
        root = self.out / "cases/capacity"
        topology, database = self.apply(f, root / "apply", {"c_b0": "BUF_X1_upper"})
        i = topology["instances"]["c_b0"]
        poses = {"c_b0": {"xy": [6 * topology["masters"][i["master"]]["width"], i["xy"][1]], "orient": i["orient"]}}
        observed, database = self.geometry(f, database, root / "geometry", poses)
        result = physical(f["data"], observed, {"c_b0": "BUF_X1_upper"})
        require(result["ordinary_row_geometry"]["passed"], "Capacity test also had illegal row geometry")
        require(not any("overlap" in e for e in result["errors"]), "Capacity fixture did not fit the actual vacant sites")
        require(not result["passed"] and "upper capacity worsened beyond 80 percent" in result["errors"],
                "Real 80% upper capacity violation was not rejected")
        require(result["capacity"]["upper"]["baseline_fraction"] <= 0.8 < result["capacity"]["upper"]["fraction"],
                "Capacity fixture did not cross the actual 80% boundary")
        self.assert_immutable(f)
        return {"native_row_sites_legal": True, "capacity_readback": result,
                "failure_candidate_retained_isolated": str(database), "next_candidate": self.noop("capacity", "after_capacity_from_B")}

    def cover_policy(self, key, expected_source, expected_target):
        f = self.fixtures[key]
        source, target = "BUF_X1_bottom", "BUF_X1_upper"
        require(f["data"]["masters"][source]["class"] == expected_source, "Bottom native master class mismatch")
        require(f["data"]["masters"][target]["class"] == expected_target, "Upper native master class mismatch")
        require(source not in f["data"]["master_compatibility"]["pairs"], "Core/Cover view accepted a transaction pair")
        require(f["data"]["master_compatibility"]["excluded"][source] == "master is not in active Core view", "Wrong Core/Cover exclusion")
        try:
            topology_plan(f["data"], {"b_to_u": target}, eligible_cells={"b_to_u"}, protected_nets=set(), candidate_id=key)
        except ValueError as exc:
            error = str(exc)
        else:
            raise AssertionError("Core/Cover migration was admitted")
        return {"native_bottom_class": expected_source, "native_upper_class": expected_target,
            "host_error": error, "verified_pairs": len(f["data"]["master_compatibility"]["pairs"]),
            "noop": self.noop(key, key + "_noop")}

    def run(self):
        self.check("build_normal_core_core", lambda: self.build("normal"))
        if "normal" not in self.fixtures:
            return
        self.check("noop_complete_semantics", lambda: self.noop("normal", "noop"))
        self.check("partial_swap_missing_master_and_rollback", self.missing_master)
        self.check("native_sequential_master_guard", lambda: self.protected("seq_bottom"))
        self.check("native_sequential_geometry_guard", lambda: self.protected_geometry("seq_bottom"))
        for name in ("protected_dnt", "protected_firm", "protected_cover", "protected_locked", "branch__SPLITBUF__identity"):
            self.check("native_protection_" + name, lambda name=name: self.protected(name))
            self.check("native_geometry_protection_" + name, lambda name=name: self.protected_geometry(name))
        self.check("host_sequential_protection", lambda: self.protected("seq_bottom", native=False))
        self.check("same_pin_geometry_non_equivalent_liberty", self.non_equivalent)
        self.check("strict_real_split_branch_violation_and_rollback", self.split_violation)
        self.check("site_grid_illegal_native_readback", lambda: self.illegal_geometry("off_site", 1, "ordinary row/site/orientation violation: b_to_u"))
        self.check("displacement_over_45um_native_readback", lambda: self.illegal_geometry("displacement", round(45.22 * self.fixtures["normal"]["data"]["dbu"]), "ordinary displacement limit violation: b_to_u"))
        self.check("build_capacity_native_B", lambda: self.build("capacity", capacity=True))
        if "capacity" in self.fixtures:
            self.check("legal_sites_cross_80_percent_capacity_and_rollback", self.capacity)
        for key, view, sc, tc in (("owner", "bottom_core", "CORE", "COVER"), ("receive", "upper_core", "COVER", "CORE")):
            self.check("build_" + key + "_native_view", lambda key=key, view=view: self.build(key, view))
            if key in self.fixtures:
                self.check(key + "_core_cover_fail_closed_and_noop", lambda key=key, sc=sc, tc=tc: self.cover_policy(key, sc, tc))
        self.check("successful_bidirectional_new_native_rc_sta_from_B", self.candidate)
        self.check("after_all_failures_exact_noop_from_B", lambda: self.noop("normal", "after_all_from_B"))
        changed = [str(p) for p in self.code if identity(p)["sha256"] != self.initial_hash[str(p.resolve())]]
        self.summary["code_stable_over_run"] = not changed
        self.summary["code_changed_during_run"] = changed
        self.summary["passed"] = not changed and all(r["passed"] for r in self.summary["cases"])
        route_file = self.out / "router_calls.jsonl"
        self.summary["actual_route_calls"] = [json.loads(l) for l in route_file.read_text().splitlines()] if route_file.exists() else []
        require(not self.summary["actual_route_calls"], "Unexpected routing call in a placement-only native fixture")
        for fixture in self.fixtures.values():
            self.assert_immutable(fixture)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", type=Path, required=True, help="Captured AES target_env.json")
    parser.add_argument("--adapter-root", type=Path, default=ADAPTER, help="Version source to validate; defaults to the original V003 adapter")
    parser.add_argument("--openroad", type=Path, required=True, help="Explicit frozen actual executable")
    parser.add_argument("--out", type=Path, required=True, help="Fresh output under this target_native directory")
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--timeout-s", type=float, default=300)
    args = parser.parse_args()
    if not (1 <= args.threads <= 8) or args.timeout_s <= 0:
        parser.error("Use 1..8 threads and a positive timeout")
    start = time.monotonic()
    harness = Harness(args)
    root = {"run_id": harness.out.name, "record_id": harness.out.name + "_root", "parent_id": "",
        "kind": "root", "stage": "independent_target_native_integration", "platform": "nangate45_3D",
        "design": "target_native_aes", "algorithm": "v180", "iteration": "", "candidate_id": "",
        "started_utc": datetime.now(timezone.utc).isoformat(), "command": [sys.executable, "-B", *sys.argv]}
    try:
        harness.run()
        code = 0 if harness.summary["passed"] else 1
    except Exception as exc:
        harness.summary["harness_error"] = type(exc).__name__ + ": " + str(exc)
        code = 1
    root.update(returncode=code, status="ok" if code == 0 else "failed", wall_s=time.monotonic()-start)
    ledger = harness.out / "stage_times.jsonl"
    append_record(ledger, root)
    summarize(ledger, harness.out / "stage_times.csv", harness.out / "stage_times.json")
    harness.summary["root"] = root
    write_json(harness.out / "summary.json", harness.summary)
    print(json.dumps({"passed": harness.summary["passed"], "cases": len(harness.summary["cases"]),
                      "wall_s": root["wall_s"], "summary": str(harness.out / "summary.json")}), flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
