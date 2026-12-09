"""PPA measurement parsing and signal-name helpers."""

from collections import Counter

from itertools import zip_longest

import math, re

from pathlib import Path

REQUIRED_METRICS = ("max_tns_ns", "max_worst_slack_ns", "max_wns_ns",
                    "min_tns_ns", "min_worst_slack_ns", "min_wns_ns",
                    "max_violating_endpoints", "min_violating_endpoints",
                    "power_total_w", "power_internal_w", "power_switching_w",
                    "power_leakage_w", "design_area_um2", "hbt_count")

def tsv(path):
    return dict(line.split("\t", 1) for line in path.read_text().splitlines() if line)

def numeric_metrics(path):
    result = {}
    for key, value in tsv(path).items():
        number = float(value)
        # STA's no-path sentinel is not a real slack and must never be 0.
        if not math.isfinite(number) or abs(number) >= 1e20:
            result[key] = None
        else:
            result[key] = int(number) if key.endswith(("count", "endpoints")) else number
    absent = [key for key in REQUIRED_METRICS if result.get(key) is None]
    if absent:
        raise ValueError(f"Missing/non-finite required PPA metrics: {absent}")
    return result

def warnings_from_logs(paths):
    codes = Counter()
    lines = []
    errors = []
    for path in paths:
        for line in path.read_text(errors="replace").splitlines():
            match = re.search(r"\[WARNING\s+([A-Z]+-\d+)\]", line)
            if match:
                codes[match.group(1)] += 1
                lines.append({"log": str(path), "text": line})
            if re.search(r"\[ERROR\s+[A-Z]+-\d+\]", line):
                errors.append({"log": str(path), "text": line})
    rc_lookup = [line for line in lines if re.search(
        r"(SPEF|spef|parasitic|not found|not connected|unannotated|disconnected)", line["text"])]
    return {"warning_counts": dict(sorted(codes.items())), "warnings": lines,
            "errors": errors, "rc_or_lookup_warning_count": len(rc_lookup),
            "rc_or_lookup_warnings": rc_lookup}

def spef_summary(path):
    """Keep SPEF-unit strings and counts, not a guessed timing conversion."""
    names, nets = {}, []
    units = {}
    mode = None
    cap_count = res_count = conn_count = 0
    with path.open(errors="strict") as stream:
        for line in stream:
            words = line.split()
            if not words:
                continue
            key = words[0]
            if key in ("*T_UNIT", "*C_UNIT", "*R_UNIT", "*L_UNIT"):
                units[key[1:]] = " ".join(words[1:])
            if key == "*NAME_MAP":
                mode = "names"
            elif key == "*D_NET":
                raw = words[1]
                nets.append(names.get(raw, raw))
                mode = None
            elif key in ("*CAP", "*RES", "*CONN"):
                mode = key
            elif key == "*END":
                mode = None
            elif mode == "names" and re.fullmatch(r"\*\d+", key):
                names[key] = " ".join(words[1:])
            elif mode == "*CAP" and key.isdigit():
                cap_count += 1
            elif mode == "*RES" and key.isdigit():
                res_count += 1
            elif mode == "*CONN" and key in ("*P", "*I"):
                conn_count += 1
    return {"units": units, "dnet_count": len(nets), "unique_dnet_count": len(set(nets)),
            "capacitor_count": cap_count, "resistor_count": res_count,
            "connection_count": conn_count, "names": nets}

def spef_to_sta_literal(token):
    """Mirror this frozen OpenSTA's spefToSta with both dividers set to '|'."""
    result, index = [], 0
    while index < len(token):
        char = token[index]
        if char == "\\":
            index += 1
            if index == len(token):
                raise ValueError("Trailing SPEF escape")
            char = token[index]
            if char in "|[]\\":
                result.append("\\")
        result.append(char)
        index += 1
    return "".join(result)

def name_preflight(data, spef):
    instances = data["instances"]
    modules = Counter(v["module"] for v in instances.values())
    # The live Tcl check additionally verifies actual dbModule identity, not
    # just the one-name inventory observation.
    assigned_modules = {module for module in modules if module}
    if len(assigned_modules) != 1:
        raise RuntimeError("SPEF literal adapter requires one assigned top module")
    unassigned = {name: inst for name, inst in instances.items() if not inst["module"]}
    top_count = sum(count for module, count in modules.items() if module)
    if top_count <= 0 or top_count + len(unassigned) != len(instances):
        raise RuntimeError("Flat top plus unassigned instance count is inconsistent")
    names = set(instances) | set(data["nets"]) | set(data["port_shapes"])
    pin_names = {p["pin"] for net in data["nets"].values() for p in net["pins"] if p["kind"] == "I"}
    if any("|" in name for name in names | pin_names | {v["master"] for v in instances.values()}):
        raise RuntimeError("Literal separator '|' is already used in actual names")
    mapped, translated, in_names = {}, {}, False
    with spef.open() as stream:
        for line in stream:
            if line.startswith("*NAME_MAP"):
                in_names = True
                continue
            if in_names and line.startswith(("*PORTS", "*D_NET")):
                break
            if not in_names or not line.strip():
                continue
            match = re.fullmatch(r"\*(\d+)\s+(\S+)\s*", line)
            if match is None:
                raise RuntimeError("Unsupported NAME_MAP entry in literal-name adapter")
            index, token = match.groups()
            value = spef_to_sta_literal(token)
            if "|" in token or index in mapped or value not in names or value in translated:
                raise RuntimeError(f"Non-bijective/unresolved literal NAME_MAP entry: {line.strip()}")
            mapped[index], translated[value] = value, index
    if not mapped:
        raise RuntimeError("A complete explicit SPEF NAME_MAP is required")
    return {"status": "passed", "flat_module_counts": dict(modules),
            "top_module_instance_count": top_count, "unassigned_instance_count": len(unassigned),
            "unassigned_instance_names": sorted(unassigned),
            "unassigned_hbt_count": sum(v["master"] in ("HBT_BOTIN", "HBT_TOPIN") for v in unassigned.values()),
            "instance_count": len(instances), "name_map_count": len(mapped),
            "exact_translated_name_matches": len(translated), "unresolved": 0, "collisions": 0,
            "unused_divider": "|", "live_flat_module_identity_check_required": True}

def derive_spef(original, destination):
    """Mechanical one-byte header adaptation; never touch any RC/name token."""
    changes = 0
    with original.open("rb") as src, destination.open("xb") as dst:
        for line in src:
            if line.rstrip(b"\r\n") == b"*DIVIDER /":
                changes += 1
                line = line.replace(b"*DIVIDER /", b"*DIVIDER |", 1)
            dst.write(line)
    if changes != 1:
        raise RuntimeError(f"Expected one original DIVIDER / header, found {changes}")
    changed = 0
    with original.open("rb") as src, destination.open("rb") as dst:
        for before, after in zip_longest(src, dst):
            if before != after:
                if before is None or after is None or before.rstrip(b"\r\n") != b"*DIVIDER /" or after != before.replace(b"*DIVIDER /", b"*DIVIDER |", 1):
                    raise RuntimeError("SPEF changed outside the one-byte divider adapter")
                changed += sum(a != b for a, b in zip(before, after))
    if changed != 1:
        raise RuntimeError("Derived SPEF is not exactly one changed header byte")
    return changed
