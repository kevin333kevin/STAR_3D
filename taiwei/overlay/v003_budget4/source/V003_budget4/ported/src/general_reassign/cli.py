from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from .workflow import GeneralReassignWorkflow
from .validation import run_static_validation


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="general-reassign", description="General pre-route LoL/HBT cell reassignment optimizer")
    sub = parser.add_subparsers(dest="command", required=True)
    optimize = sub.add_parser("optimize", help="run the common search, freeze, route, RCX, STA and publication workflow")
    optimize.add_argument("--search-manifest", type=Path, required=True)
    optimize.add_argument("--evaluation-manifest", type=Path, required=True)
    optimize.add_argument("--config", type=Path, required=True)
    optimize.add_argument("--n", type=int, default=8)
    optimize.add_argument("--max-workers", default="auto")
    optimize.add_argument("--design", action="append", help="design entry from the supplied manifests; may be repeated")
    optimize.add_argument("--out", type=Path, required=True, help="run directory; with multiple designs each design is placed below it")
    validate = sub.add_parser("validate", help="run package and static release checks")
    validate.add_argument("--work-root", type=Path, required=True)
    validate.add_argument("--search-manifest", type=Path, required=True)
    validate.add_argument("--evaluation-manifest", type=Path, required=True)
    validate.add_argument("--config", type=Path, required=True)
    validate.add_argument("--out", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "validate":
        result = run_static_validation(args.work_root, args.search_manifest, args.evaluation_manifest, args.config)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["passed"] else 1
    if args.command != "optimize":
        return 2
    output_root = Path(args.out).resolve()
    # Runtime Tcl belongs to the selected executable package, independently
    # of where a caller stores the configuration or output directory.
    work_root = Path(__file__).resolve().parents[2]
    designs = args.design
    workflow = GeneralReassignWorkflow(work_root=work_root, out_root=output_root, search_manifest_path=args.search_manifest, evaluation_manifest_path=args.evaluation_manifest, config_path=args.config, designs=designs, n=args.n, max_workers=args.max_workers)
    result = workflow.run()
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0
