"""Validation and application of a descriptor-bound ordinary placement plan."""
from copy import deepcopy

from .inventory import is_hbt, tier
from .placement import manhattan, rect_overlap
from .row_geometry import audit as audit_rows, dimensions
from .joint_row_assignment import plan_identity


def apply(before, topology, targets, certificate, *, suffixes,
          displacement_cap_um, protected=()):
    if certificate.get("schema") != "general_reassign_explicit_ordinary_plan_v1":
        raise ValueError("unsupported explicit ordinary plan schema")
    records = deepcopy(certificate.get("placements", {}))
    if not set(targets) <= set(records):
        raise ValueError("explicit plan is missing a reassignment target")
    if certificate.get("identity") != plan_identity(targets, records):
        raise ValueError("explicit ordinary plan identity mismatch")
    protected = set(protected)
    if protected & set(records):
        raise ValueError("explicit ordinary plan changes a protected instance")
    working = {name: dict(inst) for name, inst in topology["instances"].items()}
    dbu = int(before["dbu"])
    rows = {row["name"]: row for row in before["rows"]}
    for name, record in sorted(records.items()):
        old = before["instances"].get(name)
        current = working.get(name)
        if old is None or current is None or is_hbt(old) or is_hbt(current):
            raise ValueError("explicit plan has an invalid ordinary identity: " + name)
        expected_master = targets.get(name, old["master"])
        expected_kind = "reassignment" if name in targets else "collateral"
        if (current["master"] != expected_master or record.get("master") != expected_master
                or record.get("kind") != expected_kind
                or record.get("before_xy") != old["xy"]
                or record.get("before_orient") != old["orient"]):
            raise ValueError("explicit ordinary plan binding mismatch: " + name)
        if name not in targets and expected_master != old["master"]:
            raise ValueError("explicit collateral master changed: " + name)
        if name not in targets and record.get("orient") != old["orient"]:
            raise ValueError("explicit collateral orientation changed: " + name)
        row = rows.get(record.get("row"))
        if row is None:
            raise ValueError("explicit plan row missing: " + name)
        xy = list(record["xy"])
        orient = record["orient"]
        size = dimensions(before["masters"][expected_master], orient)
        if size is None:
            raise ValueError("explicit plan has unsupported orientation: " + name)
        distance = manhattan(old["xy"], xy) / dbu
        if displacement_cap_um is not None and distance > float(displacement_cap_um) + 1e-9:
            raise ValueError("explicit plan exceeds B displacement cap: " + name)
        current.update(xy=xy, orient=orient,
                       box=[xy[0], xy[1], xy[0] + size[0], xy[1] + size[1]],
                       status="PLACED")
    planned = {**topology, "instances": working}
    row_check = audit_rows(planned)
    if not row_check["passed"]:
        raise ValueError("explicit ordinary row audit failed: " + repr(row_check["errors"][:8]))
    # Exact same-tier overlap check before HBT work makes certificate failure
    # local and prevents the downstream repair from hiding it.
    names = sorted(name for name, inst in working.items() if not is_hbt(inst))
    changed = sorted(records)
    for name in changed:
        left = working[name]
        side = tier(left["master"], suffixes)
        for other in names:
            if other == name or (other in records and other < name):
                continue
            right = working[other]
            if tier(right["master"], suffixes) == side and rect_overlap(left["box"], right["box"]):
                raise ValueError(f"explicit plan same-tier overlap: {name}/{other}")
    collateral = {
        name: {
            "before_xy": list(before["instances"][name]["xy"]),
            "after_xy": list(working[name]["xy"]),
            "master": working[name]["master"],
            "orient": working[name]["orient"],
            "reference": "fixed_B_origin",
            "reference_displacement_um": manhattan(before["instances"][name]["xy"], working[name]["xy"]) / dbu,
        }
        for name in records if name not in targets
    }
    return {
        "instances": working,
        "placements": records,
        "ordinary_repair": collateral,
        "repair_steps": deepcopy(certificate.get("repair_steps", [])),
        "row_audit": row_check,
        "search_radius_um": None,
        "displacement_cap_um": displacement_cap_um,
        "ordinary_scope": {
            "mode": "descriptor_bound_explicit_joint_rows",
            "identity": certificate["identity"],
            "native_geometry_committed": False,
            "repacked": False,
        },
    }
