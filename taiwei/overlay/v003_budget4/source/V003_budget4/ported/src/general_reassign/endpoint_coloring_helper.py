"""Bounded Liberty model and endpoint-path tier-coloring helper.

The helper accepts only compact fresh-B data, runs under an external prlimit,
and never invokes OpenROAD.  Its fixed-slew/fixed-residual-wire quantities are
hypotheses used to order candidates; native timing remains authoritative.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import sys

from .electrical.liberty_tables import Library, numbers


# The path report prints rounded slack while the endpoint table retains more
# digits.  This is 0.0001 ps, above their observed formatting discrepancy and
# far below any material setup improvement or genuinely missing path gap.
BASELINE_REPORT_SLACK_TOL_NS = 1e-7


def _table_load_knots(lib, table):
    template = lib.templates.get(table.args[0]) if table.args else None
    for index in (1, 2):
        variable = template.attrs.get(f"variable_{index}") if template else None
        raw = table.attrs.get(
            f"index_{index}",
            template.attrs.get(f"index_{index}") if template else None)
        if variable == "total_output_net_capacitance" and raw is not None:
            return [value * lib.cap_ff for value in numbers(raw)]
    return []


def _branch_key(arc):
    return [arc.attrs.get("when"),
            arc.attrs.get("timing_type", "combinational"),
            arc.attrs.get("timing_sense")]


def _arc_model(lib, query):
    pin = lib.pin(query["master"], query["output_pin"])
    matches = []
    for arc in pin.children("timing"):
        if query["input_pin"] not in str(arc.attrs.get("related_pin", "")).split():
            continue
        tables = arc.children("cell_" + query["output_transition"])
        if len(tables) != 1:
            return {"supported": False,
                    "reason": "incomplete conditional delay catalogue"}
        table = tables[0]
        knots = _table_load_knots(lib, table)
        if not knots:
            return {"supported": False, "reason": "load axis unavailable"}
        curve = []
        for knot in knots:
            value, outside = lib.lookup(table, float(query["input_slew_ns"]), knot)
            if outside or not math.isfinite(value):
                return {"supported": False,
                        "reason": "input slew outside conditional table"}
            curve.append([float(knot), float(value)])
        if any(right[1] + 1e-12 < left[1]
               for left, right in zip(curve, curve[1:])):
            return {"supported": False,
                    "reason": "nonmonotone conditional load response"}
        matches.append({"branch_key": _branch_key(arc), "curve": curve})
    if not matches:
        return {"supported": False, "reason": "timing arc unavailable"}
    matches.sort(key=lambda row: json.dumps(row["branch_key"], sort_keys=True))
    return {"supported": True, "branches": matches,
            "conditional_branches_complete": True}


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


def build_models(problem):
    paths = [Path(item) for item in problem["library_paths"]]
    total = sum(path.stat().st_size for path in paths)
    if total > int(problem["limits"]["max_library_bytes"]):
        raise RuntimeError("library bytes exceed endpoint-coloring cap")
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
    return {"arcs": arcs, "caps": caps, "library_bytes": total}


def _catalogue(model):
    if not model or not model.get("supported"):
        return None
    return {tuple(row["branch_key"]): row["curve"]
            for row in model["branches"]}


def _enrich_output(raw, models):
    b_catalogue = _catalogue(models["arcs"].get(raw["b_arc_query_id"]))
    paired_catalogue = (_catalogue(models["arcs"].get(
        raw.get("paired_arc_query_id"))) if raw.get("driver_movable") else None)
    if b_catalogue is None:
        return {**raw, "model_supported": False,
                "unknown_reason": "B driver arc unsupported"}
    if raw.get("driver_movable") and (
            paired_catalogue is None
            or set(paired_catalogue) != set(b_catalogue)):
        return {**raw, "model_supported": False,
                "unknown_reason": "paired conditional catalogue mismatch"}
    receivers = []
    for receiver in raw["receivers"]:
        before = models["caps"].get(receiver["before_cap_query_id"])
        after = models["caps"].get(receiver["after_cap_query_id"])
        if before is None or after is None:
            return {**raw, "model_supported": False,
                    "unknown_reason": "receiver pin capacitance unavailable"}
        receivers.append({**receiver, "before_cap_ff": before,
                          "after_cap_ff": after})
    hbt_caps = {}
    for tier_name, query_id in raw.get("hbt_cap_query_ids", {}).items():
        value = models["caps"].get(query_id)
        if value is not None:
            hbt_caps[tier_name] = value
    if set(hbt_caps) != set(raw.get("required_hbt_tiers", ())):
        return {**raw, "model_supported": False,
                "unknown_reason": "directional HBT capacitance unavailable"}
    return {**raw, "model_supported": True,
            "b_branches": [{"branch_key": list(key), "curve": curve}
                           for key, curve in sorted(
                               b_catalogue.items(), key=lambda item: repr(item[0]))],
            "paired_branches": ([{"branch_key": list(key), "curve": curve}
                                 for key, curve in sorted(
                                     paired_catalogue.items(),
                                     key=lambda item: repr(item[0]))]
                                if paired_catalogue is not None else None),
            "receivers": receivers, "hbt_caps_by_driver_tier": hbt_caps,
            "conditional_catalogues_match": (paired_catalogue is None
                                                or set(paired_catalogue)
                                                == set(b_catalogue))}


def enrich_context(context, models):
    return {**context, "outputs": [_enrich_output(row, models)
                                    for row in context["outputs"]]}


def _branch_map(rows):
    return {tuple(row["branch_key"]): row["curve"] for row in rows}


def evaluate_context(context, moved):
    """Evaluate an absolute B/opposite-tier map against represented paths."""
    moved = set(moved)
    outside = moved - {row["name"] for row in context["variables"]}
    if outside:
        raise ValueError("moved cells outside the declared context: "
                         + ", ".join(sorted(outside)[:8]))
    stage_results = {}
    unknown_components = 0
    for output in context["outputs"]:
        result = {"stage_id": output["stage_id"], "supported": False}
        affected = ({output["driver"]} if output.get("driver_movable")
                    else set())
        affected.update(receiver["name"] for receiver in output["receivers"]
                        if receiver.get("movable_in_context"))
        if not (moved & affected):
            # With this complete output component retained at B, the fixed-slew
            # model delta is zero.  No Liberty interpolation is needed at B's
            # native load, which can itself lie outside the library table.
            result.update({"supported": True,
                           "conditional_delay_delta_ns": 0.0,
                           "unchanged_component_at_B": True,
                           "unchanged_unsupported_model": not bool(
                               output.get("model_supported"))})
            stage_results[output["stage_id"]] = result
            continue
        if not output.get("model_supported"):
            result["unknown_reason"] = output.get("unknown_reason")
            stage_results[output["stage_id"]] = result
            continue
        driver_moved = output["driver"] in moved and output["driver_movable"]
        driver_tier_after = (output["paired_driver_tier"] if driver_moved
                             else output["driver_tier"])
        direct_before = 0.0
        direct_after = 0.0
        remote_before = False
        remote_after = False
        direct_interconnect = output.get("interconnect_model") == "taiwei_signal_nets"
        for receiver in output["receivers"]:
            receiver_moved = (receiver["name"] in moved
                              and receiver["movable_in_context"])
            before_tier = receiver["before_tier"]
            after_tier = (receiver["after_tier"] if receiver_moved
                          else before_tier)
            if direct_interconnect or before_tier == output["driver_tier"]:
                direct_before += float(receiver["before_cap_ff"])
            else:
                remote_before = True
            if direct_interconnect or after_tier == driver_tier_after:
                direct_after += float(receiver[
                    "after_cap_ff" if receiver_moved else "before_cap_ff"])
            else:
                remote_after = True
        if remote_before:
            cap = output["hbt_caps_by_driver_tier"].get(output["driver_tier"])
            if cap is None:
                result["unknown_reason"] = "B directional HBT cap unavailable"
                stage_results[output["stage_id"]] = result
                continue
            direct_before += float(cap)
        if remote_after:
            cap = output["hbt_caps_by_driver_tier"].get(driver_tier_after)
            if cap is None:
                result["unknown_reason"] = "result directional HBT cap unavailable"
                stage_results[output["stage_id"]] = result
                continue
            direct_after += float(cap)
        load_after = (float(output["native_output_load_ff"])
                      + direct_after - direct_before)
        if load_after < 0 or not math.isfinite(load_after):
            result["unknown_reason"] = "invalid hypothetical load"
            stage_results[output["stage_id"]] = result
            continue
        before_rows = _branch_map(output["b_branches"])
        after_rows = _branch_map(output["paired_branches"] if driver_moved
                                 else output["b_branches"])
        deltas = []
        for key in sorted(before_rows, key=repr):
            before = interpolate(before_rows[key],
                                 float(output["native_output_load_ff"]))
            after = interpolate(after_rows[key], load_after)
            if before is None or after is None:
                deltas = []
                break
            deltas.append(after - before)
        if not deltas:
            result["unknown_reason"] = "hypothetical load outside matched tables"
            stage_results[output["stage_id"]] = result
            continue
        result.update({
            "supported": True,
            "driver_moved": driver_moved,
            "driver_tier_before": output["driver_tier"],
            "driver_tier_after": driver_tier_after,
            "direct_pin_load_before_ff": direct_before,
            "direct_pin_load_after_ff": direct_after,
            "native_output_load_ff": output["native_output_load_ff"],
            "hypothetical_output_load_ff": load_after,
            # Largest delay delta is the conservative conditional envelope.
            "conditional_delay_delta_ns": max(deltas),
        })
        stage_results[output["stage_id"]] = result

    paths = []
    endpoint_paths = {}
    for path in context["paths"]:
        stages = [stage_results.get(stage_id) for stage_id in path["stage_ids"]]
        supported = (bool(stages)
                     and bool(path.get("complete_arc_occurrence_support", False))
                     and all(row and row.get("supported") for row in stages))
        if supported:
            delta = sum(float(row["conditional_delay_delta_ns"]) for row in stages)
            slack = float(path["baseline_slack_ns"]) - delta
        else:
            delta, slack = None, float(path["baseline_slack_ns"])
        row = {**path, "model_supported": supported,
               "conditional_path_delay_delta_ns": delta,
               "hypothetical_slack_ns": slack}
        paths.append(row)
        endpoint_paths.setdefault(path["endpoint"], []).append(row)

    endpoints = []
    total_debt = 0.0
    added_debt = 0.0
    worst_debt = 0.0
    total_relief = 0.0
    unknown_paths = 0
    for endpoint, rows in sorted(endpoint_paths.items()):
        endpoint_baseline = min(float(row.get(
            "endpoint_baseline_slack_ns", row["baseline_slack_ns"]))
            for row in rows)
        reported_baseline = min(float(row["baseline_slack_ns"])
                                for row in rows)
        baseline_path_gap = reported_baseline - endpoint_baseline
        baseline_path_present = (
            abs(baseline_path_gap) <= BASELINE_REPORT_SLACK_TOL_NS)
        # The path report rounds each slack independently of the endpoint
        # table.  When they agree within formatting tolerance, translate the
        # whole reported path envelope to the fresh-B endpoint value.  This
        # makes an empty move map exactly neutral, including unknown paths.
        alignment = (endpoint_baseline - reported_baseline
                     if baseline_path_present else 0.0)
        baseline = (endpoint_baseline if baseline_path_present else
                    min(endpoint_baseline, reported_baseline))
        modeled = [row for row in rows if row["model_supported"]]
        unknown = [row for row in rows if not row["model_supported"]]
        unknown_paths += len(unknown)
        # An unknown alternative retains its B slack in the path-max envelope.
        # This forbids apparent endpoint recovery obtained by dropping the
        # unmodeled bottleneck.  Unknown effects are never assumed positive.
        after_candidates = [row["hypothetical_slack_ns"] + alignment
                            for row in modeled]
        after_candidates.extend(float(row["baseline_slack_ns"]) + alignment
                                for row in unknown)
        # A genuinely omitted endpoint-table worst path is a fixed B guard.
        # A materially worse reported path conflicts with the endpoint table;
        # hold that reported B value as a guard too, so no relief is inferred
        # from inconsistent sources even if the path itself is modeled.
        if baseline_path_gap > BASELINE_REPORT_SLACK_TOL_NS:
            after_candidates.append(endpoint_baseline)
        elif baseline_path_gap < -BASELINE_REPORT_SLACK_TOL_NS:
            after_candidates.append(reported_baseline)
        after = min(after_candidates, default=baseline)
        debt = max(0.0, -after)
        baseline_debt = max(0.0, -baseline)
        total_debt += debt
        added_debt += max(0.0, debt - baseline_debt)
        worst_debt = max(worst_debt, debt)
        total_relief += baseline_debt - debt
        endpoints.append({"endpoint": endpoint,
                          "baseline_worst_slack_ns": baseline,
                          "hypothetical_worst_slack_ns": after,
                          "baseline_debt_ns": baseline_debt,
                          "hypothetical_debt_ns": debt,
                          "represented_paths": len(rows),
                          "modeled_paths": len(modeled),
                          "endpoint_baseline_path_present": baseline_path_present,
                          "endpoint_baseline_path_gap_ns": baseline_path_gap,
                          "endpoint_baseline_alignment_ns": alignment})
    unknown_components += sum(
        int(row.get("unknown_incident_components", 0))
        for row in context["variables"] if row["name"] in moved)
    unknown = unknown_paths + unknown_components
    cost = len(moved)
    if context["lane"] == "wns":
        score = [worst_debt, total_debt, added_debt, unknown,
                 -total_relief, cost, sorted(moved)]
    else:
        score = [added_debt, total_debt, worst_debt, unknown,
                 -total_relief, cost, sorted(moved)]
    improved = sorted(
        ((row["baseline_debt_ns"] - row["hypothetical_debt_ns"],
          row["endpoint"]) for row in endpoints), reverse=True)
    return {"score": score, "stage_results": list(stage_results.values()),
            "paths": paths, "endpoints": endpoints,
            "total_debt_ns": total_debt, "added_debt_ns": added_debt,
            "worst_debt_ns": worst_debt, "total_relief_ns": total_relief,
            "unknown_count": unknown,
            "dominant_improved_endpoint": improved[0][1] if improved else None,
            "modeled_quantities_are_hypothetical": True}


def _rank_beam(rows, width):
    rows.sort(key=lambda item: tuple(item[0]["score"]))
    chosen, signatures = [], set()
    for evaluation, state in rows:
        signature = evaluation.get("dominant_improved_endpoint")
        if signature is not None and signature not in signatures:
            chosen.append((evaluation, state))
            signatures.add(signature)
            if len(chosen) == width:
                return chosen
    for item in rows:
        if item not in chosen:
            chosen.append(item)
            if len(chosen) == width:
                break
    return chosen


def _solve_role(context, role, limits):
    critical_anchors = set(context["anchors"])
    anchors = set(critical_anchors if role == "held_anchor" else ())
    variables = [row for row in context["variables"] if row["name"] not in anchors]
    ranked = sorted(variables, key=lambda row: (
        -float(row.get("path_debt_weight", 0.0)),
        -float(row.get("arc_weight", 0.0)),
        int(row.get("unknown_incident_components", 0)), row["name"]))
    if role == "joint_release":
        anchor_rows = [row for row in ranked if row["name"] in critical_anchors]
        ordered = anchor_rows + [row for row in ranked
                                 if row["name"] not in critical_anchors]
    else:
        ordered = ranked
    names = [row["name"] for row in ordered]
    rank = {name: index for index, name in enumerate(names)}
    component_moves = [frozenset(name for name in group if name in rank)
                       for group in context.get("component_variable_sets", ())]
    component_moves = [group for group in component_moves if 1 < len(group) <= 16]
    cap = int(limits["states_per_role"])
    width = int(limits["beam_width"])
    child_cap = int(limits["children_per_state"])
    max_moves = int(limits["max_moves"])
    empty = frozenset()
    cache = {empty: evaluate_context(context, empty)}
    charged = 1
    beam = [(cache[empty], empty)]
    archive = []
    while beam and charged < cap:
        candidates = []
        for _, state in beam:
            toggles = [frozenset(set(state) ^ {name})
                       for name in names[:child_cap]]
            # Pair exchanges and whole-component moves expose non-monotone maps.
            if state:
                for removed in sorted(state, key=lambda name: rank[name])[:4]:
                    for added in [name for name in names if name not in state][:4]:
                        toggles.append(frozenset((set(state) - {removed}) | {added}))
            toggles.extend(frozenset(set(state) ^ set(group))
                           for group in component_moves[:4])
            for candidate in toggles:
                if (not candidate or len(candidate) > max_moves
                        or candidate in cache or charged >= cap):
                    continue
                evaluation = evaluate_context(context, candidate)
                cache[candidate] = evaluation
                charged += 1
                candidates.append((evaluation, candidate))
                archive.append((evaluation, candidate))
        beam = _rank_beam(candidates, width)
    if role == "joint_release":
        # A J slot is the explicit release ablation.  Keep the best states that
        # actually exercise at least one released anchor; otherwise H and J can
        # collapse to the same receiver-only candidate despite different
        # domains.  This filter is fixed before native work and uses no timing
        # response from a candidate.
        participating = [(evaluation, state) for evaluation, state in archive
                         if set(state) & critical_anchors]
        # An anchor-participating state is required to test
        # driver release.  Return no alternatives so the fixed slot is charged
        # as a host failure instead of masquerading as a receiver-only J.
        archive = participating
    archive = _rank_beam(archive, int(limits["retained_states"]))
    alternatives = [{"map": sorted(state), "evaluation": evaluation}
                    for evaluation, state in archive]
    return {"role": role, "anchors_held": sorted(anchors),
            "alternatives": alternatives,
            "best_map": alternatives[0]["map"] if alternatives else [],
            "best_evaluation": (alternatives[0]["evaluation"]
                                if alternatives else cache[empty]),
            "states_charged": charged, "state_cap": cap,
            "all_children_charged": True,
            "joint_release_requires_anchor_participation": (
                role == "joint_release" and bool(critical_anchors))}


def _guarded_better(challenger, reference):
    """Require a strict represented setup gain without added endpoint debt."""
    epsilon = 1e-12
    if challenger["added_debt_ns"] > reference["added_debt_ns"] + epsilon:
        return False
    total = challenger["total_debt_ns"]
    worst = challenger["worst_debt_ns"]
    old_total = reference["total_debt_ns"]
    old_worst = reference["worst_debt_ns"]
    return ((total < old_total - epsilon and worst <= old_worst + epsilon)
            or (worst < old_worst - epsilon
                and total <= old_total + epsilon))


def _best_of_coloring_and_frontier(context, role, limits):
    from .endpoint_coloring_frontier import solve_role as solve_frontier

    coloring = _solve_role(context, role, limits)
    frontier = solve_frontier(context, role, limits)
    use_frontier = (frontier["frontier_complete"]
                    and bool(frontier["best_map"])
                    and _guarded_better(frontier["best_evaluation"],
                                        coloring["best_evaluation"]))
    primary, fallback = ((frontier, coloring) if use_frontier
                         else (coloring, None))
    alternatives = []
    seen = set()
    primary_name = ("component_frontier" if use_frontier
                    else "variable_coloring")
    for solver, rows in ((primary_name, primary["alternatives"][:2]),
                         ("variable_coloring", fallback["alternatives"][:2]
                          if fallback is not None else [])):
        for row in rows:
            moved = tuple(sorted(row["map"]))
            if (not moved or moved in seen
                    or row["evaluation"]["added_debt_ns"] > 1e-12):
                continue
            if (solver == "component_frontier"
                    and not _guarded_better(row["evaluation"],
                                            coloring["best_evaluation"])):
                continue
            seen.add(moved)
            alternatives.append({**row, "solver": solver})
    return {**primary, "alternatives": alternatives,
            "best_map": alternatives[0]["map"] if alternatives else [],
            "best_evaluation": (alternatives[0]["evaluation"]
                                if alternatives
                                else coloring["best_evaluation"]),
            "states_charged": (coloring["states_charged"]
                               + frontier["states_charged"]),
            "state_cap": 2 * int(limits["states_per_role"]),
            "selected_solver": ("component_frontier" if use_frontier
                                else "variable_coloring"),
            "coloring_states_charged": coloring["states_charged"],
            "frontier_states_charged": frontier["states_charged"],
            "frontier_complete": frontier["frontier_complete"],
            "frontier_components": frontier["components"],
            "frontier_strict_guarded_improvement": use_frontier,
            "geometry_alternatives_charged_max": len(alternatives)}


def solve(problem):
    models = build_models(problem)
    contexts = []
    solver_mode = problem.get("solver_mode", "variable_coloring")
    if solver_mode not in ("variable_coloring",
                           "best_of_coloring_and_frontier"):
        raise ValueError("unknown endpoint-coloring solver mode")
    role_solver = (_best_of_coloring_and_frontier
                   if solver_mode == "best_of_coloring_and_frontier"
                   else _solve_role)
    for raw in problem["contexts"]:
        context = enrich_context(raw, models)
        contexts.append({"context": context,
                         "held": role_solver(context, "held_anchor",
                                             problem["solve_limits"]),
                         "joint": role_solver(context, "joint_release",
                                              problem["solve_limits"])})
    return {"schema": "general_reassign_endpoint_coloring_solution_v1",
            "library_bytes": models["library_bytes"], "contexts": contexts,
            "solver_mode": solver_mode}


def main():
    try:
        request = json.loads(Path(sys.argv[1]).read_text())
        if request.get("schema") != "general_reassign_endpoint_coloring_request_v1":
            raise ValueError("unsupported endpoint-coloring request")
        output = solve(request)
        Path(sys.argv[2]).write_text(json.dumps(output, separators=(",", ":")))
    except MemoryError:
        raise SystemExit(73)


if __name__ == "__main__":
    main()
