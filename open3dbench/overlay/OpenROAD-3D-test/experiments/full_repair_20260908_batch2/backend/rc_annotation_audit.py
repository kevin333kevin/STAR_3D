"""Exact OpenDB/SPEF name and load-level RC diagnostics; no parasitic synthesis.

The name encoder mirrors OpenRCX extSpef::addEscChar(default noBackSlash=false).
Its inverse is accepted only when it is a bijection over this concrete ODB.
Blindly removing every backslash would conflate legitimate escaped names.
"""
from collections import defaultdict
import math
import re


def spef_encode(name, escape_bus=False):
    if not name.isascii():
        raise ValueError("Non-ASCII SPEF name needs explicit native-name validation")
    result = []
    for index, char in enumerate(name):
        if (not char.isalnum() and char not in "_\\/"
                and (escape_bus or char not in "[]")
                and (index == 0 or name[index - 1] != "\\")):
            result.append("\\")
        result.append(char)
    return "".join(result)


def inverse_names(names):
    inverse = {}
    for name in names:
        encoded = spef_encode(name)
        if encoded in inverse and inverse[encoded] != name:
            raise ValueError(f"Non-bijective OpenRCX escaping: {inverse[encoded]!r} and {name!r}")
        inverse[encoded] = name
    return inverse


def endpoint_name(pin):
    return pin["name"] + "/" + pin["pin"] if pin["kind"] == "I" else pin["name"]


def is_load(pin):
    return pin["io"] in (("INPUT", "INOUT") if pin["kind"] == "I" else ("OUTPUT", "INOUT"))


def is_driver(pin):
    return pin["io"] in (("OUTPUT", "INOUT") if pin["kind"] == "I" else ("INPUT", "INOUT"))


def endpoint_key(pin):
    if pin["kind"] == "I":
        return "I", spef_encode(pin["name"], True), spef_encode(pin["pin"])
    return "B", spef_encode(pin["name"])


def annotation_names(path):
    unannotated, partial = [], {}
    expected, section, driver = {}, None, None
    for line in path.read_text().splitlines():
        found = re.fullmatch(r"Found (\d+) (partially )?unannotated drivers\.", line)
        if found:
            section = "partial" if found[2] else "unannotated"
            expected[section] = int(found[1])
        elif line.strip() and section == "unannotated":
            unannotated.append(line.strip())
        elif line.strip() and section == "partial":
            if line.startswith("  "):
                if driver is None:
                    raise ValueError("Partial-annotation load appears before its driver")
                partial[driver].append(line.strip())
            else:
                driver = line.strip()
                partial[driver] = []
    if expected != {"unannotated": len(unannotated), "partial": len(partial)}:
        raise ValueError("Parasitic annotation counts and named details disagree")
    return unannotated, partial


def classify_unannotated(data, names, public_clocks):
    index = {}
    for net_name, net in data["nets"].items():
        for pin in net["pins"]:
            key = endpoint_name(pin)
            if key in index and index[key][0] != net_name:
                raise ValueError(f"Ambiguous physical endpoint name: {key}")
            index[key] = (net_name, pin)
    counts = dict(no_load=0, ideal_clock_with_loads=0, signal_with_loads=0, unresolved=0)
    rows = []
    for name in names:
        if name not in index:
            counts["unresolved"] += 1
            rows.append({"driver": name, "class": "unresolved"})
            continue
        net_name, _ = index[name]
        net = data["nets"][net_name]
        loads = [endpoint_name(pin) for pin in net["pins"]
                 if is_load(pin) and endpoint_name(pin) != name]
        category = ("no_load" if not loads else
                    "ideal_clock_with_loads" if net_name in public_clocks else "signal_with_loads")
        counts[category] += 1
        rows.append({"driver": name, "net": net_name, "sigtype": net["sigtype"],
                     "class": category, "load_count": len(loads), "loads": loads,
                     "matching": "exact OpenDB ITerm/BTerm membership"})
    return {"counts": counts, "drivers": rows}


def parse_spef(path, graph_net_tokens):
    with path.open() as stream:
        return _parse_spef_stream(stream, graph_net_tokens)


def _parse_spef_stream(stream, graph_net_tokens):
    name_map, dnets, graphs = {}, set(), {}
    mode, graph = None, None
    for line in stream:
        words = line.split()
        if not words:
            continue
        key = words[0]
        if key == "*NAME_MAP":
            mode = "names"
        elif key == "*D_NET":
            token = name_map.get(words[1], words[1])
            if token in dnets:
                raise ValueError("Duplicate SPEF D_NET name: " + token)
            dnets.add(token)
            graph = {"connections": {}, "resistors": [], "spef_net_token": token} if token in graph_net_tokens else None
            if graph is not None:
                graphs[token] = graph
            mode = None
        elif key in ("*CONN", "*CAP", "*RES"):
            mode = key
        elif key == "*END":
            mode, graph = None, None
        elif mode == "names" and re.fullmatch(r"\*\d+", key):
            name_map[key] = " ".join(words[1:])
        elif graph is not None and mode == "*CONN" and key in ("*P", "*I"):
            node = words[1]
            if key == "*I":
                instance, separator, pin = node.rpartition(":")
                if not separator:
                    raise ValueError("SPEF instance connection lacks a pin delimiter")
                ep = ("I", name_map.get(instance, instance), pin)
            else:
                ep = ("B", name_map.get(node, node))
            if ep in graph["connections"]:
                raise ValueError("Duplicate resolved SPEF connection: " + repr(ep))
            graph["connections"][ep] = node
        elif graph is not None and mode == "*RES" and key.isdigit():
            resistance = float(words[3])
            if not math.isfinite(resistance) or resistance < 0:
                raise ValueError("Invalid extracted resistor")
            graph["resistors"].append((words[1], words[2], resistance))
    return dnets, graphs


def loop_load_coverage(net, graph):
    if graph is None:
        return {"passed": False, "error": "Loop-warning net has no extracted D_NET"}
    parent = {}

    def find(node):
        parent.setdefault(node, node)
        root = node
        while parent[root] != root:
            root = parent[root]
        while parent[node] != node:
            previous = parent[node]
            parent[node] = root
            node = previous
        return root

    for left, right, _ in graph["resistors"]:
        parent[find(right)] = find(left)
    missing, nodes = [], {}
    for pin in net["pins"]:
        node = graph["connections"].get(endpoint_key(pin))
        if node is None:
            missing.append(endpoint_name(pin))
        else:
            nodes[endpoint_name(pin)] = node
    drivers = [endpoint_name(pin) for pin in net["pins"] if is_driver(pin)]
    loads = [endpoint_name(pin) for pin in net["pins"] if is_load(pin)]
    roots = {find(nodes[name]) for name in drivers if name in nodes}
    disconnected = [name for name in loads if name in nodes and find(nodes[name]) not in roots]
    return {"passed": not missing and not disconnected and bool(roots),
            "driver_count": len(drivers), "load_count": len(loads),
            "drivers": drivers, "loads": loads, "missing_spef_connections": missing,
            "loads_not_resistively_connected_to_any_driver": disconnected,
            "extracted_resistor_count": len(graph["resistors"]),
            "method": "Exact encoded physical endpoint -> SPEF CONN, then connectivity through actual extracted RES edges"}


def audit(data, spef_path, annotation_path, wire_names, warnings, public_clocks=()):
    inverse = inverse_names(data["nets"])
    loop_nets = defaultdict(list)
    for warning in warnings["warnings"]:
        found = re.search(r"\[WARNING RCX-0111\] Net (\d+) (.+?) has a loop at x=(-?\d+) y=(-?\d+) (.*)", warning["text"])
        if found:
            loop_nets[found[2]].append({"db_net_id": int(found[1]), "x_dbu": int(found[3]),
                                      "y_dbu": int(found[4]), "description": found[5]})
    tokens = {spef_encode(name) for name in loop_nets}
    spef_tokens, graphs = parse_spef(spef_path, tokens)
    unmatched_spef = sorted(spef_tokens - set(inverse))
    missing = sorted(name for name in wire_names if spef_encode(name) not in spef_tokens)
    raw_mismatches_resolved = sorted(name for name in wire_names
                                     if name not in spef_tokens and spef_encode(name) in spef_tokens)
    unannotated, partial = annotation_names(annotation_path)
    classified = classify_unannotated(data, unannotated, set(public_clocks))
    loop_rows = []
    for name, events in sorted(loop_nets.items()):
        if name not in data["nets"]:
            raise ValueError("RCX loop-warning net absent from exact ODB inventory: " + name)
        loop_rows.append({"net": name, "warning_count": len(events), "warnings": events,
                          "wire_present": name in wire_names,
                          **loop_load_coverage(data["nets"][name], graphs.get(spef_encode(name)))})
    signal_complete = (not missing and not unmatched_spef and not partial
                       and classified["counts"]["signal_with_loads"] == 0
                       and classified["counts"]["unresolved"] == 0
                       and all(row["passed"] for row in loop_rows))
    return {"loaded_signal_coverage_complete": signal_complete,
            "unannotated_classification": classified, "partially_unannotated_drivers": partial,
            "wire_multiterm_net_count": len(wire_names), "spef_dnet_count": len(spef_tokens),
            "wired_nets_missing_spef_after_exact_encoding": missing,
            "spef_names_unresolved_to_odb": unmatched_spef,
            "name_matching": {"method": "OpenRCX addEscChar with noBackSlash=false; exact inverse over actual ODB names",
                              "bijective_on_this_odb": True, "collisions": [],
                              "raw_string_mismatches_resolved_count": len(raw_mismatches_resolved),
                              "resolved": [{"odb": name, "spef": spef_encode(name)} for name in raw_mismatches_resolved]},
            "rcx_loop_warning_count": sum(len(events) for events in loop_nets.values()),
            "rcx_loop_net_count": len(loop_nets), "rcx_loop_nets": loop_rows}
