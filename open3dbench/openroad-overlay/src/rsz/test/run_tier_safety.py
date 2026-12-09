#!/usr/bin/env python3
"""Run merged-LoL tier and 2D compatibility tests for an OpenROAD executable."""

from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import subprocess
from datetime import datetime, timezone
from pathlib import Path


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--image", default="open3dbench/lol-refiner:8396d086-aesfix3")
    parser.add_argument(
        "--baseline-binary", type=Path,
        help="Also compare four existing 2D regression logs against this executable.",
    )
    args = parser.parse_args()
    tree = Path(__file__).resolve().parents[4]
    binary = args.binary.resolve(strict=True)
    binary_relative = binary.relative_to(tree)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        parser.error("Output directory must be empty")
    result = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "binary": str(binary),
        "binary_sha256": sha256(binary),
        "image": args.image,
        "tests": {},
        "scope": "Merged-LoL sizing, HBT protection, and hold-insertion fixtures.",
    }
    fixtures = [
        Path(__file__).resolve(),
        Path(__file__).with_name("tier_safe_repair.tcl").resolve(),
        Path(__file__).with_name("tier_safe_repair.def").resolve(),
        Path(__file__).with_name("repair_hold1.def").resolve(),
        Path(__file__).with_name("tier_safe_2d_wrapper.tcl").resolve(),
        tree / "flow/scripts_3D/lol_pre_route_opt.tcl",
    ]
    result["fixture_sha256"] = {str(path): sha256(path) for path in fixtures}
    for mode in ("structural", "hbt_protection", "bottom_hold", "upper_hold",
                 "boundary_removal", "boundary_buffering", "boundary_hold"):
        command = [
            "docker", "run", "--rm", "--entrypoint", "/bin/bash",
            "-v", f"{tree}:/work:ro", "-w", "/work/openroad-src/src/rsz/test",
            "-e", f"TIER_REPAIR_TEST={mode}", args.image, "-lc",
            shlex.join([
                f"/work/{binary_relative}", "-no_init", "-no_splash", "-threads", "1", "-exit",
                "tier_safe_repair.tcl",
            ]),
        ]
        process = subprocess.run(command, text=True, capture_output=True, timeout=180)
        log = process.stdout + process.stderr
        (output / f"{mode}.log").write_text(log)
        passed = process.returncode == 0 and f"TIER_SAFE_REPAIR_PASS {mode}:" in log
        result["tests"][mode] = {
            "passed": passed,
            "returncode": process.returncode,
            "command": command,
            "log": str(output / f"{mode}.log"),
        }
        print(f"{mode}: {'PASS' if passed else 'FAIL'} (exit {process.returncode})", flush=True)
    if args.baseline_binary:
        baseline = args.baseline_binary.resolve(strict=True)
        baseline_relative = baseline.relative_to(tree)
        result["baseline_binary"] = str(baseline)
        result["baseline_binary_sha256"] = sha256(baseline)
        result["two_d_comparison"] = {}
        fixture_names = (
            "resize1.tcl", "reg2.def", "repair_setup1.tcl", "repair_setup1.def",
            "repair_hold2.tcl", "repair_hold1.def", "remove_buffers1.tcl",
            "remove_buffers1.def", "remove_buffers1.defok",
        )
        for test in ("resize1", "repair_setup1", "repair_hold2", "remove_buffers1"):
            pair = {}
            for label, executable in (("baseline", baseline_relative), ("new", binary_relative)):
                # Test fixtures create results next to helpers.tcl.
                # Copy only these tiny fixtures into the disposable container,
                # and keep the original source/data mounts read-only.
                setup = [
                    "mkdir /tmp/rsz_2d",
                    shlex.join(["cp", "/work/openroad-src/test/helpers.tcl", "/tmp/rsz_2d/"]),
                    shlex.join([
                        "cp", *(f"/work/openroad-src/src/rsz/test/{name}" for name in fixture_names),
                        "/tmp/rsz_2d/",
                    ]),
                    "ln -s /work/openroad-src/test/Nangate45 /tmp/rsz_2d/Nangate45",
                    "cd /tmp/rsz_2d",
                    shlex.join([
                        f"/work/{executable}", "-no_init", "-no_splash", "-threads", "1",
                        "-exit", "/work/openroad-src/src/rsz/test/tier_safe_2d_wrapper.tcl",
                    ]),
                ]
                command = [
                    "docker", "run", "--rm", "--entrypoint", "/bin/bash",
                    "-v", f"{tree}:/work:ro", "-e", f"TIER_2D_TEST={test}",
                    args.image, "-lc", "set -e\n" + "\n".join(setup),
                ]
                process = subprocess.run(command, text=True, capture_output=True, timeout=180)
                log = process.stdout + process.stderr
                logpath = output / f"2d_{test}_{label}.log"
                logpath.write_text(log)
                pair[label] = {"returncode": process.returncode, "log": str(logpath), "command": command}
            same_log = Path(pair["baseline"]["log"]).read_bytes() == Path(pair["new"]["log"]).read_bytes()
            pair["identical_log"] = same_log
            pair["passed"] = same_log and all(pair[label]["returncode"] == 0 for label in ("baseline", "new"))
            result["two_d_comparison"][test] = pair
            print(f"2D {test}: {'PASS' if pair['passed'] else 'FAIL'}", flush=True)
    result["fixtures_unchanged_during_run"] = all(
        sha256(Path(path)) == digest for path, digest in result["fixture_sha256"].items()
    )
    result["passed"] = result["fixtures_unchanged_during_run"] and all(
        test["passed"] for test in result["tests"].values()
    )
    if "two_d_comparison" in result:
        result["passed"] = result["passed"] and all(
            test["passed"] for test in result["two_d_comparison"].values()
        )
    (output / "results.json").write_text(json.dumps(result, indent=2) + "\n")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
