#!/usr/bin/env python3
"""Read-only native positive/negative linkage tests on existing pilot copies."""
from pathlib import Path

import experiment_common as c
import run_route_ppa as r


def main():
    job = c.OUT / "tests/native_liberty_coverage_20260907"
    job.mkdir(parents=True, exist_ok=False)
    binary = Path(c.read_json(c.OUT / "fresh_route/pilot_v3/dynamic_node/baseline/input_manifest.json")["binary"]["path"])
    results = {}
    for name, version, missing in (("incomplete", "v1", 487), ("complete", "v2", 0)):
        flow = c.OUT / "tests" / ("route_pilot_eval_20260907_" + version) / "flow"
        libraries = [flow / "platforms/nangate45_3D" / sub for sub in
                     ("lib_upper/NangateOpenCellLibrary_typical.upper.lib", "lib_bottom/NangateOpenCellLibrary_typical.bottom.lib")]
        env = {"SCRIPTS_DIR": c.FLOW_MOUNT + "/scripts",
               "PLATFORM_DIR": c.FLOW_MOUNT + "/platforms/nangate45_3D",
               "RESULTS_DIR": c.FLOW_MOUNT + "/results/nangate45_3D/dynamic_node/lol",
               "LIB_FILES": " ".join(c.FLOW_MOUNT + "/" + str(path.relative_to(flow)) for path in libraries),
               "FRESH_LIBERTY_GATE_TCL": str(r.TOOLS / "fresh_liberty_coverage.tcl"),
               "FRESH_COVERAGE_PREFIX": str(job / name)}
        rc = c.command_run(c.docker(flow, [binary, "-no_init", "-no_splash", "-exit",
                                           r.TOOLS / "fresh_liberty_probe.tcl"], env), job / (name + ".log"), check=False)
        summary = {key: int(value) for key, value in r.tsv(job / (name + ".summary.tsv")).items()}
        passed = (rc == 0) == (missing == 0) and summary["missing_or_mismatched_instances"] == missing
        results[name] = {"passed": passed, "returncode": rc, "summary": summary,
                         "libraries": [c.artifact(path) for path in libraries]}
    c.write_json(job / "test_result.json", {"passed": all(case["passed"] for case in results.values()), "cases": results})
    return 0 if all(case["passed"] for case in results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
