#!/usr/bin/env python3
"""Add immutable load-level diagnostics to an existing evaluation, no PPA rerun."""
import argparse
import gzip
import json
from pathlib import Path

import experiment_common as c
import rc_annotation_audit as audit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evaluation", type=Path, required=True)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--public-clock-net", action="append", default=[])
    args = parser.parse_args()
    root = c.relative_output(args.evaluation)
    files = root / "flow/fresh_ppa"
    data = json.load(gzip.open(args.inventory, "rt"))
    wires = set()
    for line in (files / "wire_inventory.tsv").read_text().splitlines():
        name, _, terminals, wired = line.split("\t")[:4]
        if int(terminals) > 1 and wired == "1":
            wires.add(bytes.fromhex(name).decode())
    result = audit.audit(data, files / "fixed_iter1.spef", files / "parasitic_annotation.rpt",
                         wires, c.read_json(root / "rc_annotation_warnings.json"), args.public_clock_net)
    result["inputs"] = [c.artifact(path) for path in (args.inventory, files / "fixed_iter1.spef",
                                                     files / "parasitic_annotation.rpt", files / "wire_inventory.tsv")]
    c.write_json(c.relative_output(args.report), result)
    print(json.dumps({key: result[key] for key in ("loaded_signal_coverage_complete", "wire_multiterm_net_count",
                                                   "spef_dnet_count", "rcx_loop_warning_count", "rcx_loop_net_count")}))


if __name__ == "__main__":
    main()
