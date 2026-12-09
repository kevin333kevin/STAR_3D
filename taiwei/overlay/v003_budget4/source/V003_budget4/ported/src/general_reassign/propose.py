from __future__ import annotations

import collections
from pathlib import Path
from typing import Any

from .common import digest, unhex_name
from .inventory import component_groups, is_hbt, tier


FAMILIES = ("path_boundary", "electrical_neighborhood", "endpoint_fm", "residual_lns")


def read_endpoint_slacks(path: Path) -> dict[str, dict[str, float]]:
    rows: dict[str, dict[str, float]] = {"max": {}, "min": {}}
    for line in Path(path).read_text(encoding="utf-8").splitlines()[1:]:
        if not line.strip():
            continue
        mode, endpoint_hex, slack, constrained = line.split("\t")
        if slack and constrained == "1":
            rows.setdefault(mode, {})[unhex_name(endpoint_hex)] = float(slack)
    return rows


def read_clock_nets(path: Path) -> set[str]:
    if not Path(path).exists():
        return set()
    return {unhex_name(line.strip()) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()}


def sdc_role_nets(path: Path, data: dict[str, Any]) -> dict[str, Any]:
    """Derive protected clock/reset/control nets from the approved SDC and B.

    The parser records the role evidence without embedding a design label or a
    list of expected signal names.  It is deliberately conservative: a port
    whose SDC role looks like a clock, reset, scan, test, or enable keeps its
    current net out of migration.
    """
    import re

    text = Path(path).read_text(encoding="utf-8", errors="strict")
    role_ports: dict[str, set[str]] = collections.defaultdict(set)
    variables = {name: value for name, value in re.findall(r"^\s*set\s+(\w+)\s+([^\s\[\]]+)", text, re.M)}
    explicit_ports = set(re.findall(r"\[get_ports\s+\{?([^\]\s}]+)", text, re.I))
    clock_port_tokens = set(re.findall(
        r"create_clock[^\n]*?\[get_ports\s+\{?([^\]\s}]+)", text, re.I))
    for match in re.finditer(r"^\s*set\s+(\w+(?:port|pin|signal)\w*)\s+([^\s\[\]]+)", text, re.M | re.I):
        name, value = match.groups()
        lower = value.lower()
        if re.search(r"clk|clock", name.lower() + lower):
            role_ports["clock"].add(value)
        if re.search(r"rst|reset|scan|test|enable", name.lower() + lower):
            role_ports["control"].add(value)
    for value in explicit_ports:
        resolved = variables.get(value.lstrip("$"), value)
        # Bind the port collection actually consumed by create_clock. A
        # short data-port name must not match part of the clock's -name.
        if value in clock_port_tokens or value in role_ports["clock"] or resolved in role_ports["clock"]:
            role_ports["clock"].add(resolved)
        if re.search(r"rst|reset|scan|test|enable", resolved.lower()):
            role_ports["control"].add(resolved)
    protected = set()
    port_nets: dict[str, list[str]] = collections.defaultdict(list)
    for net_name, net in data["nets"].items():
        for pin in net["pins"]:
            if pin["kind"] == "B":
                port_nets[pin["name"]].append(net_name)
    for port in role_ports["clock"] | role_ports["control"]:
        protected.update(port_nets.get(port, []))
    return {"role_ports": {key: sorted(value) for key, value in role_ports.items()}, "protected_nets": sorted(protected), "port_nets": {key: sorted(value) for key, value in port_nets.items() if key in role_ports["clock"] | role_ports["control"]}}


def _paired(master: str, suffixes: dict[str, str]) -> str | None:
    source = tier(master, suffixes)
    if source is None:
        return None
    destination = "bottom" if source == "upper" else "upper"
    return master[: -len(suffixes[source])] + suffixes[destination]


def _endpoint_groups(data: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for group in component_groups(data):
        for endpoint in group["endpoints"]:
            if endpoint["kind"] == "I":
                result[endpoint["name"]].append(group)
    return result


def _pressure_by_instance(data: dict[str, Any], endpoint_slacks: dict[str, dict[str, float]]) -> dict[str, dict[str, float]]:
    pressure: dict[str, dict[str, float]] = collections.defaultdict(lambda: {"max": 0.0, "min": 0.0, "endpoint_count": 0.0})
    names = sorted(data["instances"], key=len, reverse=True)
    for mode, rows in endpoint_slacks.items():
        for endpoint, slack in rows.items():
            instance_name = None
            prefix = endpoint.rsplit("/", 1)[0] if "/" in endpoint else endpoint
            if prefix in data["instances"]:
                instance_name = prefix
            else:
                for name in names:
                    if endpoint.startswith(name + "/"):
                        instance_name = name
                        break
            if instance_name is None:
                # Port endpoints are valid timing observations even though
                # they are not movable instances.  Keep their pressure under
                # the native endpoint name so the connected ordinary driver
                # can inherit the group score while the port itself remains
                # protected.
                instance_name = endpoint
            pressure[instance_name][mode] = max(pressure[instance_name][mode], max(0.0, -slack))
            pressure[instance_name]["endpoint_count"] += 1.0
    return dict(pressure)


def _cell_is_protected(data: dict[str, Any], name: str, groups_by_instance: dict[str, list[dict[str, Any]]], protected_nets: set[str]) -> bool:
    instance = data["instances"][name]
    if instance.get("target_protected"):
        return True
    if "master_compatibility" in data and instance['master'] not in data['master_compatibility']['pairs']:
        return True
    if is_hbt(instance) or instance.get("block") or instance.get("sequential") or instance.get("dont_touch"):
        return True
    if instance.get("status") in {"LOCKED", "FIRM", "COVER"}:
        return True
    for group in groups_by_instance.get(name, []):
        if protected_nets.intersection(group["nets"]):
            return True
        if any(data["nets"][net]["sigtype"] != "SIGNAL" for net in group["nets"]):
            return True
        if len(group["hbts"]) > 1:
            return True
        instance_drivers = sum(p["kind"] == "I" and p["io"] == "OUTPUT"
                               for p in group["endpoints"])
        port_drivers = sum(p["kind"] == "B" and p["io"] == "INPUT"
                           for p in group["endpoints"])
        if data.get("interconnect_model") == "taiwei_signal_nets":
            # Native BTerms are fixed physical terminals. A signal input port
            # is a driver even though it has no standard-cell output pin.
            if instance_drivers + port_drivers != 1 or any(
                    p["io"] == "INOUT" for p in group["endpoints"]):
                return True
        elif instance_drivers != 1:
            return True
    return False


def _group_score(group: dict[str, Any], pressure: dict[str, dict[str, float]], data: dict[str, Any]) -> tuple[float, int, str]:
    # Port endpoints are immovable, but their measured pressure must still
    # rank the ordinary driver in the same component.
    values = [pressure.get(endpoint["name"], {}).get("max", 0.0) for endpoint in group["endpoints"]]
    return (max(values, default=0.0), len(group["endpoints"]), group["key"])


def generate_descriptors(
    data: dict[str, Any],
    endpoint_slacks: dict[str, dict[str, float]],
    *,
    suffixes: dict[str, str],
    clock_nets: set[str],
    protected_nets: set[str] | None = None,
    n: int = 8,
    descriptor_cap: int = 4096,
) -> dict[str, Any]:
    """Generate the four common move families from current B observations."""
    protected_nets = set(protected_nets or ()) | set(clock_nets)
    groups_by_instance = _endpoint_groups(data)
    pressure = _pressure_by_instance(data, endpoint_slacks)
    eligible: set[str] = set()
    for name, instance in data["instances"].items():
        if _cell_is_protected(data, name, groups_by_instance, protected_nets):
            continue
        if tier(instance["master"], suffixes) is None or _paired(instance["master"], suffixes) not in data["masters"]:
            continue
        eligible.add(name)

    # A common feature tuple is used by every family.  It is measured from B,
    # so no per-design table or hidden routed calibration can enter ranking.
    # Endpoint pressure is attached to the connected ordinary cells through
    # their component groups.  Critical registers and ports are protected
    # targets, but their adjacent ordinary drivers remain searchable.
    def cell_pressure(name: str) -> float:
        return max((_group_score(group, pressure, data)[0] for group in groups_by_instance.get(name, [])), default=0.0)

    scored: list[tuple[tuple[Any, ...], str]] = []
    for name in eligible:
        inst = data["instances"][name]
        local_groups = groups_by_instance.get(name, [])
        max_pressure = cell_pressure(name)
        degree = sum(len(data["nets"][net]["pins"]) for g in local_groups for net in g["nets"])
        tier_name = tier(inst["master"], suffixes)
        scored.append(((-max_pressure, -degree, tier_name or "", inst["xy"][1], inst["xy"][0], name), name))
    scored.sort()
    score_map = {name: key for key, name in scored}
    # Preserve the measured score within each tier, but round-robin the
    # source tiers so a capacity-limited design does not spend its complete
    # early budget on one migration direction. This is a geometric coverage
    # rule derived from the current B model, not a design-specific preference.
    tier_buckets: dict[str, list[str]] = collections.defaultdict(list)
    for _, name in scored:
        tier_buckets[tier(data["instances"][name]["master"], suffixes) or "unknown"].append(name)
    # Keep the best pressure-bearing tier first, then round-robin the tiers.
    # This preserves reciprocal source-tier coverage without allowing a large
    # zero-pressure tier to hide all measured criticality.
    tier_order = sorted(
        tier_buckets,
        key=lambda source_tier: (
            -max((cell_pressure(name) for name in tier_buckets[source_tier]), default=0.0),
            source_tier,
        ),
    )
    ranked: list[str] = []
    while any(tier_buckets.values()):
        for source_tier in tier_order:
            if tier_buckets[source_tier]:
                ranked.append(tier_buckets[source_tier].pop(0))

    group_ranked: list[tuple[float, list[str]]] = []
    for group in sorted(component_groups(data), key=lambda g: (_group_score(g, pressure, data), g["key"]), reverse=True):
        candidates = [e["name"] for e in group["endpoints"] if e["kind"] == "I" and e["name"] in eligible]
        candidates.sort(key=lambda name: score_map[name])
        if candidates:
            group_ranked.append((_group_score(group, pressure, data)[0], candidates))

    beam = max(8, int(n))
    descriptors: list[dict[str, Any]] = []
    seen: set[str] = set()

    def lane_for(targets: list[str]) -> tuple[str, float]:
        """Choose a lane from measured worst-versus-broad pressure.

        A single concentrated endpoint belongs to the WNS lane. Several
        independently pressured endpoints in the same proposed neighborhood
        belong to the TNS lane. The rule is shared across families and uses
        only this invocation's fresh endpoint observations.
        """
        group_scores: dict[str, float] = {}
        for target in targets:
            for group in groups_by_instance.get(target, []):
                group_scores[group["key"]] = max(group_scores.get(group["key"], 0.0), _group_score(group, pressure, data)[0])
        pressures = [value for value in group_scores.values() if value > 0.0]
        worst = max(pressures, default=0.0)
        broad = sum(pressures)
        if len(pressures) > 1 and broad > worst:
            return "tns", broad
        return "wns", worst

    def add(family: str, targets: list[str], rationale: str) -> None:
        if not targets or any(target not in eligible for target in targets):
            return
        targets = sorted(set(targets))
        lane, lane_score = lane_for(targets)
        source_tiers = sorted({tier(data["instances"][target]["master"], suffixes) for target in targets})
        value = {"family": family, "targets": {target: _paired(data["instances"][target]["master"], suffixes) for target in targets}, "lane": lane, "rationale": rationale, "source": "fresh_B_inventory_and_early_STA"}
        value["lane_score"] = lane_score
        value["source_tier"] = source_tiers[0] if len(source_tiers) == 1 else "mixed"
        key = digest(value)
        if key in seen:
            return
        seen.add(key)
        descriptors.append({"candidate_id": "c_" + key[:20], "descriptor_digest": key, **value})

    # Each family keeps the same measured feature ordering while exploring a
    # different move shape.  This avoids four copies of the same single-cell
    # proposal and gives the native budget a chance to test broad TNS moves.
    path_names = ranked[: beam * 2]
    for name in path_names:
        add("path_boundary", [name], "measured endpoint pressure and electrical boundary")

    for _, members in group_ranked[: beam * 2]:
        add("electrical_neighborhood", members[:2], "joint electrical neighborhood with reciprocal tier moves")

    endpoint_names: list[str] = []
    for _, members in group_ranked:
        endpoint_names.extend(members[:1])
        if len(endpoint_names) >= beam * 2:
            break
    for name in endpoint_names:
        add("endpoint_fm", [name], "single endpoint-frontier move ranked by measured pressure")

    # Residual LNS uses deterministic contiguous pressure batches.  Batch
    # sizes are generic (2, then 3) and are bounded by the common beam width.
    lns_names = sorted(eligible, key=lambda name: score_map[name])[: beam * 3]
    for start in range(0, len(lns_names), 2):
        add("residual_lns", lns_names[start : start + 2], "bounded residual neighborhood over measured pressure")
    for start in range(0, len(lns_names), 3):
        add("residual_lns", lns_names[start : start + 3], "bounded residual neighborhood over measured pressure")
    # Family interleaving in the controller still provides coverage, while
    # each family's retained order is controlled by the measured lane score.
    descriptors.sort(key=lambda item: (-float(item.get("lane_score", 0.0)), item["family"], item["lane"], item["candidate_id"]))
    descriptors = descriptors[:descriptor_cap]
    return {
        "schema": "general_reassign_descriptors_v1",
        "families": list(FAMILIES),
        "descriptor_cap": descriptor_cap,
        "beam_width": beam,
        "descriptors": descriptors,
        "eligible_cells": sorted(eligible),
        "features": {
            "instance_count": len(data["instances"]),
            "eligible_cell_count": len(eligible),
            "endpoint_count": sum(len(rows) for rows in endpoint_slacks.values()),
            "negative_setup_endpoint_count": sum(1 for value in endpoint_slacks.get("max", {}).values() if value < 0),
            "protected_net_count": len(protected_nets),
            "group_count": len(component_groups(data)),
        },
    }
