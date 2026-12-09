from __future__ import annotations

import hashlib
from typing import Any

from .common import hex_name
from .inventory import HBT_MASTERS, component_groups, is_hbt, tier
from .row_geometry import canonical, dimensions
from .terminal_anchor import first_anchor


def paired_master(master: str, suffixes: dict[str, str]) -> str | None:
    source = tier(master, suffixes)
    if source is None:
        return None
    destination = "bottom" if source == "upper" else "upper"
    return master[: -len(suffixes[source])] + suffixes[destination]


def _endpoint_tier(data: dict[str, Any], endpoint: dict[str, Any], targets: dict[str, str], suffixes: dict[str, str]) -> str | None:
    return tier(targets.get(endpoint["name"], data["instances"][endpoint["name"]]["master"]), suffixes)


def plan_migration(
    data: dict[str, Any],
    targets: dict[str, str],
    *,
    eligible_cells: set[str],
    suffixes: dict[str, str],
    clock_nets: set[str] | None = None,
    candidate_id: str,
    terminal_geometry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a complete HBT-aware transaction from a pre-route inventory.

    Only explicit HBT edges join physical sides. Real gates and buffers stay
    boundaries because their pins remain ordinary graph endpoints.
    """
    clock_nets = set(clock_nets or ())
    if data.get("interconnect_model") == "taiwei_signal_nets":
        from adapter.model import topology_plan
        return topology_plan(data, targets, eligible_cells=eligible_cells,
                             protected_nets=clock_nets, candidate_id=candidate_id)
    if not set(targets) <= eligible_cells:
        raise ValueError("target outside current native eligible set")
    for name, destination_master in sorted(targets.items()):
        instance = data["instances"].get(name)
        if instance is None or is_hbt(instance) or instance.get("block") or instance.get("sequential"):
            raise ValueError(f"protected/nonordinary migration target: {name}")
        expected = paired_master(instance["master"], suffixes)
        if expected is None or destination_master != expected:
            raise ValueError(f"migration is not an exact paired-master move: {name}")
        source_pins = data["masters"].get(instance["master"], {}).get("pins", {})
        destination_pins = data["masters"].get(destination_master, {}).get("pins", {})
        if set(source_pins) != set(destination_pins) or any(source_pins[pin].get("io") != destination_pins[pin].get("io") for pin in source_pins):
            raise ValueError(f"paired master pin interface mismatch: {name}")
        if instance.get("dont_touch") or instance.get("status") in {"LOCKED", "FIRM", "COVER"}:
            raise ValueError(f"fixed target: {name}")

    edits: list[dict[str, Any]] = []
    for group in component_groups(data):
        touched = [p for p in group["endpoints"] if p["kind"] == "I" and p["name"] in targets]
        if not touched:
            continue
        if clock_nets.intersection(group["nets"]):
            raise ValueError(f"clock/control component is protected: {group['key']}")
        if any(data["nets"][net]["sigtype"] != "SIGNAL" for net in group["nets"]):
            raise ValueError(f"non-signal component is protected: {group['key']}")
        if len(group["hbts"]) > 1:
            raise ValueError(f"multi-HBT component requires explicit joint adapter: {group['key']}")
        drivers = [p for p in group["endpoints"] if p["kind"] == "I" and p["io"] == "OUTPUT"]
        if len(drivers) != 1 or any(p["io"] not in {"INPUT", "OUTPUT", "INOUT"} for p in group["endpoints"]):
            raise ValueError(f"component lacks one unambiguous driver: {group['key']}")
        endpoint_tiers = {_endpoint_tier(data, p, targets, suffixes) for p in group["endpoints"] if p["kind"] == "I"}
        if None in endpoint_tiers:
            raise ValueError(f"unknown target tier in component: {group['key']}")
        if any(p["kind"] == "B" for p in group["endpoints"]):
            endpoint_tiers.add("port")
        sides: dict[str, str] = {}
        original_tier: str | None = None
        if group["hbts"]:
            hbt_name = group["hbts"][0]
            hpins = data["hbt_pins"].get(hbt_name, {})
            if set(hpins) != {"BOT", "TOP"}:
                raise ValueError(f"incomplete HBT side pins: {hbt_name}")
            sides = {"bottom": hpins["BOT"]["net"], "upper": hpins["TOP"]["net"]}
        else:
            if len(group["nets"]) != 1:
                raise ValueError(f"disconnected component without HBT: {group['key']}")
            original_tiers = {tier(data["instances"][p["name"]]["master"], suffixes) for p in group["endpoints"] if p["kind"] == "I"}
            if len(original_tiers) != 1 or None in original_tiers:
                raise ValueError(f"unbridged component has mixed tiers: {group['key']}")
            original_tier = next(iter(original_tiers))
            sides[original_tier] = group["nets"][0]
            hbt_name = None
        token = hashlib.sha256((candidate_id + "\0" + group["key"]).encode()).hexdigest()[:20]
        created_nets: list[str] = []
        target_tiers = endpoint_tiers - {"port"}
        all_ordinary_touched = all(p["name"] in targets for p in group["endpoints"] if p["kind"] == "I")
        # If every ordinary endpoint moves together and there is no fixed port,
        # the original signal net can stay intact on the new tier.  A bridge is
        # required whenever a fixed endpoint or a stationary ordinary endpoint
        # remains on the other side.
        if not group["hbts"] and not any(p["kind"] == "B" for p in group["endpoints"]) and all_ordinary_touched and len(target_tiers) == 1:
            sides = {next(iter(target_tiers)): group["nets"][0]}
            bridge_needed = False
        else:
            bridge_needed = len(target_tiers) == 2 or (
                original_tier is not None and any(current_tier != original_tier for current_tier in target_tiers)
            )
        for current_tier in sorted(target_tiers):
            if current_tier not in sides:
                name = f"STAR3D_{token}_{current_tier}"
                if name in data["nets"]:
                    raise ValueError(f"generated net collision: {name}")
                sides[current_tier] = name
                created_nets.append(name)
        new_hbt: dict[str, Any] | None = None
        if bridge_needed:
            driver_tier = _endpoint_tier(data, drivers[0], targets, suffixes)
            hbt_master = "HBT_BOTIN" if driver_tier == "bottom" else "HBT_TOPIN"
            if hbt_name:
                old = data["instances"][hbt_name]
                xy = list(old["xy"])
                reuse = old["master"] == hbt_master
                anchor = {"reference": "retained_B_origin", "xy": xy, "hbt": hbt_name}
            else:
                hbt_name = f"STAR3D_HBT_{token}"
                if hbt_name in data["instances"]:
                    raise ValueError(f"generated HBT collision: {hbt_name}")
                driver_box = data["instances"][drivers[0]["name"]]["box"]
                hbt_dimensions = data["masters"].get(hbt_master, {})
                width, height = hbt_dimensions.get("width"), hbt_dimensions.get("height")
                if width is None or height is None:
                    raise ValueError(f"missing HBT geometry: {hbt_master}")
                xy = [(driver_box[0] + driver_box[2] - width) // 2, (driver_box[1] + driver_box[3] - height) // 2]
                reuse = False
                anchor = {"reference": "current_driver_bbox_center", "driver": drivers[0]["name"], "xy": xy}
                if terminal_geometry is not None:
                    anchor = first_anchor(data, group, targets, suffixes=suffixes,
                                          hbt_master=hbt_master, geometry=terminal_geometry)
                    xy = list(anchor["xy"])
            old = data["instances"].get(hbt_name, {})
            new_hbt = {
                "name": hbt_name, "master": hbt_master, "xy": xy, "orient": old.get("orient", "R0"),
                "status": old.get("status", "PLACED"), "reuse": reuse,
                "module": old.get("module", ""), "dont_touch": old.get("dont_touch", False),
                "anchor": anchor, "bottom": sides.get("bottom"), "upper": sides.get("upper"),
            }
        edits.append({
            "component": group["key"], "old_nets": list(group["nets"]), "old_hbts": list(group["hbts"]),
            "create_nets": created_nets, "hbt": new_hbt,
            "reconnect": [{**p, "target_net": sides[_endpoint_tier(data, p, targets, suffixes)]} for p in group["endpoints"] if p["kind"] == "I"],
        })
    return {
        "schema": "general_reassign_topology_plan_v1", "candidate_id": candidate_id,
        "targets": dict(sorted(targets.items())), "edits": edits,
        "requires": ["paired Liberty and signal-pin coverage", "same-tier placement legalization", "local HBT geometry", "fresh RC and complete setup/hold STA"],
    }


def _tcl_quote_hex(name: str) -> str:
    return "[binary encode hex [encoding convertto utf-8 {" + name + "}]]"


def emit_transaction_tcl(plan: dict[str, Any]) -> str:
    """Emit an isolated OpenDB transaction script; caller performs all audits."""
    def q(name: str) -> str:
        return "[unhex " + hex_name(name) + "]"

    lines = [
        "proc unhex {s} { return [encoding convertfrom utf-8 [binary decode hex $s]] }",
        "proc get_inst {n} { set x [[ord::get_db_block] findInst $n]; if {$x eq \"NULL\"} {error \"missing instance\"}; return $x }",
        "proc get_net {n} { set x [[ord::get_db_block] findNet $n]; if {$x eq \"NULL\"} {error \"missing net\"}; return $x }",
        "if {![info exists ::env(TRANSACTION_INPUT)] || ![info exists ::env(TRANSACTION_OUTPUT)] || ![info exists ::env(LIB_FILES)]} { error \"TRANSACTION_INPUT, TRANSACTION_OUTPUT and LIB_FILES are required\" }",
        "foreach lib $::env(LIB_FILES) { read_liberty $lib }",
        "read_db $::env(TRANSACTION_INPUT)",
        "foreach net [[ord::get_db_block] getNets] { if {[$net getSigType] ni {POWER GROUND} && [$net getWire] ne \"NULL\"} {error \"pre-route input has signal wires\"}; catch {$net destroyParasitics} }",
    ]
    for name, master in sorted(plan["targets"].items()):
        lines += [f"set i [get_inst {q(name)}]", "set old_xy [$i getLocation]", "set old_orient [$i getOrient]",
                  f"set m [[ord::get_db] findMaster {q(master)}]", "if {$m eq \"NULL\"} {error \"paired master missing\"}",
                  "if {![$i swapMaster $m]} {error \"paired swap failed\"}",
                  "$i setOrient $old_orient", "$i setLocation [lindex $old_xy 0] [lindex $old_xy 1]"]
    for edit in plan["edits"]:
        hbt = edit.get("hbt")
        for name in edit["create_nets"]:
            lines += [f"set n [odb::dbNet_create [ord::get_db_block] {q(name)}]", "$n setSigType SIGNAL"]
        if hbt is None or not hbt.get("reuse"):
            for name in edit["old_hbts"]:
                lines += [f"set old_h [get_inst {q(name)}]", "$old_h setDoNotTouch false", "odb::dbInst_destroy $old_h"]
        for endpoint in edit["reconnect"]:
            lines += [f"set p [[get_inst {q(endpoint['name'])}] findITerm {q(endpoint['pin'])}]", "if {$p eq \"NULL\"} {error \"signal pin missing\"}", f"$p connect [get_net {q(endpoint['target_net'])}]"]
        if hbt:
            if hbt.get("reuse"):
                lines.append(f"set h [get_inst {q(hbt['name'])}]")
            else:
                lines += [f"set hm [[ord::get_db] findMaster {q(hbt['master'])}]", "if {$hm eq \"NULL\"} {error \"HBT master missing\"}", f"set h [odb::dbInst_create [ord::get_db_block] $hm {q(hbt['name'])}]"]
                lines += [f"$h setOrient {hbt['orient']}", f"$h setLocation {hbt['xy'][0]} {hbt['xy'][1]}", f"$h setPlacementStatus {hbt['status']}"]
                if hbt.get("module"):
                    lines += [f"set mod [[ord::get_db_block] findModule {q(hbt['module'])}]", "if {$mod eq \"NULL\"} {error \"HBT module missing\"}", "$mod addInst $h"]
                if hbt.get("dont_touch"):
                    lines.append("$h setDoNotTouch true")
            lines += [f"[$h findITerm BOT] connect [get_net {q(hbt['bottom'])}]", f"[$h findITerm TOP] connect [get_net {q(hbt['upper'])}]"]
    lines.append("write_db $::env(TRANSACTION_OUTPUT)")
    return "\n".join(lines) + "\n"


def audit_transaction(before: dict[str, Any], after: dict[str, Any], plan: dict[str, Any], *, stage='topology') -> dict[str, Any]:
    if stage not in {'topology', 'geometry'}:
        raise ValueError('unknown transaction audit stage: ' + stage)
    if stage == 'geometry' and not set(plan['targets']) <= set(plan.get('ordinary_placements', {})):
        raise ValueError('complete ordinary target ledger required after legalization')
    before_instances = set(before["instances"])
    after_instances = set(after["instances"])
    ordinary_before = {n for n, v in before["instances"].items() if not is_hbt(v)}
    ordinary_after = {n for n, v in after["instances"].items() if not is_hbt(v)}
    if ordinary_before != ordinary_after:
        raise ValueError("ordinary instance set changed")
    for name in ordinary_before:
        expected = plan["targets"].get(name, before["instances"][name]["master"])
        if after["instances"][name]["master"] != expected:
            raise ValueError(f"unapproved ordinary master change: {name}")
        if stage == 'topology' and name not in plan.get('ordinary_placements', {}):
            old, new = before['instances'][name], after['instances'][name]
            if old['xy'] != new['xy'] or canonical(old['orient']) != canonical(new['orient']):
                raise ValueError('topology changed undeclared ordinary pose: ' + name)
        if name not in plan["targets"] and name not in plan.get('ordinary_placements',{}) and (after["instances"][name]["xy"] != before["instances"][name]["xy"] or after["instances"][name]["orient"] != before["instances"][name]["orient"]):
            raise ValueError(f"unapproved ordinary geometry change before legalization: {name}")
        if name in plan.get('ordinary_placements',{}):
            record=plan['ordinary_placements'][name];old=before['instances'][name];new=after['instances'][name]
            if record.get('before_xy')!=old['xy'] or record.get('before_orient')!=old['orient'] or record.get('xy')!=new['xy'] or record.get('orient')!=new['orient'] or record.get('master')!=new['master']:
                raise ValueError('ordinary recorded placement mismatch: '+name)
            for field in ('dont_touch','sequential','block','module','type'):
                if new.get(field)!=old.get(field):raise ValueError('ordinary metadata changed: '+name)
    touched_nets = {n for edit in plan["edits"] for n in edit["old_nets"] + edit["create_nets"]}
    for name, net in before["nets"].items():
        if name in touched_nets:
            continue
        if name not in after["nets"] or net["sigtype"] != after["nets"][name]["sigtype"] or net["pins"] != after["nets"][name]["pins"]:
            raise ValueError(f"unaffected net changed: {name}")
    touched_hbts = {n for edit in plan["edits"] for n in edit["old_hbts"]}
    repair_records = plan.get("hbt_repair", {})
    planned_hbts = {edit['hbt']['name']: edit['hbt'] for edit in plan['edits'] if edit.get('hbt')}
    expected_hbts = ({n for n, i in before['instances'].items() if is_hbt(i)} - touched_hbts) | set(planned_hbts)
    if {n for n, i in after['instances'].items() if is_hbt(i)} != expected_hbts:
        raise ValueError('HBT instance set differs from topology plan')
    # Affected HBTs may legitimately change direction and physical side nets.
    # Bind those changes to the plan; subsequent geometry repair may only move XY.
    for name, hbt in planned_hbts.items():
        inst = after['instances'][name]
        for field in ('master', 'status', 'module', 'dont_touch'):
            # dbInst_create without parent_module attaches new instances to the
            # native top module. An unspecified plan module is not an empty
            # module requirement. Geometry readback later binds the actual
            # audited topology module exactly.
            if field == 'module' and not hbt.get('module') and name not in before['instances']:
                continue
            expected = 'PLACED' if field == 'status' and name in repair_records else hbt[field]
            if inst.get(field, '' if field == 'module' else False) != expected:
                raise ValueError('planned HBT signature mismatch: ' + name + '/' + field)
        if canonical(inst['orient']) != canonical(hbt['orient']):
            raise ValueError('planned HBT orientation mismatch: ' + name)
        xy = repair_records.get(name, {}).get('after_xy', hbt['xy'])
        width, height = dimensions(after['masters'][hbt['master']], hbt['orient'])
        if inst['xy'] != xy or inst['box'] != [xy[0], xy[1], xy[0]+width, xy[1]+height]:
            raise ValueError('planned HBT geometry mismatch: ' + name)
        for pin, side in (('BOT', 'bottom'), ('TOP', 'upper')):
            actual = after.get('hbt_pins', {}).get(name, {}).get(pin)
            io = after['masters'][hbt['master']]['pins'][pin]['io']
            if actual != {'io': io, 'net': hbt[side]}:
                raise ValueError('planned HBT side mismatch: ' + name + '/' + pin)
    actual_pins = {}
    for net_name, net in after['nets'].items():
        for pin in net['pins']:
            if pin['kind'] == 'I':
                key = (pin['name'], pin['pin'])
                if key in actual_pins:
                    raise ValueError('instance pin connected more than once: ' + repr(key))
                actual_pins[key] = (net_name, pin['io'])
    for edit in plan['edits']:
        for pin in edit['reconnect']:
            if actual_pins.get((pin['name'], pin['pin'])) != (pin['target_net'], pin['io']):
                raise ValueError('ordinary reconnection differs from plan: ' + pin['name'] + '/' + pin['pin'])
        if edit.get('hbt'):
            hbt = edit['hbt']
            for pin, side in (('BOT', 'bottom'), ('TOP', 'upper')):
                io = after['masters'][hbt['master']]['pins'][pin]['io']
                if actual_pins.get((hbt['name'], pin)) != (hbt[side], io):
                    raise ValueError('HBT net incidence differs from plan: ' + hbt['name'])
    for name, inst in before["instances"].items():
        if not is_hbt(inst) or name in touched_hbts:
            continue
        if name in repair_records:
            expected = dict(inst)
            expected["xy"] = repair_records[name]["after_xy"]
            dx = expected["xy"][0] - inst["xy"][0]
            dy = expected["xy"][1] - inst["xy"][1]
            expected["box"] = [inst["box"][0]+dx, inst["box"][1]+dy, inst["box"][2]+dx, inst["box"][3]+dy]
            if after["instances"].get(name) != expected:
                raise ValueError(f"unapproved local HBT repair change: {name}")
            if after.get("hbt_pins", {}).get(name) != before.get("hbt_pins", {}).get(name):
                raise ValueError(f"local HBT repair changed connectivity: {name}")
            continue
        if after["instances"].get(name) != inst:
            raise ValueError(f"unaffected HBT changed: {name}")
    return {
        "passed": True, "ordinary_instance_set_equal": True, "only_approved_master_changes": True,
        "unaffected_nets_equal": True, "unaffected_hbts_equal": True,
        "deleted_instances": sorted(before_instances - after_instances),
        "created_instances": sorted(after_instances - before_instances),
        "touched_components": [e["component"] for e in plan["edits"]],
        "recorded_hbt_repairs": sorted(repair_records),
    }
