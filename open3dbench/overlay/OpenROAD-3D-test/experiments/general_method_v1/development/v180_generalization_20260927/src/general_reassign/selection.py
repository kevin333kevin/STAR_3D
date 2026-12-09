from __future__ import annotations

import math
from typing import Any, Iterable


SETUP_METRICS = ("setup_tns_ns", "setup_wns_ns")
HOLD_METRICS = ("hold_tns_ns", "hold_wns_ns")


def _number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def metric_gain(baseline: Any, measured: Any) -> float | None:
    """Return the unrounded percentage gain for a negative baseline metric."""
    b, m = _number(baseline), _number(measured)
    if b is None or m is None or b >= 0:
        return None
    return 100.0 * (m - b) / abs(b)


def closed_metric(baseline: Any, measured: Any) -> dict[str, Any]:
    b, m = _number(baseline), _number(measured)
    if b is None:
        return {"status": "unknown_baseline", "gain_percent": None}
    if b >= 0:
        return {"status": "already_closed", "gain_percent": None, "baseline": b, "measured": m}
    return {"status": "open", "gain_percent": metric_gain(b, m), "baseline": b, "measured": m}


def _nonregresses(measured: dict[str, Any], baseline: dict[str, Any], keys: Iterable[str]) -> bool:
    for key in keys:
        m, b = _number(measured.get(key)), _number(baseline.get(key))
        if m is None or b is None or m < b:
            return False
    return True


def assess_candidate(
    baseline: dict[str, Any],
    measured: dict[str, Any],
    *,
    physical_passed: bool = True,
    timing_passed: bool = True,
    target_percent: float = 20.0,
) -> dict[str, Any]:
    """Assess physical validity and setup gains at full numeric precision."""
    gains = {key: metric_gain(baseline.get(key), measured.get(key)) for key in SETUP_METRICS}
    closed = {key: closed_metric(baseline.get(key), measured.get(key)) for key in SETUP_METRICS + HOLD_METRICS}
    setup_closed = all(closed[key]["status"] == "already_closed" for key in SETUP_METRICS)
    setup_nonregression = _nonregresses(measured, baseline, SETUP_METRICS)
    hold_nonregression = _nonregresses(measured, baseline, HOLD_METRICS)
    target_metrics = [key for key in SETUP_METRICS if gains[key] is not None and gains[key] > target_percent]
    positive_gain = any(value is not None and value > 0 for value in gains.values())
    eligible = bool(physical_passed and timing_passed and setup_nonregression and positive_gain)
    if setup_closed:
        eligible = False
    target_metric = max(target_metrics, key=lambda key: (gains[key], key)) if target_metrics and eligible else None
    return {
        "physical_passed": bool(physical_passed),
        "timing_passed": bool(timing_passed),
        "setup_nonregression": setup_nonregression,
        "hold_nonregression": hold_nonregression,
        "hold_policy": "reported_only",
        "gains_percent": gains,
        "closed_metrics": closed,
        "setup_both_already_closed": setup_closed,
        "target_metrics_over_threshold": target_metrics,
        "target_percent": target_percent,
        "target_met": bool(target_metrics) and eligible,
        "target_10pct_met": eligible and any(value is not None and value > 10 for value in gains.values()),
        "target_20pct_met": eligible and any(value is not None and value > 20 for value in gains.values()),
        "target_metric": target_metric,
        "eligible": eligible,
        "reason": (
            "eligible"
            if eligible
            else "both_setup_metrics_already_closed"
            if setup_closed
            else "physical_or_timing_failure"
            if not physical_passed or not timing_passed
            else "setup_nonregression_failure"
            if not setup_nonregression
            else "no_positive_setup_improvement"
        ),
    }


def _asc_or_inf(value: Any) -> tuple[int, float]:
    value = _number(value)
    return (1, 0.0) if value is None else (0, value)


def ranking_key(record: dict[str, Any]) -> tuple[Any, ...]:
    assessment = record.get("assessment", record)
    gains = assessment.get("gains_percent", {})
    defined = sorted((value for value in gains.values() if value is not None), reverse=True)
    first = defined[0] if defined else float("-inf")
    second = defined[1] if len(defined) > 1 else float("-inf")
    return (-first, -second, _asc_or_inf(record.get("metrics", {}).get("power_total_w")), _asc_or_inf(record.get("metrics", {}).get("design_area_um2")), str(record.get("candidate_id", "")))


def _dominates(left: dict[str, Any], right: dict[str, Any]) -> bool:
    lm, rm = left.get("metrics", {}), right.get("metrics", {})
    # Higher slack/TNS and lower power/area are preferred. Missing values do
    # not dominate known values and cannot accidentally sort as zero.
    dimensions = [(lm.get(key), rm.get(key), True) for key in SETUP_METRICS]
    dimensions.extend((lm.get(key), rm.get(key), False) for key in ("power_total_w", "design_area_um2"))
    at_least = False
    for lv, rv, higher in dimensions:
        lv, rv = _number(lv), _number(rv)
        if lv is None or rv is None:
            if lv is None and rv is not None:
                return False
            continue
        if higher and lv < rv:
            return False
        if not higher and lv > rv:
            return False
        if lv != rv:
            at_least = True
    return at_least


def pareto_front(records: Iterable[dict[str, Any]]) -> list[str]:
    valid = [r for r in records if r.get("status") == "complete" and r.get("assessment", {}).get("physical_passed") and r.get("assessment", {}).get("timing_passed")]
    result = []
    for record in valid:
        if not any(other is not record and _dominates(other, record) for other in valid):
            result.append(str(record.get("candidate_id")))
    return sorted(result)


def select_portfolio(
    baseline: dict[str, Any],
    records: list[dict[str, Any]],
    *,
    n: int,
    target_percent: float = 20.0,
) -> dict[str, Any]:
    assessments = []
    for record in records:
        record["assessment"] = assess_candidate(
            baseline,
            record.get("metrics", {}),
            physical_passed=record.get("physical_passed", False),
            timing_passed=record.get("timing_passed", False),
            target_percent=target_percent,
        )
        assessments.append(record)
    eligible = sorted((r for r in assessments if r["assessment"]["eligible"]), key=ranking_key)
    selected = eligible[0] if eligible else None
    return {
        "schema": "general_reassign_selection_v1",
        "n_requested": n,
        "eligible_candidate_ids": [r["candidate_id"] for r in eligible],
        "best_eligible_candidate_id": selected["candidate_id"] if selected else None,
        "fallback": selected is None,
        "fallback_reason": "fixed_B_if_no_eligible_positive_setup_improvement" if selected is None else None,
        "pareto_candidate_ids": pareto_front(assessments),
        "candidates": assessments,
    }
