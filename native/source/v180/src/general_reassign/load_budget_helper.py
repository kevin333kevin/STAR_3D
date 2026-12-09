"""Hard-limited Liberty queries and receiver-partition beam search.

The helper consumes compact JSON.  It never opens an ODB, invokes native
tools, or observes routed results.  The parent starts it through ``prlimit``.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import sys

from .electrical.liberty_tables import Library, numbers


def _table_load_knots(lib, table):
    template = lib.templates.get(table.args[0]) if table.args else None
    for index in (1, 2):
        variable = (template.attrs.get(f"variable_{index}")
                    if template else None)
        raw = table.attrs.get(
            f"index_{index}",
            template.attrs.get(f"index_{index}") if template else None)
        if variable == "total_output_net_capacitance" and raw is not None:
            return [value * lib.cap_ff for value in numbers(raw)]
    return []


def _arc_model(lib, query):
    cell = query["master"]
    output_pin = query["output_pin"]
    input_pin = query["input_pin"]
    polarity = query["output_transition"]
    slew = float(query["input_slew_ns"])
    load = float(query["native_output_load_ff"])
    matches = []
    pin = lib.pin(cell, output_pin)
    for arc in pin.children("timing"):
        if input_pin not in str(arc.attrs.get("related_pin", "")).split():
            continue
        tables = arc.children("cell_" + polarity)
        if len(tables) != 1:
            return {"supported": False,
                    "reason": "incomplete conditional delay catalogue"}
        table = tables[0]
        knots = _table_load_knots(lib, table)
        if not knots:
            return {"supported": False, "reason": "load axis unavailable"}
        curve = []
        for knot in knots:
            value, outside = lib.lookup(table, slew, knot)
            if outside or not math.isfinite(value):
                return {"supported": False,
                        "reason": "input slew outside conditional table"}
            curve.append([float(knot), float(value)])
        if any(right[1] + 1e-12 < left[1]
               for left, right in zip(curve, curve[1:])):
            return {"supported": False,
                    "reason": "nonmonotone conditional load response"}
        if not curve[0][0] - 1e-12 <= load <= curve[-1][0] + 1e-12:
            return {"supported": False,
                    "reason": "native output load outside table"}
        matches.append({
            "when": arc.attrs.get("when"),
            "timing_type": arc.attrs.get("timing_type", "combinational"),
            "timing_sense": arc.attrs.get("timing_sense"),
            "curve": curve,
        })
    if not matches:
        return {"supported": False, "reason": "timing arc unavailable"}
    return {"supported": True, "branches": matches,
            "conditional_branches_complete": True,
            "native_output_load_ff": load, "input_slew_ns": slew,
            "output_transition": polarity}


def build_models(problem):
    paths = [Path(item) for item in problem["library_paths"]]
    total = sum(path.stat().st_size for path in paths)
    if total > int(problem["limits"]["max_library_bytes"]):
        raise RuntimeError("library bytes exceed model-helper cap")
    libraries = [Library(path) for path in paths]
    by_master = {}
    for lib in libraries:
        for master in lib.cells:
            if master in by_master:
                raise RuntimeError("master appears in multiple libraries")
            by_master[master] = lib
    arcs = {}
    for query in problem["arc_queries"]:
        lib = by_master.get(query["master"])
        if lib is None:
            arcs[query["query_id"]] = {
                "supported": False, "reason": "master unavailable"}
            continue
        try:
            arcs[query["query_id"]] = _arc_model(lib, query)
        except (KeyError, TypeError, ValueError) as exc:
            arcs[query["query_id"]] = {
                "supported": False, "reason": str(exc)[:256]}
    caps = {}
    for query in problem["cap_queries"]:
        lib = by_master.get(query["master"])
        if lib is None:
            caps[query["query_id"]] = None
            continue
        try:
            value = lib.input_cap_ff(query["master"], query["pin"],
                                     query.get("transition"))
            caps[query["query_id"]] = (float(value)
                                       if math.isfinite(value) else None)
        except (KeyError, TypeError, ValueError):
            caps[query["query_id"]] = None
    return {"schema": "general_reassign_load_budget_models_v1",
            "arcs": arcs, "input_caps_ff": caps,
            "library_bytes": total}


def interpolate(curve, value):
    if value < curve[0][0] - 1e-12 or value > curve[-1][0] + 1e-12:
        return None
    if value <= curve[0][0]:
        return curve[0][1]
    for left, right in zip(curve, curve[1:]):
        if value <= right[0]:
            ratio = ((value - left[0]) / (right[0] - left[0])
                     if right[0] != left[0] else 0.0)
            return left[1] + ratio * (right[1] - left[1])
    return curve[-1][1]


def evaluate_context(context, moved):
    moved = set(moved)
    total_shortfall = 0.0
    total_regression = 0.0
    total_achieved = 0.0
    unknown = 0
    outputs = []
    for output in context["outputs"]:
        near_before = 0.0
        near_after = 0.0
        remote_before = False
        remote_after = False
        for receiver in output["receivers"]:
            before_tier = receiver["before_tier"]
            after_tier = (receiver["after_tier"]
                          if receiver["name"] in moved else before_tier)
            if before_tier == output["driver_tier"]:
                near_before += float(receiver["before_cap_ff"])
            else:
                remote_before = True
            if after_tier == output["driver_tier"]:
                near_after += float(receiver[
                    "after_cap_ff" if receiver["name"] in moved
                    else "before_cap_ff"])
            else:
                remote_after = True
        hbt = float(output["driver_hbt_input_cap_ff"])
        direct_before = near_before + (hbt if remote_before else 0.0)
        direct_after = near_after + (hbt if remote_after else 0.0)
        load_after = (float(output["native_output_load_ff"])
                      + direct_after - direct_before)
        reductions = []
        for branch in output["branches"]:
            before = interpolate(branch["curve"],
                                 float(output["native_output_load_ff"]))
            after = interpolate(branch["curve"], load_after)
            if before is None or after is None:
                reductions = []
                break
            reductions.append(before - after)
        achieved = min(reductions) if reductions else None
        request = float(output["requested_relief_ns"])
        if achieved is None:
            unknown += 1
            shortfall = request
            regression = 0.0
        else:
            shortfall = max(0.0, request - achieved)
            regression = max(0.0, -achieved)
            total_achieved += achieved
        total_shortfall += shortfall / max(request, 1e-12)
        total_regression += regression
        outputs.append({
            "output_id": output["output_id"],
            "native_output_load_ff": output["native_output_load_ff"],
            "hypothetical_output_load_ff": load_after,
            "direct_pin_load_before_ff": direct_before,
            "direct_pin_load_after_ff": direct_after,
            "requested_relief_ns": request,
            "conditional_envelope_achieved_ns": achieved,
            "model_supported_after_map": achieved is not None,
        })
    unknown += sum(int(variable.get("unknown_incident_components", 0))
                   for variable in context["variables"]
                   if variable["name"] in moved)
    return {"score": [total_shortfall + 4.0 * total_regression,
                       unknown, -total_achieved, len(moved),
                       sorted(moved)],
            "outputs": outputs, "unknown_count": unknown,
            "total_achieved_ns": total_achieved,
            "total_normalized_shortfall": total_shortfall,
            "modeled_quantities_are_hypothetical": True}


def _solve_context(context, limits):
    names = [row["name"] for row in context["variables"]]
    coverage_order = sorted(context["variables"], key=lambda row: (
        -float(row.get("coverage_debt_ns", 0.0)),
        int(row.get("unknown_incident_components", 0)), row["name"]))
    control_size = min(len(coverage_order),
                       int(context.get("control_size", 4)))
    control = [row["name"] for row in coverage_order[:control_size]]
    state_cap = int(limits["states_per_context"])
    beam_width = int(limits["beam_width"])
    children = int(limits["children_per_state"])
    max_moves = int(limits.get("max_receiver_moves", len(names)))
    beam = [frozenset()]
    seen = {frozenset()}
    best = None
    archive = {}
    states = 0
    variable_rank = {row["name"]: index
                     for index, row in enumerate(coverage_order)}
    while beam and states < state_cap:
        ranked = []
        for state in beam:
            states += 1
            evaluation = evaluate_context(context, state)
            key = tuple(evaluation["score"])
            if state and (best is None or key < best[0]):
                best = (key, state, evaluation)
            if state:
                archive[state] = evaluation
            if states >= state_cap:
                break
            additions = sorted((name for name in names if name not in state),
                               key=lambda name: variable_rank[name])[:children]
            neighbors = [frozenset(set(state) | {name})
                         for name in additions
                         if len(state) < max_moves]
            if state and additions:
                # Bounded replacements expose interactions without cycling.
                for removed in sorted(state)[:max(1, children // 4)]:
                    for added in additions[:max(1, children // 4)]:
                        candidate = frozenset((set(state) - {removed}) | {added})
                        if len(candidate) <= max_moves:
                            neighbors.append(candidate)
            for candidate in neighbors:
                if candidate in seen:
                    continue
                seen.add(candidate)
                row = evaluate_context(context, candidate)
                ranked.append((tuple(row["score"]), candidate))
        ranked.sort(key=lambda item: item[0])
        beam = [state for _, state in ranked[:beam_width]]
    if best is None and names:
        state = frozenset([coverage_order[0]["name"]])
        best = ((), state, evaluate_context(context, state))
    load_map = sorted(best[1]) if best else []
    evaluation = best[2] if best else evaluate_context(context, ())
    alternatives = sorted(
        ({"map": sorted(state), "evaluation": row}
         for state, row in archive.items()),
        key=lambda item: tuple(item["evaluation"]["score"]))[:16]
    return {"context": context["context"], "control_map": control,
            "load_map": load_map, "load_evaluation": evaluation,
            "load_alternatives": alternatives,
            "states_charged": min(states, state_cap),
            "state_cap": state_cap,
            "control_is_coverage_only": True,
            "load_map_uses_inverse_conditional_envelope": True}


def solve(problem):
    return {"schema": "general_reassign_load_budget_solution_v1",
            "contexts": [_solve_context(context, problem["limits"])
                         for context in problem["contexts"]]}


def main():
    try:
        request = json.loads(Path(sys.argv[1]).read_text())
        if request["schema"] == "general_reassign_load_budget_model_request_v1":
            output = build_models(request)
        elif request["schema"] == "general_reassign_load_budget_solve_request_v1":
            output = solve(request)
        else:
            raise ValueError("unsupported load-budget helper request")
        Path(sys.argv[2]).write_text(json.dumps(output, separators=(",", ":")))
    except MemoryError:
        # A distinct code lets the parent charge the fixed slot for an actual
        # address-space exhaustion without hiding ordinary programming errors.
        raise SystemExit(73)


if __name__ == "__main__":
    main()
