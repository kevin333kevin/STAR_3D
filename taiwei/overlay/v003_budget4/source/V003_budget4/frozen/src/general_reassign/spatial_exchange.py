"""Bounded pre-route joint tier and local-space proposals.

The generator consumes only the fixed-B inventory and current-invocation early
path descriptors.  A descriptor binds an exact ordinary placement certificate;
the native transaction must consume that certificate rather than rerun packing.
"""
from copy import deepcopy
from itertools import combinations
import resource
import time

from .common import digest
from .inventory import HBT_MASTERS, component_groups, is_hbt, tier
from .placement import rect_overlap
from .row_pack import legalize as legalize_rows
from .topology import paired_master


def _bounded(options, key, default, ceiling):
    value = int(options.get(key, default))
    if value < 1 or value > ceiling:
        raise ValueError(f"{key} must be in [1,{ceiling}]")
    return value


def plan_identity(targets, placements):
    """Identity includes geometry, so equal tier maps may remain alternatives."""
    pose = {name: {key: deepcopy(record[key]) for key in ("master", "xy", "orient")}
            for name, record in sorted(placements.items())}
    return digest({"targets": dict(sorted(targets.items())), "ordinary_pose": pose})


def _movable(data, eligible, protected, suffixes):
    result = {}
    for name in sorted(set(eligible) - set(protected)):
        inst = data["instances"].get(name)
        if (not inst or is_hbt(inst) or inst.get("block") or inst.get("sequential")
                or inst.get("dont_touch") or inst.get("status") in {"LOCKED", "FIRM", "COVER"}):
            continue
        destination = paired_master(inst["master"], suffixes)
        if destination and destination in data["masters"] and destination != inst["master"]:
            result[name] = destination
    return result


def _box_distance(a, b):
    dx = max(a[0] - b[2], b[0] - a[2], 0)
    dy = max(a[1] - b[3], b[1] - a[3], 0)
    return dx + dy


def _destination_box(data, name, master):
    inst = data["instances"][name]
    model = data["masters"][master]
    # This is a donor-query envelope only.  The row legalizer chooses and
    # validates the eventual orientation and dimensions.
    return [inst["xy"][0], inst["xy"][1],
            inst["xy"][0] + int(model["width"]),
            inst["xy"][1] + int(model["height"])]


def _donors(data, targets, movable, suffixes, radius_dbu, limit):
    ranked = {}
    for target, destination_master in targets.items():
        destination_tier = tier(destination_master, suffixes)
        envelope = _destination_box(data, target, destination_master)
        for name, paired in movable.items():
            if name in targets or tier(data["instances"][name]["master"], suffixes) != destination_tier:
                continue
            box = data["instances"][name]["box"]
            distance = _box_distance(envelope, box)
            if distance > radius_dbu:
                continue
            key = (not rect_overlap(envelope, box), distance,
                   abs(data["instances"][target]["xy"][1] - data["instances"][name]["xy"][1]), name)
            if name not in ranked or key < ranked[name][0]:
                ranked[name] = (key, paired)
    return [(name, paired) for name, (_, paired) in sorted(ranked.items(), key=lambda item: item[1][0])[:limit]]


def _capacity_ok(data, targets, suffixes, fractions):
    core = data["core"]
    core_area = max(1, (core[2] - core[0]) * (core[3] - core[1]))
    before = {"upper": 0, "bottom": 0}
    for inst in data["instances"].values():
        side = tier(inst["master"], suffixes)
        if side and not is_hbt(inst):
            box = inst["box"]
            before[side] += max(0, box[2] - box[0]) * max(0, box[3] - box[1])
    after = dict(before)
    for name, master in targets.items():
        inst = data["instances"][name]
        source, destination = tier(inst["master"], suffixes), tier(master, suffixes)
        old_box = inst["box"]
        old_area = max(0, old_box[2] - old_box[0]) * max(0, old_box[3] - old_box[1])
        model = data["masters"][master]
        after[source] -= old_area
        after[destination] += int(model["width"]) * int(model["height"])
    for side, fraction in fractions.items():
        limit = core_area * float(fraction)
        if after[side] > limit + 1e-9 and after[side] > before[side] + 1e-9:
            return False
    return True


def _topology_adjacency(data):
    groups = {group["key"]: {pin["name"] for pin in group["endpoints"] if pin["kind"] == "I"}
              for group in component_groups(data)}
    adjacent = {key: set() for key in groups}
    incidence = {}
    for key, cells in groups.items():
        for cell in cells:
            incidence.setdefault(cell, []).append(key)
    for keys in incidence.values():
        keys = sorted(set(keys))
        for index, left in enumerate(keys):
            for right in keys[index + 1:]:
                adjacent[left].add(right)
                adjacent[right].add(left)
    return adjacent


def _electrical_regions(data, descriptors, max_regions, max_electrical, alternatives_per_region):
    """Select distinct components fairly across native stage-exposure lanes."""
    adjacency = _topology_adjacency(data)
    by_component = {}
    component_order = []
    for descriptor in descriptors:
        component = descriptor.get("joint_partition_evidence", {}).get("logical_component")
        if component is None:
            component = "candidate:" + descriptor["candidate_id"]
        if component not in by_component:
            component_order.append(component)
            by_component[component] = []
        by_component[component].append(descriptor)
    lanes = {}
    for component in component_order:
        lane = by_component[component][0].get("joint_partition_evidence", {}).get(
            "window_selection_lane", "coverage")
        lanes.setdefault(lane, []).append(component)
    lane_order = [lane for lane in ("wns", "weighted_stage", "coverage", "coverage_fill") if lane in lanes]
    lane_order.extend(lane for lane in lanes if lane not in lane_order)
    selected = []
    cursors = dict.fromkeys(lane_order, 0)
    while len(selected) < max_regions:
        advanced = False
        for lane in lane_order:
            cursor = cursors[lane]
            if cursor < len(lanes[lane]):
                selected.append(lanes[lane][cursor])
                cursors[lane] += 1
                advanced = True
                if len(selected) >= max_regions:
                    break
        if not advanced:
            break
    output = []
    for component in selected:
        rows = [row for row in by_component[component]
                if 0 < len(row["targets"]) <= max_electrical]
        classes = {}
        for row in rows:
            evidence = row.get("joint_partition_evidence", {})
            category = (bool(evidence.get("driver_moved")), evidence.get("receiver_subset", "unknown"))
            classes.setdefault(category, []).append(row)
        alternatives = []
        keys = sorted(classes, key=repr)
        while keys and len(alternatives) < alternatives_per_region:
            live = []
            for key in keys:
                bucket = classes[key]
                if bucket:
                    row = bucket.pop(0)
                    alternatives.append((row, [row]))
                if bucket:
                    live.append(key)
                if len(alternatives) >= alternatives_per_region:
                    break
            keys = live
        if not alternatives:
            continue
        descriptor = alternatives[0][0]
        for neighbor in sorted(adjacency.get(component, ())):
            other_rows = by_component.get(neighbor, ())
            if not other_rows:
                continue
            other = other_rows[0]
            merged = dict(descriptor["targets"])
            conflict = any(name in merged and merged[name] != master for name, master in other["targets"].items())
            merged.update(other["targets"])
            if not conflict and 1 < len(merged) <= max_electrical:
                seed = deepcopy(descriptor)
                seed["targets"] = merged
                seed["lane_score"] = float(descriptor.get("lane_score", 0)) + float(other.get("lane_score", 0))
                alternatives.append((seed, [descriptor, other]))
                break
        output.append({"component": component,
                       "lane": descriptor.get("joint_partition_evidence", {}).get(
                           "window_selection_lane", "coverage"),
                       "alternatives": alternatives[:alternatives_per_region]})
    return output


def _planned(data, targets, suffixes, protected, displacement_cap_um, ordinary_options):
    instances = dict(data["instances"])
    for name, master in targets.items():
        instances[name] = {**instances[name], "master": master}
    topology = {**data, "instances": instances}
    result = legalize_rows(
        data, topology, targets, suffixes=suffixes,
        displacement_cap_um=displacement_cap_um,
        search_radius_um=float(ordinary_options.get("search_radius_um", 50)),
        protected=protected,
        max_neighbor_cells=int(ordinary_options.get("max_neighbor_cells", 64)),
        max_rows=int(ordinary_options.get("max_rows", 32)),
        allow_reorientation=bool(ordinary_options.get("allow_reorientation", True)),
    )
    return result


def generate_spatial_exchange_descriptors(data, electrical_descriptors, *, eligible,
        protected, suffixes, capacity_fraction, displacement_cap_um, options,
        ordinary_options=None):
    """Bind electrical partitions to explicit, bounded local exchange plans."""
    max_regions = _bounded(options, "max_regions", 8, 64)
    max_electrical = _bounded(options, "max_electrical_cells", 6, 12)
    max_exchange = _bounded(options, "max_exchange_cells", 6, 12)
    max_cells = _bounded(options, "max_cells", 12, 24)
    state_cap = _bounded(options, "state_cap", 32768, 262144)
    plan_cap = _bounded(options, "descriptor_cap", 32, 512)
    variants = _bounded(options, "variants_per_region", 4, 32)
    seconds = float(options.get("cpu_seconds", 30))
    if not 0 < seconds <= 120:
        raise ValueError("cpu_seconds must be in (0,120]")
    ordinary_options = ordinary_options or {}
    memory_mib = int(options.get("additional_memory_mib", 512))
    if memory_mib < 64 or memory_mib > 2048:
        raise ValueError("additional_memory_mib must be in [64,2048]")
    peak_rss_start_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    movable = _movable(data, eligible, protected, suffixes)
    radius_dbu = round(float(options.get("donor_radius_um", 50)) * int(data["dbu"]))
    regions = _electrical_regions(data, electrical_descriptors, max_regions,
                                  max_electrical, variants)
    started = time.monotonic()
    emitted, seen = [], set()
    states = 0
    failures = {"capacity": 0, "placement": 0, "bounds": 0}
    region_counts = {region["component"]: 0 for region in regions}
    # Round robin gives every distinct component/lane a real host-plan chance
    # before any component consumes a second plan slot.
    for round_index in range(variants):
      for region in regions:
        current_peak_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if (len(emitted) >= plan_cap or states >= state_cap or time.monotonic() - started >= seconds
                or current_peak_kib - peak_rss_start_kib > memory_mib * 1024):
            break
        alternatives = region["alternatives"]
        seed, sources = alternatives[round_index % len(alternatives)]
        base_targets = dict(seed["targets"])
        donor_rows = _donors(data, base_targets, movable, suffixes, radius_dbu, max_exchange)
        singles = [(row,) for row in donor_rows]
        pairs = list(combinations(donor_rows, 2))
        if round_index == 1:
            choices = [tuple()] + singles + pairs
        elif round_index == 2:
            choices = pairs + singles + [tuple()]
        else:
            choices = singles + [tuple()] + pairs
        if round_index > 2 and singles:
            shift = min(round_index - 1, len(singles) - 1)
            choices = singles[shift:] + singles[:shift] + [tuple()] + pairs
        # Bound a failed region/variant to two legalization calls so a dense
        # first component cannot consume all host time before other lanes.
        attempts_this_slot = 0
        for chosen in choices:
            if (attempts_this_slot >= 2 or len(emitted) >= plan_cap or states >= state_cap
                    or time.monotonic() - started >= seconds):
                break
            attempts_this_slot += 1
            states += 1
            targets = dict(base_targets)
            targets.update(chosen)
            if len(targets) > max_cells:
                failures["bounds"] += 1
                continue
            if not _capacity_ok(data, targets, suffixes, capacity_fraction):
                failures["capacity"] += 1
                continue
            try:
                placement = _planned(data, targets, suffixes, set(protected),
                                     displacement_cap_um, ordinary_options)
            except (ValueError, RuntimeError):
                failures["placement"] += 1
                continue
            if len(placement["placements"]) > max_cells:
                failures["bounds"] += 1
                continue
            identity = plan_identity(targets, placement["placements"])
            if identity in seen:
                continue
            seen.add(identity)
            source_components = [row.get("joint_partition_evidence", {}).get("logical_component")
                                 for row in sources]
            spatial_donors = [name for name, _ in chosen]
            evidence = deepcopy(seed.get("joint_partition_evidence", {}))
            evidence.update({
                "mechanism": "joint_partition_with_local_spatial_exchange",
                "source_components": source_components,
                "component_count": len(sources),
                "electrical_targets": sorted(base_targets),
                "spatial_donors": spatial_donors,
                "spatial_donor_selected_without_capacity_excess": bool(spatial_donors)
                    and _capacity_ok(data, base_targets, suffixes, capacity_fraction),
                "explicit_plan_consumption_required": True,
                "ordinary_plan_identity": identity,
                "planned_ordinary_cells": len(placement["placements"]),
                "planned_collateral_cells": len(placement["ordinary_repair"]),
                "state_ordinal": states,
                "capacity_compensation_pending": False,
                "complete_native_transaction_required": True,
            })
            certificate = {
                "schema": "general_reassign_explicit_ordinary_plan_v1",
                "reference": "fixed_B",
                "identity": identity,
                "placements": deepcopy(placement["placements"]),
                "repair_steps": deepcopy(placement["repair_steps"]),
                "solver": {
                    "family": "bounded_local_spatial_exchange",
                    "state_ordinal": states,
                    "max_states": state_cap,
                    "max_cells": max_cells,
                    "max_exchange_cells": max_exchange,
                    "undeclared_cells_fixed": True,
                    "same_tier_collateral_is_explicit_in_certificate": True,
                    "placement_engine": "existing_bounded_local_row_pack",
                    "tier_donor_enumeration": "zero_one_or_two_nearby_opposite_tier_cells",
                    "same_map_different_pose_preserved": True,
                },
            }
            value = {
                "family": "joint_partition",
                "targets": dict(sorted(targets.items())),
                "lane": seed.get("lane", "wns"),
                "lane_score": seed.get("lane_score", 0),
                "source": "current_invocation_native_early_paths_and_fixed_B_geometry",
                "rationale": "joint electrical tier partition with a certified local spatial exchange",
                "joint_partition_evidence": evidence,
                "explicit_ordinary_plan": certificate,
            }
            token = digest(value)
            emitted.append({**value, "candidate_id": "c_" + token[:20], "descriptor_digest": token})
            region_counts[region["component"]] += 1
            break
      else:
        continue
      break
    diagnostics = {
        "schema": "general_reassign_spatial_exchange_generation_v1",
        "descriptors": emitted,
        "states_expanded": states,
        "state_cap": state_cap,
        "plan_cap": plan_cap,
        "elapsed_seconds": time.monotonic() - started,
        "cpu_seconds_cap": seconds,
        "deadline_semantics": "checked_between_bounded_row_pack_attempts; inventory/path preprocessing excluded",
        "additional_memory_mib_cap": memory_mib,
        "peak_rss_start_kib": peak_rss_start_kib,
        "peak_rss_end_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "memory_cap_checked_between_attempts": True,
        "failures": failures,
        "regions_selected": [{"logical_component": region["component"], "lane": region["lane"],
                              "electrical_alternatives": len(region["alternatives"]),
                              "plans_emitted": region_counts[region["component"]]}
                             for region in regions],
        "uses_design_name": False,
        "uses_routed_metrics": False,
        "capacity_donors_appended_later": False,
    }
    return diagnostics
