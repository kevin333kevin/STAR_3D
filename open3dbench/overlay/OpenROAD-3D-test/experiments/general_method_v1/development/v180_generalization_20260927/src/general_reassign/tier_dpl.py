"""Merge two independently legalized die placements into one audited 3D state."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from pathlib import Path

from .inventory import is_hbt, tier
from .placement import manhattan, rect_overlap
from .row_geometry import audit as audit_rows, fits


def read_poses(path: Path) -> dict[str, dict]:
    """Read the bounded native DPL pose export (all names are UTF-8 hex)."""
    poses = {}
    for number, raw in enumerate(Path(path).read_text(
            encoding="utf-8", errors="strict").splitlines(), 1):
        if not raw or raw.startswith("#"):
            continue
        fields = raw.split("\t")
        if len(fields) != 10 or fields[0] != "P":
            raise ValueError(f"invalid tier DPL pose record at line {number}")
        try:
            name = bytes.fromhex(fields[1]).decode("utf-8")
            master = bytes.fromhex(fields[2]).decode("utf-8")
            xy = [int(fields[3]), int(fields[4])]
            box = [int(value) for value in fields[6:10]]
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValueError(
                f"invalid tier DPL pose encoding at line {number}") from exc
        if name in poses:
            raise ValueError("duplicate tier DPL pose: " + name)
        poses[name] = {"name": name, "master": master, "xy": xy,
                       "orient": fields[5], "box": box}
    if not poses:
        raise ValueError("tier DPL pose export is empty")
    return poses


def retained_cells(descriptor: dict) -> set[str]:
    """Return cells whose B pose is part of candidate response evidence."""
    result = set()
    native = descriptor.get("native_repair_evidence", {})
    result.update(native.get("hard_retained_B_cells", ()))
    endpoint = descriptor.get("endpoint_coloring_evidence", {})
    result.update(endpoint.get("hard_retained_B_cells", ()))
    result.update(endpoint.get("hard_retained_context_cells", ()))
    builder = descriptor.get("response_union_evidence", {}).get(
        "builder_evidence", {})
    result.update(builder.get("hard_retained_B_cells", ()))
    return result


def write_protected(path: Path, names) -> None:
    values = sorted(set(names))
    Path(path).write_text("".join(
        name.encode("utf-8").hex() + "\n" for name in values),
        encoding="ascii")


def audit_merged_ordinary(after: dict, *, suffixes: dict[str, str]) -> dict:
    """Fail closed on completed ordinary legality before any HBT repair.

    HBT geometry is deliberately outside this gate because it is still an
    unfinished repair request at this stage.  Every ordinary cell, on both
    dies, must already have legal row geometry and no same-tier overlap.
    """
    row_audit = audit_rows(after)
    errors = list(row_audit["errors"])
    dbu = int(after["dbu"])
    step = max(1, 8 * dbu)
    grid = {}
    counts = {side: 0 for side in suffixes}
    for name in sorted(after["instances"]):
        instance = after["instances"][name]
        if is_hbt(instance):
            continue
        side = tier(instance["master"], suffixes)
        if side not in counts:
            errors.append("ordinary cell has no configured die: " + name)
            continue
        counts[side] += 1
        box = instance["box"]
        bins = [(side, x, y)
                for x in range(box[0] // step, (box[2] - 1) // step + 1)
                for y in range(box[1] // step, (box[3] - 1) // step + 1)]
        neighbors = {other for key in bins for other in grid.get(key, ())}
        for other in sorted(neighbors):
            if rect_overlap(box, after["instances"][other]["box"]):
                errors.append(f"same-tier overlap: {other}/{name}")
        for key in bins:
            grid.setdefault(key, []).append(name)
    return {
        "schema": "general_reassign_pre_hbt_ordinary_audit_v1",
        "passed": not errors,
        "errors": errors,
        "row_geometry": row_audit,
        "ordinary_cells_by_die": counts,
        "hbt_geometry_checked": False,
        "stage": "ordinary_placement_complete_before_hbt_repair",
    }


def merge_legalized_poses(before: dict, topology: dict, targets: dict,
                          pose_by_tier: dict[str, dict[str, dict]], *,
                          suffixes: dict[str, str], protected=(),
                          displacement_cap_um=None) -> dict:
    """Verify complete tier partitions and create the ordinary geometry ledger.

    Both tier inputs may start with arbitrary same-tier overlaps.  Each native
    DPL output must be legal later under the normal whole-design physical audit;
    this merger only proves identity, tier, row, protected-pose and displacement
    invariants before HBT repair.
    """
    expected = {side: {name for name, inst in topology["instances"].items()
                       if not is_hbt(inst)
                       and tier(inst["master"], suffixes) == side}
                for side in suffixes}
    if set(pose_by_tier) != set(expected):
        raise ValueError("tier DPL outputs do not cover the configured tiers")
    for side in sorted(expected):
        observed = set(pose_by_tier[side])
        if observed != expected[side]:
            missing = sorted(expected[side] - observed)[:8]
            extra = sorted(observed - expected[side])[:8]
            raise ValueError(
                f"tier DPL identity mismatch for {side}: missing={missing} extra={extra}")

    protected = set(protected)
    instances = deepcopy(topology["instances"])
    rows_by_y = defaultdict(list)
    for row in before["rows"]:
        rows_by_y[row["box"][1]].append(row)
    records = {}
    dbu = before["dbu"]
    for side in sorted(expected):
        for name in sorted(expected[side]):
            pose = pose_by_tier[side][name]
            top = topology["instances"][name]
            old = before["instances"][name]
            if pose["master"] != top["master"]:
                raise ValueError("tier DPL changed master: " + name)
            if tier(pose["master"], suffixes) != side:
                raise ValueError("tier DPL changed assigned die: " + name)
            final = instances[name]
            final.update(xy=list(pose["xy"]), orient=pose["orient"],
                         box=list(pose["box"]))
            is_block = bool(old.get("block") or top.get("block")
                            or old.get("type") == "BLOCK"
                            or top.get("type") == "BLOCK")
            if is_block:
                # Fixed macros do not occupy standard-cell rows.  Native DPL
                # exports their unchanged pose with the tier partition, so
                # keep the full partition identity check but require an exact
                # B-pose/master match instead of a row fit.
                if (name in targets or top["master"] != old["master"]
                        or any(final.get(key) != old.get(key)
                               for key in ("master", "xy", "orient", "box"))):
                    raise ValueError("tier DPL changed a fixed block: " + name)
                row = None
            else:
                row = next((row for row in rows_by_y.get(final["box"][1], ())
                            if fits(final, before["masters"][final["master"]], row)),
                           None)
                if row is None:
                    raise ValueError("tier DPL emitted a non-row pose: " + name)
            immovable = (name in protected or old.get("dont_touch")
                         or old.get("block") or old.get("sequential")
                         or old.get("status") in {"LOCKED", "FIRM", "COVER"})
            if immovable and any(final.get(key) != old.get(key)
                                 for key in ("xy", "orient")):
                raise ValueError("tier DPL moved a protected/fixed cell: " + name)
            distance = manhattan(old["xy"], final["xy"]) / dbu
            if (displacement_cap_um is not None
                    and distance > float(displacement_cap_um) + 1e-9):
                raise ValueError("tier DPL exceeded cumulative displacement: " + name)
            changed = (name in targets or any(final.get(key) != old.get(key)
                       for key in ("master", "xy", "orient")))
            if changed:
                if row is None:
                    raise ValueError("tier DPL recorded a changed fixed block: " + name)
                records[name] = {
                    "kind": "reassignment" if name in targets else "collateral",
                    "before_xy": list(old["xy"]),
                    "before_orient": old["orient"],
                    "xy": list(final["xy"]), "orient": final["orient"],
                    "master": final["master"], "row": row["name"],
                }
    if not set(targets) <= set(records):
        raise ValueError("tier DPL ledger is missing reassignment targets")
    collateral = {name: deepcopy(record) for name, record in records.items()
                  if name not in targets}
    return {
        "instances": instances, "placements": records,
        "ordinary_repair": collateral,
        "repair_steps": [{"method": "native_tier_dpl",
                          "tiers": sorted(expected),
                          "moved_or_reoriented_cells": len(records),
                          "collateral_cells": len(collateral)}],
        "search_radius_um": None,
        "displacement_cap_um": displacement_cap_um,
        "allows_collateral_reorientation": True,
        "ordinary_scope": {
            "method": "native_tier_dpl",
            "temporary_same_tier_overlap_allowed": True,
            "both_dies_legalized_independently": True,
            "final_overlap_allowed": False,
            "dpl_pose_counts": {side: len(pose_by_tier[side])
                                for side in sorted(pose_by_tier)},
            "recorded_changed_cells": len(records),
            "recorded_collateral_cells": len(collateral),
            "displacement_cap_um": displacement_cap_um,
        },
    }
