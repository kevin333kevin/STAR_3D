"""Finite solver for compact ordinary row-assignment problems.

The native design inventory is deliberately absent from this module.  A
caller supplies already validated finite pose domains; the solver only keeps
pairwise same-tier non-overlap and chooses a complete assignment.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import time


def _overlap(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def solve(problem, *, state_cap=4096, solution_cap=2, wall_seconds=4.0,
          max_variables=16,
          monotonic=time.monotonic):
    variables = {row["name"]: row for row in problem["variables"]}
    if not 1 <= int(max_variables) <= 48:
        raise ValueError("max_variables must be in [1,48]")
    if not variables or len(variables) > int(max_variables):
        return {"status": "unsupported_geometry", "solutions": [],
                "states": 0, "backtracks": 0}
    if any(not row.get("candidates") for row in variables.values()):
        return {"status": "bounded_exhaustion", "solutions": [],
                "states": 0, "backtracks": 0, "zero_domain": sorted(
                    name for name, row in variables.items() if not row.get("candidates"))}
    started = monotonic()
    states = 0
    backtracks = 0
    assignments = {}
    solutions = []

    def conflict(left, right):
        return (left.get("tier") == right.get("tier")
                and _overlap(left["box"], right["box"]))

    def valid_options(name):
        return [candidate for candidate in variables[name]["candidates"]
                if all(not conflict(candidate, other) for other in assignments.values())]

    def search():
        nonlocal states, backtracks
        if len(solutions) >= solution_cap or states >= state_cap:
            return
        if monotonic() - started >= wall_seconds:
            return
        remaining = [name for name in variables if name not in assignments]
        if not remaining:
            key = tuple((name, tuple(assignments[name]["xy"]), assignments[name]["orient"])
                        for name in sorted(assignments))
            if all(row[0] != key for row in solutions):
                solutions.append((key, {name: dict(candidate)
                                        for name, candidate in assignments.items()}))
            return
        domains = {name: valid_options(name) for name in remaining}
        if any(not domain for domain in domains.values()):
            backtracks += 1
            return
        # Most constrained first.  More potential pair conflicts break ties;
        # opaque identity is deterministic only after geometry-derived keys.
        def variable_key(name):
            degree = sum(any(conflict(left, right)
                             for left in domains[name]
                             for right in domains[other])
                         for other in remaining if other != name)
            return (len(domains[name]), -degree, name)
        name = min(remaining, key=variable_key)

        def candidate_key(candidate):
            loss = sum(sum(conflict(candidate, other) for other in domains[other])
                       for other in remaining if other != name)
            timing = candidate.get("timing_proxy_dbu")
            timing = timing if timing is not None else candidate.get("distance_dbu", 0)
            primary = timing if problem.get("candidate_order") == "timing_proxy" else candidate.get("distance_dbu", 0)
            return (loss, primary, candidate.get("distance_dbu", 0),
                    candidate.get("row_rank", 0), candidate["row"],
                    candidate["xy"][0], candidate["orient"])
        for candidate in sorted(domains[name], key=candidate_key):
            if states >= state_cap or monotonic() - started >= wall_seconds:
                break
            states += 1
            assignments[name] = candidate
            search()
            assignments.pop(name)
            if len(solutions) >= solution_cap:
                break
        if name not in assignments:
            backtracks += 1

    search()
    elapsed = monotonic() - started
    if solutions:
        status = "solutions"
    elif states >= state_cap:
        status = "bounded_exhaustion"
    elif elapsed >= wall_seconds:
        status = "timeout"
    else:
        status = "bounded_exhaustion"
    return {
        "status": status,
        "solutions": [row[1] for row in solutions],
        "states": states,
        "backtracks": backtracks,
        "elapsed_seconds": elapsed,
        "state_cap": state_cap,
        "solution_cap": solution_cap,
        "max_variables": int(max_variables),
    }


def main(argv=None):
    try:
        argv = list(sys.argv[1:] if argv is None else argv)
        if len(argv) != 2:
            raise SystemExit("usage: joint_row_solver INPUT.json OUTPUT.json")
        source, destination = map(Path, argv)
        request = json.loads(source.read_text(encoding="utf-8"))
        result = solve(request["problem"], **request["limits"])
        destination.write_text(json.dumps(result, separators=(",", ":")) + "\n",
                               encoding="utf-8")
    except MemoryError:
        raise SystemExit(73)


if __name__ == "__main__":
    main()
