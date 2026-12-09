#!/usr/bin/env python3
"""Run the HBT-boundary ECO and setup/hold tests on a supplied input."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shlex
import shutil
import subprocess
from run_tier_safety import sha256


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--sdc", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--design", choices=["aes", "jpeg", "ariane133"], default="aes")
    parser.add_argument("--mode", choices=["buffer_removal", "full_repair"], default="buffer_removal")
    parser.add_argument("--timeout", type=int, default=1200)
    parser.add_argument("--image", default="open3dbench/lol-refiner:8396d086-aesfix3")
    args = parser.parse_args()
    tree = Path(__file__).resolve().parents[4]
    binary = args.binary.resolve(strict=True)
    source = args.input.resolve(strict=True)
    sdc = args.sdc.resolve(strict=True)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        parser.error("Output directory must be empty")
    shutil.copy2(source, output / "4_cts.odb")
    shutil.copy2(sdc, output / "4_cts.sdc")
    platform = "/work/flow/platforms/nangate45_3D"
    hbt, buffer = {
        "aes": ("HBT_BOTIN_13280", "max_cap408"),
        "jpeg": ("HBT_BOTIN_69759", "max_cap115"),
        "ariane133": ("HBT_BOTIN_180538", "wire626"),
    }[args.design]
    env = {
        "TIER_TREE": "/work", "TIER_AES_MODE": args.mode,
        "TIER_BOUNDARY_DESIGN": args.design,
        "TIER_BOUNDARY_HBT": hbt,
        "TIER_BOUNDARY_BUFFER": buffer,
        "SCRIPTS_DIR": "/work/flow/scripts", "PLATFORM_DIR": platform,
        "PLATFORM": "nangate45_3D", "RESULTS_DIR": "/regression",
        "REPORTS_DIR": "/regression/reports", "IDEAL_CLOCK": "1",
        "LIB_FILES": f"{platform}/lib_bottom/NangateOpenCellLibrary_typical.bottom.lib "
                     f"{platform}/lib_upper/NangateOpenCellLibrary_typical.upper.lib",
        "DONT_USE_CELLS": "TAPCELL_X1_upper FILLCELL_X1_upper AOI211_X1_upper OAI211_X1_upper "
                          "TAPCELL_X1_bottom FILLCELL_X1_bottom AOI211_X1_bottom OAI211_X1_bottom",
        "PREOPT_REPAIR_TNS": "100", "PREOPT_MAX_PASSES": "10000",
    }
    command = ["docker", "run", "--rm", "--entrypoint", "/bin/bash",
               "-v", f"{tree}:/work:ro", "-v", f"{output}:/regression:rw", "-w", "/regression"]
    for key, value in env.items():
        command.extend(["-e", f"{key}={value}"])
    command.extend([args.image, "-lc", shlex.join([
        f"/work/{binary.relative_to(tree)}", "-no_init", "-no_splash", "-threads", "1", "-exit",
        "/work/openroad-src/src/rsz/test/tier_safe_aes.tcl",
    ])])
    files = [binary, source, sdc, Path(__file__).resolve(),
             Path(__file__).with_name("tier_safe_aes.tcl"),
             tree / "flow/scripts_3D/lol_pre_route_opt.tcl"]
    result = {"design": args.design, "mode": args.mode, "command": command,
              "file_sha256": {str(p): sha256(p) for p in files}}
    (output / "command.json").write_text(json.dumps(result, indent=2) + "\n")
    with (output / "run.log").open("w") as log:
        try:
            process = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=args.timeout)
            result["returncode"] = process.returncode
        except subprocess.TimeoutExpired:
            result["returncode"] = -1
            result["timeout"] = args.timeout
    result["files_unchanged_during_run"] = all(sha256(Path(p)) == h for p, h in result["file_sha256"].items())
    result["passed"] = result["returncode"] == 0 and result["files_unchanged_during_run"] and (
        f"TIER_SAFE_AES_PASS {args.mode}" in (output / "run.log").read_text())
    (output / "results.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"passed": result["passed"], "returncode": result["returncode"], "output": str(output)}))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
