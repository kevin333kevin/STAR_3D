"""Fresh-B inverse-Liberty receiver partitions with fixed drivers.

This module generates four matched coverage/load-budget pairs before native
measurement.  Electrical quantities are explicitly hypothetical; complete
native GRT/STA and the existing final route protocol remain authoritative.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

from .common import digest
from .inventory import component_groups, is_hbt, tier
from .joint_row_assignment import _domains as _row_domains
from .load_budget_helper import evaluate_context, interpolate
from .native_repair import build_descriptor
from .topology import paired_master


SLOTS = ("C0", "L0", "C1", "L1", "C2", "L2", "C3", "L3")


class HostBudgetExceeded(RuntimeError):
    def __init__(self, resource, observed, cap):
        super().__init__(f"{resource}={observed} exceeds host cap {cap}")
        self.resource = resource
        self.observed = int(observed)
        self.cap = int(cap)


def _bounded(options, key, default, ceiling):
    value = int(options.get(key, default))
    if value < 1 or value > ceiling:
        raise ValueError(f"{key} must be in [1,{ceiling}]")
    return value


def _failure(slot, reason, detail=None):
    value = {
        "family": "load_budget_partition", "targets": {},
        "lane": "wns" if slot in {"C0", "L0", "C1", "L1"} else "tns",
        "lane_score": 0.0,
        "source": "current_invocation_fresh_B_load_budget_domain",
        "rationale": "charged bounded load-budget host failure",
        "load_budget_evidence": {
            "schema": "general_reassign_load_budget_evidence_v1",
            "slot": slot, "context": int(slot[1]),
            "role": "coverage_control" if slot[0] == "C" else "inverse_load",
            "fixed_B_reconstruction": True,
            "same_invocation_routed_feedback": False,
            "hypothetical_model_is_not_native_timing": True,
        },
        "host_failure": {
            "reason": reason, "detail": detail,
            "consumes_attempt": True,
            "bounded_failure_not_impossibility": True,
        },
    }
    token = digest(value)
    return {**value, "candidate_id": "c_" + token[:20],
            "descriptor_digest": token}


def _run_helper(request, *, memory_mib, cpu_seconds, wall_seconds,
                max_io_bytes):
    helper = Path(__file__).with_name("load_budget_helper.py")
    if not Path("/usr/bin/prlimit").exists():
        raise RuntimeError("/usr/bin/prlimit is required")
    with tempfile.TemporaryDirectory(prefix="load_budget_") as directory:
        source = Path(directory) / "request.json"
        destination = Path(directory) / "result.json"
        encoded = json.dumps(request, separators=(",", ":"))
        if len(encoded.encode()) > int(max_io_bytes):
            raise HostBudgetExceeded("helper_input_bytes", len(encoded.encode()),
                                     int(max_io_bytes))
        source.write_text(encoded)
        command = ["/usr/bin/prlimit", f"--as={int(memory_mib) * 2**20}",
                   f"--cpu={int(cpu_seconds)}", "--", sys.executable,
                   "-m", "general_reassign.load_budget_helper",
                   str(source), str(destination)]
        environment = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[1])}
        try:
            completed = subprocess.run(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, text=True, timeout=float(wall_seconds),
                check=False, env=environment)
        except subprocess.TimeoutExpired as exc:
            raise HostBudgetExceeded("helper_wall_seconds",
                                     int(wall_seconds) + 1,
                                     int(wall_seconds)) from exc
        if completed.returncode == 73:
            cap = int(memory_mib) * 2**20
            raise HostBudgetExceeded("helper_address_space_bytes", cap + 1, cap)
        if completed.returncode < 0 and -completed.returncode in {
                signal.SIGXCPU, signal.SIGKILL}:
            raise HostBudgetExceeded("helper_cpu_seconds",
                                     int(cpu_seconds) + 1, int(cpu_seconds))
        if completed.returncode != 0 or not destination.exists():
            detail = (completed.stderr or "").strip()[-2048:]
            raise RuntimeError(
                f"load-budget helper failed rc={completed.returncode}: {detail}")
        if destination.stat().st_size > int(max_io_bytes):
            raise HostBudgetExceeded("helper_output_bytes",
                                     destination.stat().st_size,
                                     int(max_io_bytes))
        return json.loads(destination.read_text())


def _checked_library_bytes(paths, cap):
    total = 0
    for item in paths:
        path = Path(item)
        if not path.is_file():
            raise RuntimeError(f"load-budget Liberty input unavailable: {path}")
        total += path.stat().st_size
        if total > cap:
            raise HostBudgetExceeded("model_library_bytes", total, cap)
    return total


def _pin_name(point):
    value = point.get("pin", "")
    return value.rsplit("/", 1)[1] if "/" in value else value


def _instance_name(point):
    value = point.get("pin", "")
    return value.rsplit("/", 1)[0] if "/" in value else None


def _cap_query(master, pin):
    value = {"master": master, "pin": pin, "transition": None}
    return {**value, "query_id": "cap_" + digest(value)[:20]}


def _hbt_inputs(data, suffixes):
    result = {}
    for name, instance in data["instances"].items():
        if not is_hbt(instance):
            continue
        for net_name in data.get("hbt_pins", {}).get(name, {}).values():
            physical = net_name.get("net")
            if physical not in data["nets"]:
                continue
            hbt_pin = next((pin for pin in data["nets"][physical]["pins"]
                            if pin["kind"] == "I" and pin["name"] == name
                            and pin.get("io") == "INPUT"), None)
            driver = next((pin for pin in data["nets"][physical]["pins"]
                           if pin.get("io") == "OUTPUT"
                           and pin["kind"] == "I"
                           and not is_hbt(data["instances"].get(
                               pin["name"], {}))), None)
            if hbt_pin is None or driver is None:
                continue
            driver_tier = tier(data["instances"][driver["name"]]["master"],
                               suffixes)
            record = (instance["master"], hbt_pin["pin"])
            if driver_tier in result and result[driver_tier] != record:
                result[driver_tier] = None
            else:
                result[driver_tier] = record
    return result


def _domain(data, paths, endpoint_slacks, *, suffixes, eligible, protected,
            limits):
    if len(data["instances"]) > limits["max_inventory_instances"]:
        raise HostBudgetExceeded("inventory_instances", len(data["instances"]),
                                 limits["max_inventory_instances"])
    if len(data.get("rows", ())) > limits["max_rows"]:
        raise HostBudgetExceeded("rows", len(data.get("rows", ())),
                                 limits["max_rows"])
    if len(data["nets"]) > limits["max_nets"]:
        raise HostBudgetExceeded("nets", len(data["nets"]), limits["max_nets"])
    net_pins = sum(len(net.get("pins", ())) for net in data["nets"].values())
    if net_pins > limits["max_net_pins"]:
        raise HostBudgetExceeded("net_pins", net_pins,
                                 limits["max_net_pins"])
    if len(endpoint_slacks) > limits["max_endpoint_table"]:
        raise HostBudgetExceeded("endpoint_table", len(endpoint_slacks),
                                 limits["max_endpoint_table"])
    if len(paths) > limits["max_input_paths"]:
        raise HostBudgetExceeded("input_paths", len(paths),
                                 limits["max_input_paths"])
    groups = component_groups(data)
    if len(groups) > limits["max_component_groups"]:
        raise HostBudgetExceeded("component_groups", len(groups),
                                 limits["max_component_groups"])
    terminals = sum(len(group["endpoints"]) for group in groups)
    if terminals > limits["max_component_terminals_total"]:
        raise HostBudgetExceeded("component_terminals", terminals,
                                 limits["max_component_terminals_total"])
    endpoint_group = {}
    groups_by_name = defaultdict(set)
    supported_groups = {}
    for group in groups:
        if len(group["endpoints"]) > limits["component_terminal_cap"]:
            continue
        supported_groups[group["key"]] = group
        for endpoint in group["endpoints"]:
            endpoint_group[(endpoint["kind"], endpoint["name"],
                            endpoint.get("pin", ""))] = group
            if endpoint["kind"] == "I":
                groups_by_name[endpoint["name"]].add(group["key"])
    hbt_inputs = _hbt_inputs(data, suffixes)
    raw = {}
    retained_paths = sorted(
        (path for path in paths if path.get("mode") == "max"
         and path.get("endpoint") in endpoint_slacks
         and math.isfinite(float(endpoint_slacks[path["endpoint"]]))
         and float(endpoint_slacks[path["endpoint"]]) < 0),
        key=lambda path: (float(endpoint_slacks[path["endpoint"]]),
                          path.get("endpoint", "")))[:limits[
                              "max_representative_paths"]]
    stage_count = 0
    for path in retained_paths:
        stages = []
        for left, right in zip(path.get("points", ()), path.get("points", ())[1:]):
            name = _instance_name(right)
            if (name is None or name != _instance_name(left)
                    or right.get("load_ff") is None
                    or not math.isfinite(float(right["load_ff"]))):
                continue
            pin = _pin_name(right)
            group = endpoint_group.get(("I", name, pin))
            if group is None or group["key"] not in supported_groups:
                continue
            drivers = [row for row in group["endpoints"]
                       if row.get("io") == "OUTPUT"]
            if (len(drivers) != 1 or drivers[0]["kind"] != "I"
                    or drivers[0]["name"] != name
                    or drivers[0].get("pin") != pin
                    or any(row["kind"] == "B" for row in group["endpoints"])):
                continue
            stages.append((left, right, group))
        if not stages:
            continue
        debt = max(0.0, -float(endpoint_slacks[path["endpoint"]]))
        request = 0.20 * debt / len(stages)
        for left, right, group in stages:
            if stage_count >= limits["max_path_stages"]:
                break
            stage_count += 1
            name = _instance_name(right)
            driver_master = data["instances"][name]["master"]
            driver_tier = tier(driver_master, suffixes)
            key = (name, _pin_name(left), _pin_name(right),
                   right["polarity"], round(float(left["slew_ns"]), 12),
                   round(float(right["load_ff"]), 12))
            record = raw.setdefault(key, {
                "driver": name, "master": driver_master,
                "input_pin": _pin_name(left), "output_pin": _pin_name(right),
                "output_transition": right["polarity"],
                "input_slew_ns": float(left["slew_ns"]),
                "native_output_load_ff": float(right["load_ff"]),
                "native_cell_increment_ns": float(right["delay_ns"]),
                "driver_tier": driver_tier, "group_key": group["key"],
                "group": group, "endpoint_requests": {}, "groups": set(),
            })
            endpoint = path["endpoint"]
            record["endpoint_requests"][endpoint] = max(
                request, record["endpoint_requests"].get(endpoint, 0.0))
            record["groups"].add(path.get("group", ""))
        if stage_count >= limits["max_path_stages"]:
            break
    ordered = sorted(raw.values(), key=lambda row: (
        -(row["native_output_load_ff"]
          * max(0.0, row["native_cell_increment_ns"])
          * sum(row["endpoint_requests"].values())),
        -len(row["endpoint_requests"]), row["driver"], row["output_pin"]))
    ordered = ordered[:limits["max_atlas_outputs"]]
    arc_queries = []
    cap_queries = {}
    for row in ordered:
        query = {
            "master": row["master"], "input_pin": row["input_pin"],
            "output_pin": row["output_pin"],
            "output_transition": row["output_transition"],
            "input_slew_ns": row["input_slew_ns"],
            "native_output_load_ff": row["native_output_load_ff"],
        }
        query["query_id"] = "arc_" + digest(query)[:20]
        row["arc_query_id"] = query["query_id"]
        arc_queries.append(query)
        hbt = hbt_inputs.get(row["driver_tier"])
        if hbt:
            q = _cap_query(*hbt)
            cap_queries[q["query_id"]] = q
            row["hbt_cap_query_id"] = q["query_id"]
        receivers = []
        for endpoint in row["group"]["endpoints"]:
            if endpoint.get("io") != "INPUT" or endpoint["kind"] != "I":
                continue
            instance = data["instances"].get(endpoint["name"])
            if instance is None or is_hbt(instance):
                continue
            before_master = instance["master"]
            before_tier = tier(before_master, suffixes)
            before_q = _cap_query(before_master, endpoint["pin"])
            cap_queries[before_q["query_id"]] = before_q
            movable = (endpoint["name"] in eligible
                       and endpoint["name"] not in protected
                       and endpoint["name"] != row["driver"]
                       and not instance.get("sequential")
                       and not instance.get("block")
                       and not instance.get("dont_touch"))
            after_master = None
            after_tier = before_tier
            after_q = before_q
            if movable:
                try:
                    after_master = paired_master(before_master, suffixes)
                except (KeyError, ValueError):
                    movable = False
                if (not after_master or after_master not in data["masters"]
                        or after_master == before_master):
                    movable = False
                else:
                    after_tier = tier(after_master, suffixes)
                    after_q = _cap_query(after_master, endpoint["pin"])
                    cap_queries[after_q["query_id"]] = after_q
            receivers.append({
                "name": endpoint["name"], "pin": endpoint["pin"],
                "before_master": before_master, "after_master": after_master,
                "before_tier": before_tier, "after_tier": after_tier,
                "before_cap_query_id": before_q["query_id"],
                "after_cap_query_id": after_q["query_id"],
                "movable": movable,
            })
        row["receivers"] = receivers
    return {"outputs": ordered, "arc_queries": arc_queries,
            "cap_queries": list(cap_queries.values()),
            "groups_by_name": groups_by_name,
            "path_bounds": {"input_paths": len(paths),
                            "retained_paths": len(retained_paths),
                            "retained_stages": stage_count,
                            "path_cap": limits["max_representative_paths"],
                            "stage_cap": limits["max_path_stages"]},
            "group_counts": {"complete": len(supported_groups),
                             "all": len(groups), "terminals": terminals}}


def _enrich(domain, models, endpoint_slacks, limits):
    caps = models["input_caps_ff"]
    outputs = []
    for raw in domain["outputs"]:
        arc = models["arcs"].get(raw["arc_query_id"], {})
        hbt_cap = caps.get(raw.get("hbt_cap_query_id"))
        if not arc.get("supported") or hbt_cap is None:
            continue
        receivers = []
        complete = True
        for receiver in raw["receivers"]:
            before = caps.get(receiver["before_cap_query_id"])
            after = caps.get(receiver["after_cap_query_id"])
            if before is None or after is None:
                complete = False
                break
            receivers.append({**receiver, "before_cap_ff": before,
                              "after_cap_ff": after})
        if not complete:
            continue
        lower = max(branch["curve"][0][0] for branch in arc["branches"])
        reductions = []
        for branch in arc["branches"]:
            before = interpolate(branch["curve"], raw["native_output_load_ff"])
            after = interpolate(branch["curve"], lower)
            if before is None or after is None:
                reductions = []
                break
            reductions.append(before - after)
        if not reductions:
            continue
        endpoint_debt = {name: max(0.0, -float(endpoint_slacks[name]))
                         for name in raw["endpoint_requests"]}
        output_id = "out_" + digest({
            "driver": raw["driver"], "input": raw["input_pin"],
            "output": raw["output_pin"], "transition": raw["output_transition"],
            "slew": raw["input_slew_ns"], "load": raw["native_output_load_ff"]
        })[:20]
        outputs.append({
            "output_id": output_id, "driver": raw["driver"],
            "driver_master": raw["master"], "driver_tier": raw["driver_tier"],
            "input_pin": raw["input_pin"], "output_pin": raw["output_pin"],
            "output_transition": raw["output_transition"],
            "input_slew_ns": raw["input_slew_ns"],
            "native_output_load_ff": raw["native_output_load_ff"],
            "native_cell_increment_ns": raw["native_cell_increment_ns"],
            "driver_hbt_input_cap_ff": hbt_cap,
            "requested_relief_ns": sum(raw["endpoint_requests"].values()),
            "endpoint_debt_ns": endpoint_debt,
            "endpoint_requests_ns": raw["endpoint_requests"],
            "groups": sorted(raw["groups"]), "group_key": raw["group_key"],
            "branches": arc["branches"], "receivers": receivers,
            "conditional_headroom_ns": min(reductions),
            "conditional_branches_complete": True,
        })
    outputs.sort(key=lambda row: (
        -(row["conditional_headroom_ns"]
          * sum(row["endpoint_debt_ns"].values())),
        -len(row["endpoint_debt_ns"]),
        -row["native_output_load_ff"], row["output_id"]))
    return outputs


def _contexts(outputs, groups_by_name, limits):
    if not outputs:
        return []
    endpoints = sorted({name for row in outputs for name in row["endpoint_debt_ns"]},
                       key=lambda name: (-max(row["endpoint_debt_ns"].get(name, 0)
                                              for row in outputs), name))
    pools = []
    for endpoint in endpoints[:2]:
        pools.append([row for row in outputs if endpoint in row["endpoint_debt_ns"]])
    pools.append(sorted(outputs, key=lambda row: (
        -len(row["endpoint_debt_ns"]),
        -sum(row["endpoint_debt_ns"].values()), row["output_id"])))
    diverse = []
    seen_groups = set()
    for row in outputs:
        token = tuple(row["groups"])
        if token in seen_groups:
            continue
        seen_groups.add(token)
        diverse.append(row)
    pools.append(diverse + outputs)
    while len(pools) < 4:
        pools.append(outputs)
    contexts = []
    signatures = set()
    for index in range(4):
        pool = pools[index]
        chosen = []
        seen_output = set()
        for offset in range(len(outputs) + len(pool)):
            row = (pool + outputs)[(offset + index) % len(pool + outputs)]
            if row["output_id"] in seen_output:
                continue
            chosen.append(row)
            seen_output.add(row["output_id"])
            if len(chosen) >= limits["outputs_per_context"]:
                break
        signature = tuple(sorted(seen_output))
        if signature in signatures and len(outputs) > 1:
            chosen = outputs[index:index + limits["outputs_per_context"]]
            if len(chosen) < limits["outputs_per_context"]:
                chosen += outputs[:limits["outputs_per_context"] - len(chosen)]
            signature = tuple(sorted(row["output_id"] for row in chosen))
        signatures.add(signature)
        drivers = {row["driver"] for row in chosen}
        variable_rows = {}
        for output in chosen:
            debt = sum(output["endpoint_debt_ns"].values())
            for receiver in output["receivers"]:
                if not receiver["movable"] or receiver["name"] in drivers:
                    continue
                row = variable_rows.setdefault(receiver["name"], {
                    "name": receiver["name"], "coverage_debt_ns": 0.0,
                    "load_weight": 0.0,
                    "unknown_incident_components": max(
                        0, len(groups_by_name.get(receiver["name"], ())) - 1),
                })
                row["coverage_debt_ns"] += debt
                row["load_weight"] += abs(
                    float(receiver["before_cap_ff"])
                    - float(receiver["after_cap_ff"])) + float(
                        receiver["before_cap_ff"])
        variables = sorted(variable_rows.values(), key=lambda row: (
            -row["load_weight"] * max(row["coverage_debt_ns"], 1e-12),
            row["unknown_incident_components"], row["name"]))[
                :limits["max_receiver_variables"]]
        allowed = {row["name"] for row in variables}
        for output in chosen:
            for receiver in output["receivers"]:
                receiver["movable_in_context"] = receiver["name"] in allowed
        contexts.append({
            "context": index, "outputs": deepcopy(chosen),
            "variables": variables, "retained_drivers": sorted(drivers),
            "control_size": min(len(variables), (2, 4, 8, 12)[index]),
        })
    return contexts


def _filter_geometry_domains(data, contexts, *, suffixes, protected,
                             displacement_cap_um, options):
    """Remove receiver variables with no bounded target-row domain.

    This is a host feasibility feature, not a placement certificate.  The
    complete joint map still passes through the isolated row solver.
    """
    budget = round(float(displacement_cap_um if displacement_cap_um is not None
                         else options.get("search_radius_um", 50))
                   * int(data["dbu"]))
    rows = int(options.get("geometry_max_rows", 32))
    slots = int(options.get("geometry_max_slots", 32))
    scan = int(options.get("row_scan_cap", 512))
    diagnostics = []
    for context in contexts:
        variables = {}
        for row in context["variables"]:
            name = row["name"]
            variables[name] = {
                "kind": "target",
                "master": paired_master(data["instances"][name]["master"],
                                        suffixes),
            }
        if variables:
            domain, truncation = _row_domains(
                data, variables, suffixes=suffixes,
                protected=set(protected) | set(context["retained_drivers"]),
                budget_dbu=budget, max_rows=rows, max_slots=slots,
                row_scan_cap=scan)
            counts = {row["name"]: len(row["candidates"])
                      for row in domain["variables"]}
        else:
            counts, truncation = {}, {}
        before = len(context["variables"])
        context["variables"] = [
            {**row, "bounded_geometry_domain_size": counts.get(row["name"], 0)}
            for row in context["variables"] if counts.get(row["name"], 0) > 0]
        allowed = {row["name"] for row in context["variables"]}
        for output in context["outputs"]:
            for receiver in output["receivers"]:
                receiver["movable_in_context"] = receiver["name"] in allowed
        diagnostics.append({"context": context["context"],
                            "variables_before": before,
                            "variables_after": len(context["variables"]),
                            "domain_truncation": truncation})
    return diagnostics


def _convert_descriptor(descriptor, *, slot, context, role, intent,
                        groups_by_name, solution):
    original = descriptor.pop("native_repair_evidence", {})
    donors = sorted(original.get("capacity_donors", ()))
    moved = set(descriptor.get("targets", {}))
    rescore = evaluate_context(context, moved)
    affected = sorted({group for name in moved
                       for group in groups_by_name.get(name, ())})
    evidence = {
        "schema": "general_reassign_load_budget_evidence_v1",
        "slot": slot, "context": context["context"], "role": role,
        "electrical_intent": dict(sorted(intent.items())),
        "hard_retained_B_drivers": context["retained_drivers"],
        "capacity_donors": donors,
        "complete_affected_component_ids": affected,
        "conditional_outputs": [{
            "output_id": row["output_id"], "driver": row["driver"],
            "input_pin": row["input_pin"], "output_pin": row["output_pin"],
            "transition": row["output_transition"],
            "requested_relief_ns": row["requested_relief_ns"],
            "conditional_headroom_ns": row["conditional_headroom_ns"],
        } for row in context["outputs"]],
        "pre_capacity_solution": solution,
        "post_capacity_hypothetical_rescore": rescore,
        "donor_components_rescored_when_in_modeled_outputs": True,
        "unmodeled_donor_components_are_unknown": bool(donors),
        "fixed_wire_hypothesis": True,
        "hypothetical_model_is_not_native_timing": True,
        "native_load_slew_and_cell_delay_measurement_required": True,
        "fixed_B_reconstruction": True,
        "same_invocation_routed_feedback": False,
        **{key: value for key, value in original.items()
           if key in {"ordinary_plan_identity", "planned_ordinary_cells",
                      "planned_collateral_cells",
                      "bounded_geometry_failure"}},
    }
    descriptor["family"] = "load_budget_partition"
    descriptor["source"] = "current_invocation_fresh_B_native_load_and_Liberty"
    descriptor["rationale"] = (
        "coverage-matched receiver partition control" if role == "coverage_control"
        else "inverse conditional load-budget receiver partition")
    descriptor["load_budget_evidence"] = evidence
    if descriptor.get("explicit_ordinary_plan"):
        descriptor["explicit_ordinary_plan"]["solver"]["family"] = \
            "bounded_load_budget_joint_rows"
    value = {key: deepcopy(item) for key, item in descriptor.items()
             if key not in {"candidate_id", "descriptor_digest"}}
    token = digest(value)
    descriptor["candidate_id"] = "c_" + token[:20]
    descriptor["descriptor_digest"] = token
    return descriptor


def propose_load_budget_maps(data, path_observations, baseline_paths,
        endpoint_slacks, *, library_paths, suffixes, eligible, protected,
        capacity_fraction, displacement_cap_um, capacity_options, options):
    """Return exactly eight preregistered C/L descriptors and diagnostics."""
    limits = {
        "max_inventory_instances": _bounded(options, "max_inventory_instances", 250000, 250000),
        "max_rows": _bounded(options, "max_rows", 250000, 250000),
        "max_nets": _bounded(options, "max_nets", 250000, 250000),
        "max_net_pins": _bounded(options, "max_net_pins", 1000000, 1000000),
        "max_component_groups": _bounded(options, "max_component_groups", 250000, 250000),
        "max_component_terminals_total": _bounded(options, "max_component_terminals_total", 1000000, 1000000),
        "component_terminal_cap": _bounded(options, "component_terminal_cap", 4096, 4096),
        "max_endpoint_table": _bounded(options, "max_endpoint_table", 250000, 250000),
        "max_input_paths": _bounded(options, "max_input_paths", 10000, 10000),
        "max_representative_paths": _bounded(options, "max_representative_paths", 256, 256),
        "max_path_stages": _bounded(options, "max_path_stages", 16384, 16384),
        "max_atlas_outputs": _bounded(options, "max_atlas_outputs", 128, 128),
        "outputs_per_context": _bounded(options, "outputs_per_context", 6, 6),
        "max_receiver_variables": _bounded(options, "max_receiver_variables", 32, 32),
    }
    helper = {
        "memory_mib": _bounded(options, "helper_memory_mib", 1024, 1024),
        "cpu_seconds": _bounded(options, "helper_cpu_seconds", 60, 60),
        "wall_seconds": float(options.get("helper_wall_seconds", 80)),
        "max_io_bytes": _bounded(options, "max_helper_io_bytes", 67108864, 67108864),
    }
    if not 0 < helper["wall_seconds"] <= 80:
        raise ValueError("helper_wall_seconds must be in (0,80]")
    max_library_bytes = _bounded(
        options, "max_library_bytes", 128 * 2**20, 128 * 2**20)
    solve_limits = {
        "beam_width": _bounded(options, "beam_width", 16, 16),
        "children_per_state": _bounded(options, "children_per_state", 16, 16),
        "states_per_context": _bounded(options, "states_per_context", 8192, 8192),
        "max_receiver_moves": _bounded(options, "max_receiver_moves", 12, 32),
    }
    started = time.monotonic()
    try:
        domain = _domain(data, path_observations, endpoint_slacks,
                         suffixes=suffixes, eligible=set(eligible),
                         protected=set(protected), limits=limits)
        resolved_library_paths = [str(Path(path).resolve())
                                  for path in library_paths]
        checked_library_bytes = _checked_library_bytes(
            resolved_library_paths, max_library_bytes)
        model_request = {
            "schema": "general_reassign_load_budget_model_request_v1",
            "library_paths": resolved_library_paths,
            "arc_queries": domain["arc_queries"],
            "cap_queries": domain["cap_queries"],
            "limits": {"max_library_bytes": max_library_bytes},
        }
        helper_started = time.monotonic()
        phase_helper = {**helper,
                        "cpu_seconds": max(1, helper["cpu_seconds"] // 2),
                        "wall_seconds": min(40.0, helper["wall_seconds"])}
        models = _run_helper(model_request, **phase_helper)
        model_helper_elapsed = time.monotonic() - helper_started
        outputs = _enrich(domain, models, endpoint_slacks, limits)
        contexts = _contexts(outputs, domain["groups_by_name"], limits)
        geometry_domains = _filter_geometry_domains(
            data, contexts, suffixes=suffixes, protected=set(protected),
            displacement_cap_um=displacement_cap_um, options=options)
        if len(contexts) != 4:
            descriptors = [_failure(slot, "four load contexts unavailable")
                           for slot in SLOTS]
            return descriptors, {"schema": "general_reassign_load_budget_diagnostics_v1",
                "status": "insufficient_contexts", "slots": len(descriptors),
                "supported_outputs": len(outputs), "native_calls": 0}
        solve_request = {
            "schema": "general_reassign_load_budget_solve_request_v1",
            "contexts": contexts, "limits": solve_limits,
        }
        remaining_wall = helper["wall_seconds"] - model_helper_elapsed
        if remaining_wall <= 0:
            raise HostBudgetExceeded("helper_cumulative_wall_seconds",
                                     int(model_helper_elapsed) + 1,
                                     int(helper["wall_seconds"]))
        solve_helper = {**helper,
                        "cpu_seconds": max(1, helper["cpu_seconds"]
                                           - phase_helper["cpu_seconds"]),
                        "wall_seconds": min(40.0, remaining_wall)}
        solved = _run_helper(solve_request, **solve_helper)
    except HostBudgetExceeded as exc:
        detail = {"resource": exc.resource, "observed": exc.observed,
                  "cap": exc.cap}
        descriptors = [_failure(slot, "load-budget host cap exhausted", detail)
                       for slot in SLOTS]
        return descriptors, {"schema": "general_reassign_load_budget_diagnostics_v1",
            "status": "host_cap_exhausted", "host_failure": detail,
            "slots": len(descriptors), "native_calls": 0}

    by_context = {row["context"]: row for row in solved["contexts"]}
    descriptors = []
    attempted_maps = set()
    geometry_alternatives = _bounded(
        options, "geometry_alternatives_per_load_slot", 2, 2)
    geometry_options = {
        "max_targets": _bounded(options, "max_targets", 40, 40),
        "max_collateral": _bounded(options, "max_collateral", 8, 8),
        "max_rows": _bounded(options, "geometry_max_rows", 12, 32),
        "max_slots": _bounded(options, "geometry_max_slots", 8, 32),
        "row_scan_cap": _bounded(options, "row_scan_cap", 128, 512),
        "state_cap_per_seed": _bounded(options, "geometry_states_per_member", 4096, 32768),
        "solutions_per_seed": 1,
        "helper_wall_seconds": float(options.get("geometry_helper_wall_seconds", 5)),
        "helper_cpu_seconds": _bounded(options, "geometry_helper_cpu_seconds", 4, 8),
        "helper_memory_mib": _bounded(options, "geometry_helper_memory_mib", 256, 512),
        "max_helper_io_bytes": _bounded(options, "geometry_max_helper_io_bytes", 16777216, 67108864),
        "search_radius_um": float(options.get("search_radius_um", 50)),
    }
    for slot in SLOTS:
        index = int(slot[1])
        role = "coverage_control" if slot[0] == "C" else "inverse_load"
        context = contexts[index]
        solution = by_context.get(index, {})
        if slot[0] == "C":
            variants = [{"map": solution.get("control_map", []),
                         "source": "coverage_control"}]
            build_limit = 1
        else:
            variants = list(solution.get("load_alternatives", ()))[:16]
            if not variants:
                variants = [{"map": solution.get("load_map", []),
                             "source": "inverse_load_best"}]
            build_limit = geometry_alternatives
        descriptor = None
        attempts = []
        last_built = None
        last_intent = None
        last_solution = solution
        for variant_index, variant in enumerate(variants):
            intent = {}
            for name in variant.get("map", ()):
                try:
                    intent[name] = paired_master(
                        data["instances"][name]["master"], suffixes)
                except (KeyError, ValueError):
                    intent = {}
                    break
            key = tuple(sorted(intent.items()))
            if not intent or key in attempted_maps:
                continue
            if len(attempts) >= build_limit:
                break
            attempted_maps.add(key)
            evidence = {"slot": slot, "context": index, "role": role,
                        "lane": "wns" if index < 2 else "tns",
                        "lane_score": sum(sum(row["endpoint_debt_ns"].values())
                                          for row in context["outputs"]),
                        "geometry_variant_index": variant_index,
                        "geometry_variant_limit": build_limit}
            built = build_descriptor(
                data, intent, context["retained_drivers"], evidence,
                eligible=set(eligible), protected=set(protected),
                suffixes=suffixes, capacity_fraction=capacity_fraction,
                displacement_cap_um=displacement_cap_um,
                capacity_options=capacity_options, options=geometry_options,
                baseline_endpoints=endpoint_slacks,
                baseline_paths=baseline_paths)
            attempts.append({
                "variant_index": variant_index,
                "intent_digest": digest(dict(sorted(intent.items()))),
                "intent_cells": len(intent),
                "host_failure": built.get("host_failure", {}).get("reason"),
            })
            last_built, last_intent = built, intent
            last_solution = {**solution,
                             "selected_unique_alternative": variant,
                             "bounded_geometry_attempts": attempts}
            if not built.get("host_failure"):
                descriptor = _convert_descriptor(
                    built, slot=slot, context=context, role=role,
                    intent=intent, groups_by_name=domain["groups_by_name"],
                    solution=last_solution)
                break
        if descriptor is None and last_built is not None:
            descriptor = _convert_descriptor(
                last_built, slot=slot, context=context, role=role,
                intent=last_intent, groups_by_name=domain["groups_by_name"],
                solution=last_solution)
        elif descriptor is None:
            descriptor = _failure(
                slot, "empty or duplicate bounded receiver partitions")
        descriptors.append(descriptor)
    diagnostics = {
        "schema": "general_reassign_load_budget_diagnostics_v1",
        "status": "complete", "native_calls": 0,
        "routed_inputs": False, "historical_inputs": False,
        "path_bounds": domain["path_bounds"],
        "component_counts": domain["group_counts"],
        "raw_atlas_outputs": len(domain["outputs"]),
        "supported_atlas_outputs": len(outputs),
        "conditional_support_fraction": (len(outputs) / len(domain["outputs"])
                                           if domain["outputs"] else 0.0),
        "model_library_bytes": models.get("library_bytes"),
        "checked_model_library_bytes": checked_library_bytes,
        "contexts": [{"context": row["context"],
                      "outputs": len(row["outputs"]),
                      "variables": len(row["variables"]),
                      "retained_drivers": len(row["retained_drivers"])}
                     for row in contexts],
        "geometry_domain_filter": geometry_domains,
        "slots": [{"slot": row["load_budget_evidence"]["slot"],
                   "candidate_id": row["candidate_id"],
                   "host_failure": bool(row.get("host_failure")),
                   "targets": len(row.get("targets", {}))}
                  for row in descriptors],
        "elapsed_seconds": time.monotonic() - started,
        "helper_limits": {**helper,
                          "cumulative_across_model_and_solve": True,
                          "per_phase_cpu_seconds": phase_helper["cpu_seconds"],
                          "per_phase_wall_seconds": 40.0},
        "geometry_alternatives_per_load_slot": geometry_alternatives,
        "solve_limits": solve_limits,
        "hypothetical_model_is_not_native_timing": True,
    }
    return descriptors, diagnostics
