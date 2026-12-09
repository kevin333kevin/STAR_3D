from __future__ import annotations

import math
from typing import Any

from .common import hex_name
from .inventory import HBT_MASTERS, is_hbt, tier
from .row_geometry import audit as audit_rows, orientations, canonical, dimensions, choose_orientation


def rect_overlap(a: list[int], b: list[int]) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def manhattan(a: list[int], b: list[int]) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def _row_candidates(row: dict[str, Any], width: int, origin_x: int, radius: int | None) -> list[int]:
    lo, hi = row["box"][0], row["box"][2] - width
    if radius is not None:
        lo, hi = max(lo, origin_x - radius), min(hi, origin_x + radius)
    if hi < lo:
        return []
    spacing = max(1, int(row.get("spacing", 1)))
    anchor = int(row.get("origin", [row["box"][0], row["box"][1]])[0])
    first = anchor + math.ceil((lo - anchor) / spacing) * spacing
    return list(range(first, hi + 1, spacing))


def _vacant_nearest_sites(row, width, height, origin_x, radius, obstacles):
    """Nearest grid sites in each free interval, with exact integer DBU edges.

    A blocker [left,right] forbids origins left-width < x < right.
    The two sites bracketing origin_x suffice for the original distance key;
    callers retain its secondary tie breaks and row iteration order.
    """
    lo, hi = row['box'][0], row['box'][2] - width
    if radius is not None:
        lo, hi = max(lo, origin_x-radius), min(hi, origin_x+radius)
    spacing = max(1, int(row.get('spacing', 1)))
    anchor = int(row.get('origin', [row['box'][0], row['box'][1]])[0])
    first = -((anchor-lo)//spacing)
    last = (hi-anchor)//spacing
    if first > last:
        return []
    y = row['box'][1]
    blocked = []
    for other in obstacles:
        box = other['box']
        if y < box[3] and box[1] < y+height:
            start = max(first, (box[0]-width-anchor)//spacing+1)
            end = min(last, -((anchor-box[2])//spacing)-1)
            if start <= end:
                blocked.append((start, end))
    free = []
    cursor = first
    for start, end in sorted(blocked):
        if start > cursor:
            free.append((cursor, start-1))
        cursor = max(cursor, end+1)
    if cursor <= last:
        free.append((cursor, last))
    index = (origin_x-anchor)//spacing
    candidates = set()
    for start, end in free:
        for near in (index, index+1):
            candidates.add(anchor+min(end, max(start, near))*spacing)
    return sorted(candidates)


def legal_position(
    data: dict[str, Any],
    instance_name: str,
    *,
    destination_master: str,
    occupied: list[dict[str, Any]],
    anchor: list[int],
    radius_dbu: int | None,
    suffixes: dict[str, str],
    row_occupied: dict[str, list[dict[str, Any]]] | None = None,
    allow_reorientation: bool = False,
) -> tuple[list[int], str, dict[str, Any]] | None:
    """Find an actual row/site position; HBTs never enter occupied cells."""
    master = data["masters"].get(destination_master, {})
    source = data["instances"][instance_name]
    size = dimensions(master, source['orient'])
    site = master.get("site", "")
    if size is None:
        return None
    width, height = size
    best = None
    for row in data["rows"]:
        if row.get("site") != site:
            continue
        orient=choose_orientation(master,row,source['orient'],allow_reorientation)
        if orient is None:
            continue
        width,height=dimensions(master,orient)
        if row.get('site_height') not in {None,height}:
            continue
        y = row["box"][1]
        if not (row["box"][1] <= anchor[1] <= row["box"][3] - height or abs(y - anchor[1]) <= (radius_dbu or 10**12)):
            continue
        row_cells = (row_occupied or {}).get(row["name"], occupied)
        obstacles = [other for other in row_cells if other['name'] != instance_name
                     and not is_hbt(other) and tier(other['master'], suffixes) == tier(destination_master, suffixes)]
        for x in _vacant_nearest_sites(row, width, height, anchor[0], radius_dbu, obstacles):
            distance = manhattan(anchor, [x, y])
            key = (distance, abs(y - source["xy"][1]), abs(x - source["xy"][0]), y, x)
            if best is None or key < best[0]:
                best = (key, [x, y], orient, {"row": row["name"], "distance_dbu": distance})
    if best is None:
        return None
    return best[1], best[2], best[3]


def legalize_targets(
    before: dict[str, Any],
    after_topology: dict[str, Any],
    targets: dict[str, str],
    *,
    suffixes: dict[str, str],
    displacement_cap_um: float | None,
    search_radius_um: float,
) -> dict[str, Any]:
    """Legalize changed ordinary cells with a bounded, deterministic row index."""
    dbu = int(before["dbu"])
    radius = int(round(search_radius_um * dbu)) if search_radius_um is not None else None
    cap = int(round(displacement_cap_um * dbu)) if displacement_cap_um is not None else None
    working = {name: dict(inst) for name, inst in after_topology["instances"].items()}
    occupied = [inst for name, inst in working.items() if name not in targets]
    # Index ordinary cells by row y once.  Rebuilding every row's occupancy by
    # scanning every instance made large flat designs scale as rows*instances
    # before the first native geometry call.
    rows_by_y: dict[int, list[str]] = {}
    row_ys: dict[str, int] = {}
    for row in before["rows"]:
        y = int(row["box"][1])
        row_ys[row["name"]] = y
        rows_by_y.setdefault(y, []).append(row["name"])
    row_occupied: dict[str, list[dict[str, Any]]] = {row["name"]: [] for row in before["rows"]}
    for instance in occupied:
        if is_hbt(instance):
            continue
        for row_name in rows_by_y.get(int(instance["box"][1]), ()):
            row_occupied[row_name].append(instance)
    placements: dict[str, Any] = {}
    # Width first reduces the chance that a wide target consumes the only slot.
    order = sorted(targets, key=lambda name: (-int(before["masters"].get(targets[name], {}).get("width", 0)), name))
    for name in order:
        proposed_master = targets[name]
        anchor = list(before["instances"][name]["xy"])
        found = legal_position(before, name, destination_master=proposed_master, occupied=occupied, anchor=anchor, radius_dbu=radius, suffixes=suffixes, row_occupied=row_occupied)
        if found is None:
            raise ValueError(f"no legal row/site vacancy for {name}")
        xy, orient, evidence = found
        distance = manhattan(anchor, xy)
        if cap is not None and distance > cap:
            raise ValueError(f"ordinary displacement cap exceeded for {name}: {distance / dbu:.6f} um")
        working[name]["xy"] = xy
        width, height = dimensions(before["masters"][proposed_master], orient)
        working[name]["box"] = [xy[0], xy[1], xy[0] + width, xy[1] + height]
        working[name]["orient"] = orient
        working[name]["status"] = "PLACED"
        placements[name] = {"xy": xy, "orient": orient, "box": working[name]["box"], "row": evidence["row"], "distance_um": distance / dbu}
        occupied = [inst for cell, inst in working.items() if cell not in targets or cell in placements]
        for row_name in row_occupied:
            row_occupied[row_name] = [instance for instance in row_occupied[row_name] if instance["name"] != name]
        row_occupied[evidence["row"]].append(working[name])
    return {"instances": working, "placements": placements, "search_radius_um": search_radius_um, "displacement_cap_um": displacement_cap_um}


def legalize_hbts(
    before: dict[str, Any], after_topology: dict[str, Any], topology_plan: dict[str, Any], *,
    budget_um: float = 10.0, max_blockers: int = 8, node_budget: int = 20000, scope_budget: int = 16,
    protected_hbts=(), critical_sites=True, critical_axis_budget=64,
    deduplicate_scopes=True, guided_scopes=True, per_scope_node_budget=2048, point_fallback=None,
    vacancy_chain=None,
) -> dict[str, Any]:
    from .hbt_repair_dispatch import repair
    return repair(before, after_topology, topology_plan, budget_um=budget_um,
                  max_blockers=max_blockers, node_budget=node_budget, scope_budget=scope_budget,
                  protected_hbts=protected_hbts, critical_sites=critical_sites,
                  critical_axis_budget=critical_axis_budget, deduplicate_scopes=deduplicate_scopes,
                  guided_scopes=guided_scopes, per_scope_node_budget=per_scope_node_budget,
                  point_fallback=point_fallback, vacancy_chain=vacancy_chain)


def emit_geometry_tcl(placements: dict[str, Any], hbt_records: dict[str, Any]) -> str:
    def q(name: str) -> str:
        return "[unhex " + hex_name(name) + "]"
    lines = [
        "proc unhex {s} { return [encoding convertfrom utf-8 [binary decode hex $s]] }",
        "proc get_inst {n} { set x [[ord::get_db_block] findInst $n]; if {$x eq \"NULL\"} {error \"missing instance\"}; return $x }",
        "if {![info exists ::env(GEOMETRY_INPUT)] || ![info exists ::env(GEOMETRY_OUTPUT)]} { error \"GEOMETRY_INPUT and GEOMETRY_OUTPUT are required\" }",
        "read_db $::env(GEOMETRY_INPUT)",
    ]
    for name, record in sorted(placements.items()):
        lines += [f"set i [get_inst {q(name)}]", f"$i setOrient {record['orient']}", f"$i setLocation {record['xy'][0]} {record['xy'][1]}", "$i setPlacementStatus PLACED"]
    for name, record in sorted(hbt_records.items()):
        lines += [f"set h [get_inst {q(name)}]", f"$h setLocation {record['after_xy'][0]} {record['after_xy'][1]}", "$h setPlacementStatus PLACED"]
    lines.append("write_db $::env(GEOMETRY_OUTPUT)")
    return "\n".join(lines) + "\n"


def physical_audit(
    before: dict[str, Any], after: dict[str, Any], *, suffixes: dict[str, str], targets: dict[str, str],
    displacement_cap_um: float | None, capacity_fraction: dict[str, float], hbt_budget_um: float, hbt_records: dict[str, Any] | None = None,
    protected_instances=(), protected_hbts=(), ordinary_records=None,
) -> dict[str, Any]:
    dbu = int(before["dbu"])
    errors: list[str] = []
    ordinary_rows = audit_rows(after)
    errors.extend(ordinary_rows['errors'])
    if ordinary_records is not None and not set(targets) <= set(ordinary_records):
        errors.append('missing ordinary target placement records')
    ordinary_records=ordinary_records or {}
    for name,record in ordinary_records.items():
        a=before['instances'].get(name);b=after['instances'].get(name)
        if a is None or b is None or is_hbt(a) or is_hbt(b):
            errors.append('invalid ordinary placement record: '+name);continue
        if (record.get('before_xy')!=a['xy'] or record.get('before_orient')!=a['orient']
            or record.get('xy')!=b['xy'] or record.get('orient')!=b['orient']
            or record.get('master')!=b['master']):errors.append('ordinary placement record mismatch: '+name)
        if name not in targets and b['master']!=a['master']:errors.append('collateral master changed: '+name)
        if record.get('kind') != ('reassignment' if name in targets else 'collateral'):
            errors.append('ordinary placement role mismatch: '+name)
    for name,a in before['instances'].items():
        if is_hbt(a):continue
        b=after['instances'].get(name)
        if (a.get('dont_touch') or a.get('block') or a.get('sequential') or a.get('status') in {'LOCKED','FIRM','COVER'}) and b!=a:
            errors.append('fixed ordinary instance changed: '+name)
    for name in set(protected_instances) | set(protected_hbts):
        old, new = before['instances'].get(name), after['instances'].get(name)
        if old is None or new is None or any(old.get(k)!=new.get(k) for k in ('master','xy','orient')):
            errors.append('control-distribution instance changed: '+name)
        if name in protected_hbts and before.get('hbt_pins',{}).get(name)!=after.get('hbt_pins',{}).get(name):
            errors.append('control-distribution HBT connectivity changed: '+name)
    before_names = set(before["instances"])
    after_names = set(after["instances"])
    before_ordinary = {name for name, instance in before["instances"].items() if not is_hbt(instance)}
    after_ordinary = {name for name, instance in after["instances"].items() if not is_hbt(instance)}
    if before_ordinary - after_ordinary:
        errors.append("ordinary instances deleted during geometry stage")
    if after_ordinary - before_ordinary:
        errors.append("ordinary instances created during geometry stage")
    core_area = max(1, (before["core"][2] - before["core"][0]) * (before["core"][3] - before["core"][1]))
    areas = {"upper": 0, "bottom": 0}
    for name, inst in after["instances"].items():
        if not is_hbt(inst):
            current_tier = tier(inst["master"], suffixes)
            if current_tier:
                box = inst["box"]
                if box[0] < before["core"][0] or box[1] < before["core"][1] or box[2] > before["core"][2] or box[3] > before["core"][3]:
                    errors.append(f"core bound violation: {name}")
                areas[current_tier] += max(0, box[2] - box[0]) * max(0, box[3] - box[1])
    # A spatial index covers cross-row rectangles, including fixed macros.
    # Bin size is only an indexing choice, never a placement grid or gate.
    grid = {}
    step = max(1, 8 * dbu)
    for name, instance in after["instances"].items():
        if is_hbt(instance):
            continue
        box = instance['box']
        side = tier(instance['master'], suffixes)
        bins = [(side, x, y) for x in range(box[0]//step, (box[2]-1)//step+1)
                for y in range(box[1]//step, (box[3]-1)//step+1)]
        neighbors = {other for key in bins for other in grid.get(key, ())}
        for other in sorted(neighbors):
            if rect_overlap(box, after['instances'][other]['box']):
                errors.append(f'same-tier overlap: {other}/{name}')
        for key in bins:
            grid.setdefault(key, []).append(name)
    displacements = {}
    for name, inst in after["instances"].items():
        if name not in before["instances"]:
            continue
        if not is_hbt(inst):
            distance = manhattan(before["instances"][name]["xy"], inst["xy"]) / dbu
            displacements[name] = distance
            if name not in targets and name not in ordinary_records and (distance > 0 or inst["orient"] != before["instances"][name]["orient"]):
                errors.append(f"unapproved collateral ordinary movement: {name}")
            if displacement_cap_um is not None and distance > displacement_cap_um + 1e-9:
                errors.append(f"ordinary displacement limit violation: {name}")
            if name in targets and name not in ordinary_records and inst["orient"] != before["instances"][name]["orient"]:
                errors.append(f"orientation changed: {name}")
    hbt_displacements = {}
    for name, inst in after["instances"].items():
        if is_hbt(inst) and name in before["instances"]:
            hbt_displacements[name] = manhattan(before["instances"][name]["xy"], inst["xy"]) / dbu

    for name, distance in hbt_displacements.items():
        if distance > hbt_budget_um + 1e-9:
            errors.append(f"HBT cumulative B displacement limit violation: {name}")
    for name, record in (hbt_records or {}).items():
        inst = after["instances"].get(name)
        if inst is None or not is_hbt(inst):
            errors.append(f"HBT repair record missing instance: {name}")
            continue
        anchor = before["instances"][name]["xy"] if name in before["instances"] else record["anchor_xy"]
        if manhattan(anchor, inst["xy"]) / dbu > hbt_budget_um + 1e-9:
            errors.append(f"HBT reference displacement limit violation: {name}")
        if inst["xy"] != record["after_xy"]:
            errors.append(f"HBT repair position mismatch: {name}")

    # Verify the physical HBT contract from the actual post-transaction
    # inventory.  The grid below is only a spatial index; legal locations
    # obey the actual technology manufacturing phase; this index imposes
    # no additional placement grid.
    from .hbt_phase_constraints import phase_errors
    hbt_geometry_errors: list[str] = phase_errors(before, after)
    hbt_grid_step = max(2 * dbu, dbu)
    hbt_grid: dict[tuple[int, int], list[dict[str, Any]]] = {}
    hbt_records = [inst for inst in after["instances"].values() if is_hbt(inst)]
    for inst in hbt_records:
        master = after.get("masters", {}).get(inst.get("master"), {})
        width, height = int(master.get("width", 0)), int(master.get("height", 0))
        if width != dbu or height != dbu:
            hbt_geometry_errors.append(f"HBT is not 1um x 1um: {inst.get('name')}")
        box = inst.get("box", [])
        xy = inst.get("xy", [])
        if len(box) != 4 or len(xy) != 2 or box != [xy[0], xy[1], xy[0] + width, xy[1] + height]:
            hbt_geometry_errors.append(f"HBT bbox/DBU origin mismatch: {inst.get('name')}")
        if len(box) == 4 and (box[0] < before["die"][0] + dbu or box[1] < before["die"][1] + dbu or box[2] > before["die"][2] - dbu or box[3] > before["die"][3] - dbu):
            hbt_geometry_errors.append(f"HBT die margin violation: {inst.get('name')}")
        if len(xy) == 2 and len(box) == 4:
            key = (xy[0] // hbt_grid_step, xy[1] // hbt_grid_step)
            for gx in range(key[0] - 2, key[0] + 3):
                for gy in range(key[1] - 2, key[1] + 3):
                    for other in hbt_grid.get((gx, gy), ()):
                        other_master = after.get("masters", {}).get(other.get("master"), {})
                        ow, oh = int(other_master.get("width", 0)), int(other_master.get("height", 0))
                        other_box = [other["xy"][0], other["xy"][1], other["xy"][0] + ow, other["xy"][1] + oh]
                        expanded = [other_box[0] - dbu, other_box[1] - dbu, other_box[2] + dbu, other_box[3] + dbu]
                        if rect_overlap(box, expanded):
                            hbt_geometry_errors.append(f"HBT spacing violation: {other.get('name')}/{inst.get('name')}")
            hbt_grid.setdefault(key, []).append(inst)
    baseline_areas = {"upper": 0, "bottom": 0}
    for instance in before["instances"].values():
        if is_hbt(instance):
            continue
        current_tier = tier(instance["master"], suffixes)
        if current_tier:
            box = instance["box"]
            baseline_areas[current_tier] += max(0, box[2] - box[0]) * max(0, box[3] - box[1])
    for current_tier, fraction in capacity_fraction.items():
        limit = core_area * float(fraction)
        # A fixed B may carry a tiny pre-existing area overrun. Preserve the
        # observation and reject only a candidate that worsens it.
        if areas[current_tier] > limit + 1e-9 and areas[current_tier] > baseline_areas[current_tier] + 1e-9:
            errors.append(f"{current_tier} capacity worsened beyond 80 percent")
    return {
        "passed": not errors and not hbt_geometry_errors, "errors": errors + hbt_geometry_errors, "capacity": {t: {"area_dbu2": areas[t], "fraction": areas[t] / core_area, "baseline_area_dbu2": baseline_areas[t], "baseline_fraction": baseline_areas[t] / core_area, "limit": capacity_fraction.get(t), "preexisting_over_limit": baseline_areas[t] > core_area * float(capacity_fraction.get(t, 1.0)) + 1e-9} for t in areas},
        "ordinary_displacement_um": displacements, "hbt_displacement_um": hbt_displacements,
        "ordinary_row_geometry": ordinary_rows,
        "control_distribution": {"protected_instance_count": len(set(protected_instances) | set(protected_hbts)),
            "passed": not any(error.startswith('control-distribution') for error in errors),
            "errors": [error for error in errors if error.startswith('control-distribution')]},
        "hbt_local_budget_um": hbt_budget_um, "hbt_geometry": {"passed": not hbt_geometry_errors, "errors": hbt_geometry_errors, "size_um": [1.0, 1.0], "spacing_um": 1.0, "boundary_margin_um": 1.0}, "cross_tier_projection_overlap_allowed": True,
    }
