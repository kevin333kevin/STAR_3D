#!/usr/bin/env python3
"""Transactional transparent-HBT topology repair and 1 um edge legalization.

No net-name suffix grouping, ordinary-cell changes, routing, or timing claims.
The output is a *placement/ECO* database and MUST be freshly routed/extracted.
Topology is derived solely from real ITerm/BTerm membership and actual HBT pins.
Ambiguous cross-tier drivers/ports fail closed before writing the final output.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import heapq
import json
from pathlib import Path
import shlex
import subprocess
import tempfile
import time

TOOLS = Path(__file__).resolve().parent
TREE = TOOLS.parents[3]
DEFAULT_BINARY = TREE / "openroad-src/checkpoint-build-feature/src/openroad"
DEFAULT_IMAGE = "open3dbench/lol-refiner:8396d086-aesfix3"
TIERS = {"bottom", "upper"}


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def file_hash(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def tier(master):
    return "bottom" if master.endswith("_bottom") else "upper" if master.endswith("_upper") else None


def is_hbt(inst):
    return "hbt" in inst["master"].lower()


def endpoint_id(pin):
    return (pin["kind"], pin["io"], pin["name"], pin.get("pin", ""))


def parse_inventory(text):
    if "NORMALIZE_BEGIN\n" not in text or "NORMALIZE_END" not in text:
        raise RuntimeError("Incomplete OpenDB inventory: " + text[-2000:])
    data = {"instances": {}, "hbt_pins": defaultdict(dict), "nets": {},
            "port_shapes": defaultdict(list), "masters": {}, "rows": []}
    unhex = lambda s: bytes.fromhex(s).decode("utf-8")
    for line in text.split("NORMALIZE_BEGIN\n", 1)[1].split("NORMALIZE_END", 1)[0].splitlines():
        f = line.split("\t")
        if f[0] == "M":
            data["dbu"], *data["core"] = map(int, f[1:])
        elif f[0] == "D":
            data["masters"][unhex(f[1])] = {"width": int(f[2]), "height": int(f[3]), "pins": {}}
        elif f[0] == "E":
            data["masters"][unhex(f[1])]["pins"][unhex(f[2])] = f[3]
        elif f[0] == "I":
            data["instances"][unhex(f[1])] = {"master": unhex(f[2]), "type": f[3],
                "box": list(map(int, f[4:8])), "xy": list(map(int, f[8:10])),
                "orient": f[10], "status": f[11], "module": unhex(f[12]),
                "dont_touch": f[13] in ("1", "true") if len(f) > 13 else False}
        elif f[0] == "H":
            data["hbt_pins"][unhex(f[1])][unhex(f[2])] = {"io": f[3], "net": unhex(f[4])}
        elif f[0] == "R":
            data["rows"].append(list(map(int, f[2:])))
        elif f[0] == "L":
            data["port_shapes"][unhex(f[1])].append({"layer": unhex(f[2]), "routing_level": int(f[3]), "box": list(map(int, f[4:8]))})
        elif f[0] == "N":
            current = unhex(f[1])
            data["nets"][current] = {"sigtype": f[2], "pins": []}
        elif f[0] == "P":
            p = {"kind": f[1], "io": f[2], "name": unhex(f[3])}
            if f[1] == "I": p["pin"] = unhex(f[4])
            data["nets"][current]["pins"].append(p)
    return data


def components(data):
    parent = {n: n for n in data["nets"]}
    def find(n):
        while parent[n] != n:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n
    def union(a, b):
        a, b = find(a), find(b)
        if a != b: parent[max(a, b)] = min(a, b)
    for name, pins in data["hbt_pins"].items():
        ns = [p["net"] for p in pins.values() if p["net"]]
        if any(n not in parent for n in ns):
            raise ValueError(f"HBT {name} touches power/ground or absent net; unsupported")
        for n in ns[1:]: union(ns[0], n)
    groups = defaultdict(lambda: {"nets": [], "hbts": [], "endpoints": []})
    for name, net in data["nets"].items():
        g = groups[find(name)]
        g["nets"].append(name)
        for pin in net["pins"]:
            if pin["kind"] == "I" and is_hbt(data["instances"][pin["name"]]): continue
            g["endpoints"].append({**pin, "net": name})
    orphan = []
    for name, pins in data["hbt_pins"].items():
        ns = [p["net"] for p in pins.values() if p["net"]]
        if ns: groups[find(ns[0])]["hbts"].append(name)
        else: orphan.append(name)
    return dict(groups), orphan


def logical_fingerprint(data):
    groups, _ = components(data)
    return digest(sorted(digest(sorted(endpoint_id(p) for p in g["endpoints"]))
                         for g in groups.values() if g["endpoints"]))


def ordinary_fingerprint(data):
    return digest({n: v for n, v in data["instances"].items() if not is_hbt(v)})


def intersects(a, b, spacing=0):
    return a[0] < b[2] + spacing and b[0] < a[2] + spacing and a[1] < b[3] + spacing and b[1] < a[3] + spacing


def rectangle_pairs(boxes, spacing=0):
    active, result = [], []
    for name in sorted(boxes, key=lambda n: (boxes[n][0], n)):
        box = boxes[name]
        active = [n for n in active if boxes[n][2] + spacing > box[0]]
        for other in active:
            if intersects(box, boxes[other], spacing): result.append(tuple(sorted((name, other))))
        active.append(name)
    return sorted(result)


def within(box, core):
    return core[0] <= box[0] and core[1] <= box[1] and box[2] <= core[2] and box[3] <= core[3]


def resolve_ports(data, groups, explicit, layer_tiers):
    """Accept physical layer evidence, explicit facts, or unambiguous old segment.

    An existing pure-tier segment is a *reported inference*, never a net-name
    convention. HBT BOT/TOP pin side wins over ordinary cells potentially resized
    to the wrong tier. Conflicting physical/explicit evidence always fails.
    """
    results, errors = {}, []
    side_by_net = defaultdict(set)
    for pins in data["hbt_pins"].values():
        for side, p in pins.items():
            if side in ("BOT", "TOP") and p["net"]:
                side_by_net[p["net"]].add("bottom" if side == "BOT" else "upper")
    for g in groups.values():
        for p in g["endpoints"]:
            if p["kind"] != "B": continue
            name, net_name = p["name"], p["net"]
            physical = {layer_tiers[s["layer"]] for s in data["port_shapes"].get(name, []) if s["layer"] in layer_tiers}
            if len(physical) > 1:
                errors.append(f"Port {name}: shapes map to both tiers")
                continue
            declared = explicit.get(name)
            if declared and physical and declared not in physical:
                errors.append(f"Port {name}: explicit tier disagrees with physical layer")
                continue
            if declared:
                results[name] = {"tier": declared, "evidence": "explicit_port_tier_map", "shapes": data["port_shapes"].get(name, [])}
            elif physical:
                results[name] = {"tier": next(iter(physical)), "evidence": "explicit_layer_map_and_ODB_BPin_shapes", "shapes": data["port_shapes"][name]}
            elif len(side_by_net[net_name]) == 1:
                results[name] = {"tier": next(iter(side_by_net[net_name])), "evidence": "existing_HBT_pin_side", "net": net_name}
            elif not side_by_net[net_name]:
                ts = {tier(data["instances"][q["name"]]["master"]) for q in data["nets"][net_name]["pins"]
                      if q["kind"] == "I" and not is_hbt(data["instances"][q["name"]])}
                if len(ts) == 1 and None not in ts:
                    results[name] = {"tier": next(iter(ts)), "evidence": "existing_pure_tier_physical_segment", "net": net_name}
    return results, errors


def classify(data, g, port_tiers, exempt_nets):
    explicit_exempt = sorted(set(g["nets"]) & exempt_nets)
    clock_sigtype = any(data["nets"][n]["sigtype"] == "CLOCK" for n in g["nets"])
    if explicit_exempt or clock_sigtype:
        return {"exempt": True, "reason": "explicit_public_clock_allowlist" if explicit_exempt else "CLOCK_sigtype",
                "matched_nets": explicit_exempt, "endpoints": g["endpoints"]}
    eps, drivers, errors = [], [], []
    for p in g["endpoints"]:
        t = tier(data["instances"][p["name"]]["master"]) if p["kind"] == "I" else port_tiers.get(p["name"], {}).get("tier")
        q = {**p, "tier": t}
        eps.append(q)
        if not t: errors.append("unknown endpoint tier: " + "/".join(endpoint_id(p)[2:]))
        if p["io"] == "INOUT": errors.append("bidirectional endpoint: " + p["name"])
        if (p["kind"] == "I" and p["io"] in ("OUTPUT", "INOUT")) or (p["kind"] == "B" and p["io"] in ("INPUT", "INOUT")):
            drivers.append(q)
    ts = {p["tier"] for p in eps if p["tier"]}
    # Same-tier no-HBT components are left untouched. They do not need a guessed
    # port tier/driver to repair physical tier boundaries that do not exist.
    requires = bool(g["hbts"]) or len(ts) > 1 or len(drivers) > 1 or any(
        (p["kind"] == "I" and not p["tier"]) or p["io"] == "INOUT" for p in eps)
    if not requires:
        return {"exempt": False, "untouched_same_tier": True, "endpoints": eps,
                "tiers": sorted(ts), "unresolved_preserved": errors}
    if len(drivers) != 1:
        errors.append(f"expected exactly one real driver, found {len(drivers)}")
    return {"exempt": False, "untouched_same_tier": False, "endpoints": eps,
            "tiers": sorted(ts), "drivers": drivers, "errors": errors}


def audit(data, port_tiers, exempt_nets, spacing, quantum=1):
    groups, orphan = components(data)
    errors, exceptions, unresolved = [], [], []
    for key, g in groups.items():
        c = classify(data, g, port_tiers, exempt_nets)
        if c["exempt"]:
            exceptions.append({"component": key, "nets": g["nets"], "reason": c["reason"], "hbt_count": len(g["hbts"]), "endpoint_count": len(g["endpoints"])})
            continue
        unresolved.extend({"component": key, "detail": e} for e in c.get("unresolved_preserved", []))
        errors.extend({"component": key, "detail": e} for e in c.get("errors", []))
        if c.get("untouched_same_tier"): continue
        ts = set(c["tiers"])
        if ts == TIERS and len(g["hbts"]) != 1:
            errors.append({"component": key, "detail": "cross-tier component must contain exactly one HBT", "count": len(g["hbts"])})
        if len(ts) < 2 and g["hbts"]:
            errors.append({"component": key, "detail": "redundant HBT in single-tier component", "hbts": g["hbts"]})
        by_net = defaultdict(set)
        for p in c["endpoints"]:
            if p["tier"]: by_net[p["net"]].add(p["tier"])
        for n, tiers in by_net.items():
            if len(tiers) > 1: errors.append({"component": key, "net": n, "detail": "direct_cross_tier_physical_net"})
        for h in g["hbts"]:
            pins, inst = data["hbt_pins"][h], data["instances"][h]
            expected = {"BOT": "INPUT", "TOP": "OUTPUT"} if inst["master"] == "HBT_BOTIN" else {"BOT": "OUTPUT", "TOP": "INPUT"}
            for side, t in (("BOT", "bottom"), ("TOP", "upper")):
                p = pins.get(side, {})
                if not p.get("net") or p.get("io") != expected[side]:
                    errors.append({"component": key, "hbt": h, "detail": "unconnected_or_wrong_direction_" + side})
                elif by_net[p["net"]] - {t}:
                    errors.append({"component": key, "hbt": h, "detail": "wrong_tier_on_" + side})
            if len(c.get("drivers", [])) == 1 and c["drivers"][0]["tier"]:
                expected_master = "HBT_BOTIN" if c["drivers"][0]["tier"] == "bottom" else "HBT_TOPIN"
                if inst["master"] != expected_master:
                    errors.append({"component": key, "hbt": h, "detail": "wrong_HBT_driver_direction"})
    errors.extend({"hbt": h, "detail": "orphan_HBT"} for h in orphan)
    boxes = {n: v["box"] for n, v in data["instances"].items() if is_hbt(v)}
    pairs = rectangle_pairs(boxes, spacing)
    base_owners = defaultdict(set)
    for key, g in groups.items():
        for n in g["nets"]: base_owners[logical_base(n)].add(key)
    base_collisions = {base: sorted(owners) for base, owners in base_owners.items() if len(owners) > 1}
    quantization_bad = [n for n, v in data["instances"].items() if is_hbt(v) and
                        (v["xy"][0] % quantum or v["xy"][1] % quantum)]
    return {"instance_count": len(data["instances"]), "hbt_count": len(boxes),
            "logical_connectivity_sha256": logical_fingerprint(data),
            "ordinary_instances_sha256": ordinary_fingerprint(data),
            "topology_errors": errors, "topology_error_count": len(errors),
            "clock_exceptions": exceptions, "unresolved_untouched_same_tier": unresolved,
            "refiner_logical_base_collisions": base_collisions,
            "hbt_coordinate_quantum_dbu": quantum, "hbt_coordinate_origin_dbu": [0, 0],
            "hbt_coordinate_quantization_violations": quantization_bad,
            "hbt_coordinate_quantization_violation_count": len(quantization_bad),
            "hbt_spacing_pairs": pairs, "hbt_spacing_pair_count": len(pairs),
            "hbt_out_of_core": [n for n, box in boxes.items() if not within(box, data["core"])],
            "hbt_overlap_pair_count": len(rectangle_pairs(boxes))}


def unique_name(base, names):
    name, i = base, 0
    while name in names:
        i += 1
        name = f"{base}_{i}"
    names.add(name)
    return name


def logical_base(name):
    """Compatibility spelling only; NEVER used to infer actual connectivity."""
    return name[:-4] if name.endswith(("_BOT", "_TOP")) else name


def plan_topology(data, port_tiers, exempt_nets):
    groups, orphans = components(data)
    inst_names, net_names = set(data["instances"]), set(data["nets"])
    base_owners = defaultdict(set)
    for key, g in groups.items():
        for n in g["nets"]: base_owners[logical_base(n)].add(key)
    reserved_bases = set(base_owners)
    plan, errors = [], []
    for key, g in groups.items():
        c = classify(data, g, port_tiers, exempt_nets)
        if c["exempt"]: continue
        collision_bases = {logical_base(n) for n in g["nets"] if len(base_owners[logical_base(n)]) > 1}
        if not g["endpoints"] and not g["hbts"] and collision_bases:
            # Archived ECOs leave empty obsolete *_BOT/*_TOP nets. Delete only
            # confirmed endpoint-free aliases that collide with another group.
            plan.append({"component": key, "reason": "remove_empty_colliding_alias",
                         "old_hbts": [], "remove_hbts": [], "old_nets": g["nets"],
                         "target_nets": {}, "reconnect": [], "remove_nets": g["nets"], "add_nets": [], "hbt": None})
            continue
        if c.get("untouched_same_tier"):
            nonempty_collision = any(len({owner for owner in base_owners[base]
                                          if groups[owner]["endpoints"] or groups[owner]["hbts"]}) > 1 for base in collision_bases)
            if nonempty_collision:
                # Do NOT union electrically separate nets merely because their
                # suffixes match. Rename this untouched group independently.
                if len(g["nets"]) != 1: raise AssertionError("Unbridged component has multiple physical nets")
                old_net = g["nets"][0]
                new_net = unique_name("NORM3D_" + digest(sorted(endpoint_id(p) for p in g["endpoints"]))[:16], reserved_bases)
                net_names.add(new_net)
                plan.append({"component": key, "reason": "disambiguate_disconnected_refiner_alias",
                             "old_hbts": [], "remove_hbts": [], "old_nets": [old_net],
                             "target_nets": {"unchanged_tier": new_net}, "sigtype": data["nets"][old_net]["sigtype"],
                             "reconnect": [{**p, "target_net": new_net} for p in g["endpoints"]],
                             "remove_nets": [old_net], "add_nets": [new_net], "hbt": None})
            continue
        if c["errors"]:
            errors.append({"component": key, "errors": c["errors"], "nets": g["nets"], "hbts": g["hbts"]})
            continue
        ts = set(c["tiers"])
        if not ts:
            errors.append({"component": key, "errors": ["HBT component has no real endpoints"]})
            continue
        driver = c["drivers"][0]
        preferred = driver["tier"]
        # Preserve valid conventional spellings where possible. The refiner
        # still groups *_BOT/*_TOP by base, so newly repaired components must
        # have a unique shared base even though THIS tool uses actual pins.
        old_bases = {logical_base(n) for n in g["nets"]}
        preferred_base = logical_base(driver["net"])
        if len(old_bases) == 1 and base_owners[preferred_base] == {key}:
            base = preferred_base
        else:
            base = unique_name("NORM3D_" + digest(sorted(endpoint_id(p) for p in g["endpoints"]))[:16], reserved_bases)
        targets = {t: base + ("_BOT" if t == "bottom" else "_TOP") for t in ts} if ts == TIERS else {preferred: base}
        if any(n in net_names and n not in g["nets"] for n in targets.values()):
            base = unique_name("NORM3D_" + digest(sorted(endpoint_id(p) for p in g["endpoints"]))[:16], reserved_bases)
            targets = {t: base + ("_BOT" if t == "bottom" else "_TOP") for t in ts} if ts == TIERS else {preferred: base}
        net_names.update(targets.values())
        hbt = None
        if ts == TIERS:
            master = "HBT_BOTIN" if preferred == "bottom" else "HBT_TOPIN"
            name = min(g["hbts"], key=lambda n: (data["instances"][n]["master"] != master, n)) if g["hbts"] else unique_name("HBT_NORM3D_" + digest(sorted(endpoint_id(p) for p in g["endpoints"]))[:16], inst_names)
            if name in data["instances"]:
                xy = data["instances"][name]["xy"]
            else:
                points = []
                for p in c["endpoints"]:
                    if p["kind"] == "I":
                        b = data["instances"][p["name"]]["box"]
                        points.append(((b[0] + b[2]) // 2, (b[1] + b[3]) // 2))
                    else:
                        for s in data["port_shapes"].get(p["name"], []):
                            b = s["box"]
                            points.append(((b[0] + b[2]) // 2, (b[1] + b[3]) // 2))
                if not points: raise ValueError("No physical anchor for new HBT " + name)
                width, height = data["masters"][master]["width"], data["masters"][master]["height"]
                xy = [sorted(p[0] for p in points)[len(points) // 2] - width // 2,
                      sorted(p[1] for p in points)[len(points) // 2] - height // 2]
            hbt = {"name": name, "master": master, "xy": xy, "new": name not in data["instances"]}
        reconnect = [{**p, "target_net": targets[p["tier"]]} for p in c["endpoints"] if p["net"] != targets[p["tier"]]]
        remove_hbts = [n for n in g["hbts"] if not hbt or n != hbt["name"]]
        remove_nets = sorted(set(g["nets"]) - set(targets.values()))
        add_nets = [n for n in targets.values() if n not in data["nets"]]
        changed_hbt = hbt and (hbt["new"] or data["instances"][hbt["name"]]["master"] != hbt["master"] or
                      any(data["hbt_pins"][hbt["name"]].get(side, {}).get("net") != targets[t]
                          for side, t in (("BOT", "bottom"), ("TOP", "upper"))))
        if reconnect or remove_hbts or remove_nets or add_nets or changed_hbt:
            plan.append({"component": key, "old_nets": g["nets"], "old_hbts": g["hbts"],
                         "endpoint_count": len(g["endpoints"]), "target_nets": targets,
                         "sigtype": data["nets"][driver["net"]]["sigtype"], "hbt": hbt,
                         "reconnect": reconnect, "remove_hbts": remove_hbts,
                         "remove_nets": remove_nets, "add_nets": add_nets})
    if errors: raise ValueError(json.dumps({"unsafe_components": errors}, ensure_ascii=False))
    if orphans: plan.append({"component": "__orphan_hbts__", "old_hbts": orphans, "remove_hbts": orphans,
                             "old_nets": [], "target_nets": {}, "reconnect": [], "remove_nets": [], "add_nets": [], "hbt": None})
    return plan


def small_vertex_cover(edges):
    """Exact per-component cover <= 22 vertices; pruned greedy cover otherwise."""
    if not edges: return set()
    adjacency = defaultdict(set)
    for a, b in edges: adjacency[a].add(b); adjacency[b].add(a)
    remaining, result = set(adjacency), set()
    while remaining:
        queue, nodes = [min(remaining)], set()
        while queue:
            n = queue.pop()
            if n in nodes: continue
            nodes.add(n)
            queue.extend(adjacency[n] - nodes)
        remaining -= nodes
        es = {tuple(sorted((a, b))) for a in nodes for b in adjacency[a]}
        greedy, pending = set(), set(es)
        while pending:
            count = Counter(n for e in pending for n in e)
            pick = max(count, key=lambda n: (count[n], n))
            greedy.add(pick)
            pending = {e for e in pending if pick not in e}
        best = greedy
        if len(nodes) <= 22:
            def branch(left, chosen):
                nonlocal best
                if len(chosen) >= len(best): return
                if not left: best = chosen; return
                count = Counter(n for e in left for n in e)
                a, b = max(left, key=lambda e: count[e[0]] + count[e[1]])
                for n in sorted((a, b), key=lambda n: -count[n]):
                    branch({e for e in left if n not in e}, chosen | {n})
            branch(es, set())
        result.update(best)
    return result


class SpatialBoxes:
    def __init__(self, bucket_size):
        self.size, self.buckets, self.boxes = bucket_size, defaultdict(set), {}
    def keys(self, box):
        return ((x, y) for x in range(box[0] // self.size, box[2] // self.size + 1)
                for y in range(box[1] // self.size, box[3] // self.size + 1))
    def add(self, name, box):
        self.boxes[name] = box
        for k in self.keys(box): self.buckets[k].add(name)
    def collisions(self, box, spacing):
        expanded = [box[0] - spacing, box[1] - spacing, box[2] + spacing, box[3] + spacing]
        candidates = set()
        for k in self.keys(expanded): candidates.update(self.buckets.get(k, ()))
        return [self.boxes[n] for n in sorted(candidates) if intersects(box, self.boxes[n], spacing)]


def nearest_legal(origin, width, height, core, spacing, index, quantum=1, offset=(0, 0)):
    """Keepout-boundary search with explicit coordinate precision, not pitch."""
    xlo, ylo, xhi, yhi = core[0], core[1], core[2] - width, core[3] - height
    # Quantize absolute dbInst::getLocation(), matching DPL's checker. offset
    # is the location-minus-bbox-origin difference (normally zero in OpenDB).
    xlo = -(-(xlo + offset[0]) // quantum) * quantum - offset[0]
    ylo = -(-(ylo + offset[1]) // quantum) * quantum - offset[1]
    xhi = (xhi + offset[0]) // quantum * quantum - offset[0]
    yhi = (yhi + offset[1]) // quantum * quantum - offset[1]
    if xlo > xhi or ylo > yhi: raise ValueError("HBT master larger than core")
    seen, heap = set(), []
    def add(x, y):
        floor_x = (x + offset[0]) // quantum * quantum - offset[0]
        floor_y = (y + offset[1]) // quantum * quantum - offset[1]
        for qx in {max(xlo, min(xhi, floor_x)), max(xlo, min(xhi, floor_x + quantum))}:
            for qy in {max(ylo, min(yhi, floor_y)), max(ylo, min(yhi, floor_y + quantum))}:
                if (qx, qy) in seen: continue
                seen.add((qx, qy))
                heapq.heappush(heap, (abs(qx - origin[0]) + abs(qy - origin[1]), qx, qy))
    add(*origin)
    while heap:
        _, x, y = heapq.heappop(heap)
        collisions = index.collisions([x, y, x + width, y + height], spacing)
        if not collisions: return [x, y]
        for b in collisions:
            add(b[0] - width - spacing, y)
            add(b[2] + spacing, y)
            add(x, b[1] - height - spacing)
            add(x, b[3] + spacing)
        if len(seen) > 500000:
            raise ValueError("HBT local exclusion-boundary search exhausted 500000 states; no output committed")
    raise ValueError("No legal HBT site found inside core")


def plan_geometry(data, topology, spacing, quantum=1):
    boxes = {n: list(v["box"]) for n, v in data["instances"].items() if is_hbt(v)}
    anchor = {n: list(v["xy"]) for n, v in data["instances"].items() if is_hbt(v)}
    fresh = set()
    for op in topology:
        for n in op["remove_hbts"]: boxes.pop(n, None); anchor.pop(n, None)
        h = op["hbt"]
        if h and h["new"]:
            m, x, y = data["masters"][h["master"]], *h["xy"]
            boxes[h["name"]] = [x, y, x + m["width"], y + m["height"]]
            anchor[h["name"]] = list(h["xy"])
            fresh.add(h["name"])
    initial_pairs = rectangle_pairs(boxes, spacing)
    outside = {n for n, b in boxes.items() if not within(b, data["core"])}
    unquantized = {n for n, xy in anchor.items() if xy[0] % quantum or xy[1] % quantum}
    forced_move = fresh | outside | unquantized
    old_conflicts = [e for e in initial_pairs if not set(e) & forced_move]
    movable = forced_move | small_vertex_cover(old_conflicts)
    index = SpatialBoxes(max(data["dbu"], 2 * spacing + data["dbu"]))
    for n, b in boxes.items():
        if n not in movable: index.add(n, b)
    moves = []
    for n in sorted(movable, key=lambda n: (n in fresh, n)):
        b = boxes[n]
        w, h = b[2] - b[0], b[3] - b[1]
        # Search in bbox-origin coordinates; preserve non-R0 location offsets.
        xy = nearest_legal(b[:2], w, h, data["core"], spacing, index, quantum,
                           (anchor[n][0] - b[0], anchor[n][1] - b[1]))
        new_box = [xy[0], xy[1], xy[0] + w, xy[1] + h]
        location = [anchor[n][0] + xy[0] - b[0], anchor[n][1] + xy[1] - b[1]]
        if location != anchor[n]: moves.append({"name": n, "before_xy": anchor[n], "after_xy": location,
                                                "l1_dbu": sum(abs(a - b) for a, b in zip(location, anchor[n])), "new_hbt": n in fresh})
        boxes[n] = new_box
        index.add(n, new_box)
    if rectangle_pairs(boxes, spacing) or any(not within(b, data["core"]) for b in boxes.values()):
        raise AssertionError("Internal HBT legalization validation failed")
    return {"moves": moves, "initial_pairs_after_topology_count": len(initial_pairs),
            "existing_conflict_cover_size": len(movable - forced_move), "new_hbt_count": len(fresh),
            "previously_out_of_core": sorted(outside), "final_boxes": boxes,
            "previously_off_coordinate_quantum": sorted(unquantized), "coordinate_quantum_dbu": quantum,
            "coordinate_origin_dbu": [0, 0],
            "method": "minimum vertex cover for conflict components <=22 vertices, greedy otherwise; exclusion-boundary search with explicit coordinate precision, not a manufacturing pitch"}


def tcl_string(s):
    return "[unhex " + s.encode("utf-8").hex() + "]" if s else "{}"


def render_plan(data, topology, geometry):
    lines = ["# Generated HBT-only transaction; names safely hex-decoded.", "set b [ord::get_db_block]", "set db [ord::get_db]"]
    # Destroy stale detailed wires for ALL nets: this output is a placement ECO,
    # not a geometrically repaired routed result. Fresh routing is mandatory.
    lines.extend(["foreach net [$b getNets] {", "  if {[$net getSigType] in {POWER GROUND}} {continue}",
                  "  $net destroyParasitics",
                  "  set wire [$net getWire]", "  if {$wire ne \"NULL\"} {odb::dbWire_destroy $wire}", "}"])
    for op in topology:
        for n in op["add_nets"]:
            lines.append(f"set n [odb::dbNet_create $b {tcl_string(n)}]")
            lines.append(f"$n setSigType {op['sigtype']}")
        for n in op["remove_hbts"]:
            lines.append(f"[get_inst {tcl_string(n)}] setDoNotTouch false")
            lines.append(f"odb::dbInst_destroy [get_inst {tcl_string(n)}]")
        h = op["hbt"]
        if h:
            if h["new"]:
                lines.append(f"set h [odb::dbInst_create $b [$db findMaster {h['master']}] {tcl_string(h['name'])}]")
                lines.append(f"$h setLocation {h['xy'][0]} {h['xy'][1]}")
                lines.append("$h setPlacementStatus PLACED")
            else:
                lines.append(f"set h [get_inst {tcl_string(h['name'])}]")
                lines.append("$h setDoNotTouch false")
                if data["instances"][h["name"]]["master"] != h["master"]:
                    # This is intentionally an OpenDB-only transport without
                    # Liberty. dbSta's swapMaster callback dereferences Liberty
                    # cells in some archived builds. Recreate ONLY this HBT,
                    # preserving its name/orientation/location/status instead.
                    old = data["instances"][h["name"]]
                    lines.append("odb::dbInst_destroy $h")
                    lines.append(f"set h [odb::dbInst_create $b [$db findMaster {h['master']}] {tcl_string(h['name'])}]")
                    if old["module"]:
                        lines.append(f"set module [$b findModule {tcl_string(old['module'])}]")
                        lines.append('if {$module eq "NULL"} {error "Original HBT module no longer exists"}')
                        lines.append("$module addInst $h")
                    lines.append(f"$h setOrient {old['orient']}")
                    lines.append(f"$h setLocation {old['xy'][0]} {old['xy'][1]}")
                    lines.append(f"$h setPlacementStatus {old['status']}")
            for side, t in (("BOT", "bottom"), ("TOP", "upper")):
                lines.append(f"[$h findITerm {side}] connect [get_net {tcl_string(op['target_nets'][t])}]")
            if not h["new"] and data["instances"][h["name"]].get("dont_touch"):
                lines.append("$h setDoNotTouch true")
        for p in op["reconnect"]:
            if p["kind"] == "I":
                term = f"[[get_inst {tcl_string(p['name'])}] findITerm {tcl_string(p['pin'])}]"
            else:
                term = f"[$b findBTerm {tcl_string(p['name'])}]"
            lines.append(f"{term} connect [get_net {tcl_string(p['target_net'])}]")
        for n in op["remove_nets"]:
            lines.append(f"set n [get_net {tcl_string(n)}]")
            lines.append('if {[llength [$n getITerms]] || [llength [$n getBTerms]]} {error "Refusing to delete nonempty old net"}')
            lines.append("odb::dbNet_destroy $n")
    for m in geometry["moves"]:
        lines.append(f"[get_inst {tcl_string(m['name'])}] setDoNotTouch false")
        if not m["new_hbt"]:
            lines.append(f"[get_inst {tcl_string(m['name'])}] setPlacementStatus PLACED")
        lines.append(f"[get_inst {tcl_string(m['name'])}] setLocation {m['after_xy'][0]} {m['after_xy'][1]}")
        if not m["new_hbt"]:
            lines.append(f"[get_inst {tcl_string(m['name'])}] setPlacementStatus {data['instances'][m['name']]['status']}")
        if not m["new_hbt"] and data["instances"][m["name"]].get("dont_touch"):
            lines.append(f"[get_inst {tcl_string(m['name'])}] setDoNotTouch true")
    return "\n".join(lines) + "\n"


def run_openroad(args, input_path, workspace, action):
    binary = Path(args.binary).resolve()
    if not binary.is_relative_to(TREE): raise ValueError("--binary must be inside OpenROAD-3D-test tree")
    env = {"NORMALIZE_INPUT": "/normalizer-input/" + input_path.name,
           "NORMALIZE_ACTION": "dump" if action == "verify" else action, "NORMALIZE_PLAN": "/normalizer-output/apply.tcl",
           "NORMALIZE_OUTPUT": "/normalizer-output/result.odb"}
    docker = ["docker", "run", "--rm", "--entrypoint", "/bin/bash",
              "-v", f"{TREE}:/work:ro", "-v", f"{input_path.parent}:/normalizer-input:ro",
              "-v", f"{workspace}:/normalizer-output:rw"]
    for k, v in env.items(): docker += ["-e", f"{k}={v}"]
    command = ["/work/" + str(binary.relative_to(TREE)), "-no_init", "-no_splash", "-exit",
               "/work/" + str((TOOLS / "normalize_hbts.tcl").relative_to(TREE))]
    docker += [args.image, "-lc", shlex.join(command)]
    result = subprocess.run(["sg", "docker", "-c", shlex.join(docker)], capture_output=True, text=True, timeout=args.timeout)
    (workspace / (action + ".log")).write_text(result.stdout + result.stderr)
    if result.returncode: raise RuntimeError(f"OpenROAD {action} failed ({result.returncode}): " + (result.stdout + result.stderr)[-4000:])
    return parse_inventory(result.stdout)


def finish_report(args, report, workspace, start):
    report["elapsed_seconds"] = time.time() - start
    report_tmp = workspace / "report.json"
    report_tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    if args.report.exists(): raise FileExistsError("Report appeared during transaction")
    report_tmp.rename(args.report)
    print(json.dumps({k: report.get(k) for k in ("status", "input_odb", "output_odb", "topology_changed_components", "hbt_added", "hbt_removed", "error")}, ensure_ascii=False), flush=True)
    return 0 if report["status"] in ("passed", "checked", "dry_run_planned") else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", required=True, type=Path)
    ap.add_argument("--output", type=Path, help="Required unless --check-only; never overwrites an existing file")
    ap.add_argument("--report", required=True, type=Path)
    ap.add_argument("--port-tier-map", type=Path, help="JSON object mapping exact BTerm name to bottom/upper")
    ap.add_argument("--layer-tier-map", type=Path, help="JSON object mapping exact physical port layer name to bottom/upper")
    ap.add_argument("--public-clock-net", action="append", default=[], help="Exact, explicitly authorized ideal/public clock net; repeatable")
    ap.add_argument("--spacing-um", type=float, default=1.0)
    ap.add_argument("--coordinate-quantum-um", type=float, default=0.01,
                    help="Converted-input coordinate precision, not manufacturing pitch; default 0.01 um matches DPL, 0 permits any integer DBU")
    ap.add_argument("--binary", type=Path, default=DEFAULT_BINARY)
    ap.add_argument("--image", default=DEFAULT_IMAGE)
    ap.add_argument("--timeout", type=int, default=600)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Save audited plan/report, without applying or creating output ODB")
    mode.add_argument("--check-only", action="store_true", help="Read-only hard gate; write report and fail on any topology/spacing error")
    args = ap.parse_args(argv)
    args.input, args.report = args.input.resolve(), args.report.resolve()
    args.output = args.output.resolve() if args.output else None
    if not args.input.is_file(): ap.error("input ODB does not exist")
    if args.output is None and not args.check_only: ap.error("--output required unless --check-only")
    if args.input == args.output or (args.output and args.output.exists()) or args.report.exists(): ap.error("Refusing input overwrite or any existing output/report")
    if args.spacing_um < 1.0: ap.error("spacing below the benchmark 1 um requirement is not allowed")
    if args.coordinate_quantum_um < 0: ap.error("coordinate quantum cannot be negative")
    output_parent = args.output.parent if args.output else args.report.parent
    output_parent.mkdir(parents=True, exist_ok=True)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    workspace = Path(tempfile.mkdtemp(prefix="hbt-normalize-", dir=output_parent))
    start = time.time()
    report = {"status": "in_progress", "input_odb": str(args.input), "output_odb": str(args.output) if args.output else None,
              "workspace": str(workspace), "input_sha256": file_hash(args.input),
              "binary": str(args.binary.resolve()), "binary_sha256": file_hash(args.binary),
              "image": args.image, "script_sha256": file_hash(__file__),
              "transport_script_sha256": file_hash(TOOLS / "normalize_hbts.tcl"),
              "contract": "HBT-transparent endpoint groups and every ordinary instance preserved; output requires fresh routing and extraction",
              "public_clock_net_allowlist": args.public_clock_net, "dry_run": args.dry_run, "check_only": args.check_only}
    try:
        before = run_openroad(args, args.input, workspace, "dump")
        spacing = round(args.spacing_um * before["dbu"])
        quantum = max(1, before["dbu"] // 100) if args.coordinate_quantum_um == 0.01 else max(1, round(args.coordinate_quantum_um * before["dbu"]))
        report.update({"dbu_per_micron": before["dbu"], "core_dbu": before["core"], "spacing_dbu": spacing,
                       "coordinate_quantum_dbu": quantum, "coordinate_origin_dbu": [0, 0],
                       "coordinate_quantum_policy": "explicit converted-input precision; distinct from 1 um edge spacing or manufacturing pitch",
                       "coordinate_quantum_um_requested": args.coordinate_quantum_um})
        for name, expected in (("HBT_BOTIN", {"BOT": "INPUT", "TOP": "OUTPUT"}), ("HBT_TOPIN", {"BOT": "OUTPUT", "TOP": "INPUT"})):
            m = before["masters"].get(name)
            if not m or m["width"] != before["dbu"] or m["height"] != before["dbu"] or m["pins"] != expected:
                raise ValueError("Expected supported 1x1 um BOT/TOP HBT master contract: " + name)
        unknown_hbts = {n: v["master"] for n, v in before["instances"].items()
                        if is_hbt(v) and v["master"] not in ("HBT_BOTIN", "HBT_TOPIN")}
        if unknown_hbts: raise ValueError("Unsupported HBT masters: " + repr(unknown_hbts))
        explicit = json.loads(args.port_tier_map.read_text()) if args.port_tier_map else {}
        layers = json.loads(args.layer_tier_map.read_text()) if args.layer_tier_map else {}
        if any(t not in TIERS for t in list(explicit.values()) + list(layers.values())): raise ValueError("Tier-map values must be bottom/upper")
        groups, _ = components(before)
        ports, port_errors = resolve_ports(before, groups, explicit, layers)
        report["port_tier_evidence"] = ports
        report["unresolved_ports"] = sorted({p["name"] for g in groups.values() for p in g["endpoints"] if p["kind"] == "B"} - set(ports))
        report["before"] = audit(before, ports, set(args.public_clock_net), spacing, quantum)
        if port_errors: raise ValueError(json.dumps({"port_errors": port_errors}, ensure_ascii=False))
        if args.check_only:
            checked = report["before"]
            report["checks"] = {"topology_errors_zero": checked["topology_error_count"] == 0,
                                "hbt_spacing_pairs_zero": checked["hbt_spacing_pair_count"] == 0,
                                "hbt_coordinate_quantization_zero": checked["hbt_coordinate_quantization_violation_count"] == 0,
                                "hbt_inside_core": not checked["hbt_out_of_core"],
                                "refiner_logical_bases_unambiguous": not checked["refiner_logical_base_collisions"],
                                "input_file_unchanged": file_hash(args.input) == report["input_sha256"]}
            if not all(report["checks"].values()): raise AssertionError("Read-only gate failed: " + repr(report["checks"]))
            report["status"] = "checked"
            return finish_report(args, report, workspace, start)
        topology = plan_topology(before, ports, set(args.public_clock_net))
        geometry = plan_geometry(before, topology, spacing, quantum)
        report["topology_plan"] = topology
        report["geometry_plan"] = {k: v for k, v in geometry.items() if k != "final_boxes"}
        report["topology_changed_components"] = len(topology)
        report["ordinary_reconnected_endpoints"] = sum(len(o["reconnect"]) for o in topology)
        report["hbt_added"] = sum(bool(o["hbt"] and o["hbt"]["new"]) for o in topology)
        report["hbt_removed"] = sum(len(o["remove_hbts"]) for o in topology)
        report["hbt_direction_changes"] = sum(bool(o["hbt"] and not o["hbt"]["new"] and
            before["instances"][o["hbt"]["name"]]["master"] != o["hbt"]["master"]) for o in topology)
        report["empty_aliases_removed"] = sum(len(o["remove_nets"]) for o in topology if o.get("reason") == "remove_empty_colliding_alias")
        report["disconnected_alias_components_renamed"] = sum(o.get("reason") == "disambiguate_disconnected_refiner_alias" for o in topology)
        report["existing_hbts_moved"] = sum(not m["new_hbt"] for m in geometry["moves"])
        report["new_hbts_relocated_from_anchor"] = sum(m["new_hbt"] for m in geometry["moves"])
        (workspace / "apply.tcl").write_text(render_plan(before, topology, geometry))
        report["apply_plan_sha256"] = file_hash(workspace / "apply.tcl")
        if args.dry_run:
            report["status"] = "dry_run_planned"
        else:
            run_openroad(args, args.input, workspace, "apply")
            after = run_openroad(args, workspace / "result.odb", workspace, "verify")
            report["after"] = audit(after, ports, set(args.public_clock_net), spacing, quantum)
            checks = {"ordinary_instances_unchanged": ordinary_fingerprint(before) == ordinary_fingerprint(after),
                      "logical_endpoint_components_unchanged": logical_fingerprint(before) == logical_fingerprint(after),
                      "retained_hbt_protection_preserved": all(
                          all(v.get(k) == after["instances"][n].get(k) for k in ("dont_touch", "status", "orient", "module"))
                          for n, v in before["instances"].items() if is_hbt(v) and n in after["instances"]),
                      "topology_errors_zero": report["after"]["topology_error_count"] == 0,
                      "hbt_spacing_pairs_zero": report["after"]["hbt_spacing_pair_count"] == 0,
                      "hbt_coordinate_quantization_zero": report["after"]["hbt_coordinate_quantization_violation_count"] == 0,
                      "hbt_inside_core": not report["after"]["hbt_out_of_core"],
                      "refiner_logical_bases_unambiguous": not report["after"]["refiner_logical_base_collisions"],
                      "input_file_unchanged": file_hash(args.input) == report["input_sha256"]}
            report["checks"] = checks
            if not all(checks.values()): raise AssertionError("Post-write audit failed: " + repr(checks))
            # Rename is the single output commit, after fresh inventory validation.
            if args.output.exists(): raise FileExistsError("Output appeared during transaction")
            (workspace / "result.odb").rename(args.output)
            report["output_sha256"] = file_hash(args.output)
            report["status"] = "passed"
    except Exception as e:
        report["status"] = "failed"
        report["error"] = str(e)
    return finish_report(args, report, workspace, start)


if __name__ == "__main__":
    raise SystemExit(main())
