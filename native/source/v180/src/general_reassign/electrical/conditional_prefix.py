"""First changed conditional boundary sidecar; never completes a path."""
from collections import Counter
from copy import deepcopy
from math import isfinite


def finite(value):
    value = float(value)
    if not isfinite(value):
        raise ValueError("nonfinite conditional result")
    return value


def condition_key(choice, timing_type):
    # Exact when text, not Boolean equivalence or a guessed side-input value.
    return (choice["when"], choice.get("timing_type", timing_type), choice["sense"])


def condition_interval(library, stage, workpoint):
    """All compatible conditions must be uniquely selectable on BOTH sides.

    Preserve individually evaluable paired branches even if the complete
    interval is unknown. Never substitute the favorable set intersection.
    """
    result = {"status": "unknown", "per_condition": [], "errors": [],
              "delay_delta_interval_ns": None, "output_slew_delta_interval_ns": None,
              "same_condition_assumption": True, "downstream_status": "not_propagated",
              "native_timing_bound": False}
    kind = stage.get("timing_type", "combinational")
    args = (workpoint["input_pin"], workpoint["output_pin"],
            stage["input_transition"], stage["output_transition"])
    catalogues = {}
    try:
        for side in ("B", "M"):
            catalogue = library.arc_choices(workpoint[side + "_master"], *args, timing_type=kind)
            if catalogue.get("complete") is not True:
                result["errors"].append({"side": side, "reason": "incomplete_condition_catalogue"})
            result["errors"].extend({"side": side, "reason": e} for e in catalogue.get("errors", []))
            catalogues[side] = catalogue["choices"]
        if not stage.get("arc_choices"):
            raise ValueError("missing expected B arc_choices")
        expected = Counter(condition_key(c, kind) for c in stage["arc_choices"])
        counts = {side: Counter(condition_key(c, kind) for c in choices)
                  for side, choices in catalogues.items()}
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        result["errors"].append({"reason": str(exc)})
        return result
    if expected != counts["B"]:
        result["errors"].append({"reason": "reported_B_choices_differ_from_complete_B_catalogue"})
    if counts["B"] != counts["M"]:
        result["errors"].append({"reason": "B_M_condition_sets_differ"})
    if not counts["B"]:
        result["errors"].append({"reason": "empty_condition_catalogue"})
    # Preserve B catalogue order for review; do not optimize over condition order.
    union = list(dict.fromkeys([*counts["B"], *counts["M"]]))
    for key in union:
        when, timing_type, sense = key
        row = {"when": when, "timing_type": timing_type, "sense": sense}
        if counts["B"][key] != 1 or counts["M"][key] != 1:
            row.update(status="unknown", reason="condition_missing_or_nonunique")
            result["errors"].append(dict(row))
            result["per_condition"].append(row)
            continue
        selected = {side: next(c for c in choices if condition_key(c, kind) == key)
                    for side, choices in catalogues.items()}
        try:
            if any(c.get("tables_complete") is not True for c in selected.values()):
                raise ValueError("missing_or_nonunique_delay_transition_table")
            values = {}
            for side in ("B", "M"):
                values[side] = library.arc(workpoint[side + "_master"], *args,
                    workpoint[side + "_input_slew_ns"], workpoint[side + "_load_ff"],
                    timing_type=timing_type, when=when)
                finite(values[side]["delay_ns"])
                if finite(values[side]["output_slew_ns"]) < 0:
                    raise ValueError("negative_model_output_slew")
            delay = finite(values["M"]["delay_ns"] - values["B"]["delay_ns"])
            slew = finite(values["M"]["output_slew_ns"] - values["B"]["output_slew_ns"])
            raw_slew = finite(stage["B_output"]["slew_ns"] + slew)
            row.update(status="estimated", B_model=values["B"], M_model=values["M"],
                       delay_delta_ns=delay, output_slew_delta_ns=slew,
                       anchored_M_output_slew_ns=max(0., raw_slew),
                       anchored_slew_clamped=raw_slew < 0,
                       extrapolated=values["B"]["extrapolated"] or values["M"]["extrapolated"])
        except (KeyError, TypeError, ValueError) as exc:
            row.update(status="unknown", reason=str(exc))
            result["errors"].append({"when": when, "reason": str(exc)})
        result["per_condition"].append(row)
    if not result["errors"] and result["per_condition"]:
        rows = result["per_condition"]
        result.update(status="complete_same_condition_envelope",
            delay_delta_interval_ns=[min(r["delay_delta_ns"] for r in rows), max(r["delay_delta_ns"] for r in rows)],
            output_slew_delta_interval_ns=[min(r["output_slew_delta_ns"] for r in rows), max(r["output_slew_delta_ns"] for r in rows)])
    return result


def capture_prefix(engine, trace, progress, exc, *, conditional=False):
    """Called at the original failure; successful stages are never recalculated."""
    stage = progress.get("stage")
    current = progress.get("current")
    at_input = stage is not None and current is not None and progress.get("phase") == "stage"
    if at_input:
        delta = current["arrival_ns"] - stage["B_input"]["arrival_ns"]
        pin = stage["input"]
    elif progress["successful_stages"]:
        last = progress["successful_stages"][-1]
        delta = last["diagnostic"]["delta_arrival_ns"]
        pin = last["stage"]["output"]
    else:
        delta, pin = None, None
    result = {"id": trace["id"], "endpoint": trace.get("endpoint"),
              "successful_prefix_stages": deepcopy(progress["successful_stages"]),
              "prefix_edges": deepcopy(progress["edges"]),
              "prefix_quality": {"metadata_complete": progress.get("quality_metadata_complete", False),
                  "extrapolated": progress.get("prefix_extrapolated"),
                  "anchored_slew_clamps": deepcopy(progress.get("prefix_slew_clamps", [])),
                  "edge_quality": deepcopy(progress.get("edge_quality", []))},
              "prefix_anchor_pin": pin, "signed_prefix_arrival_delta_ns": delta,
              "first_unknown_boundary": {"stage_index": progress.get("stage_index"),
                  "stage": deepcopy(stage), "phase": progress.get("phase"), "reason": str(exc)},
              "workpoint": None, "conditional_interval": None,
              "same_condition_assumption": True, "full_support_unchanged": True,
              "dispatch_connected": False, "global_TNS_prediction": None,
              "downstream_status": "unknown_not_propagated",
              "unknown_output_components": [], "unmodeled_outputs_remain_unknown": True}
    if stage is not None:
        inst = engine.m["pins"].get(stage["output"], {}).get("instance")
        result["unknown_output_components"] = [
            {"component": key, "driver": comp.get("driver"), "receivers": comp.get("receivers", [])}
            for key, comp in engine.m["components"].items()
            if inst is not None and engine.m["pins"].get(comp.get("driver"), {}).get("instance") == inst]
    if not at_input:
        return result
    cache_key = engine.freeze_key((stage, current))
    workpoint = engine.stage_workpoints.get(cache_key)
    result["workpoint"] = deepcopy(workpoint)
    if conditional and workpoint is not None:
        key = engine.freeze_key((stage, workpoint))
        if key not in engine.conditional_cache:
            engine.conditional_cache[key] = condition_interval(engine.lib, stage, workpoint)
        interval = deepcopy(engine.conditional_cache[key])
        # Signed prefix context stays paired with each condition. Do not feed
        # either extremum into a downstream stage or replace a terminal slack.
        for row in interval["per_condition"]:
            if row["status"] == "estimated":
                row["prefix_plus_arc_delta_ns"] = delta + row["delay_delta_ns"]
        result["conditional_interval"] = interval
    return result
