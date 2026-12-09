"""Host-only endpoint/frontier bulk FM/LNS prototype.

This module is deliberately independent of OpenDB, OpenROAD, native timing,
and the production package.  It consumes normalized observations exported by
the current invocation:

* complete constrained endpoint slack rows;
* a reverse combinational graph whose HBT edges were built from actual HBT
  pin incidence;
* an explicit, verified master-pair map and full master catalog; and
* exact B cell geometry/master areas and declared tier limits.

The coverage and cut scores below are allocation proxies.  They are never a
timing prediction and never authorize a candidate.  A descriptor becomes
``native_ready`` only after the ordinary tier-area check (and any bounded
capacity compensation) succeeds.  HBT legality, topology, placement, RC and
full setup/hold STA remain native transaction gates.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict, deque
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Optional, Sequence, Set, Tuple


def _finite(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _digest(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _bit_count(value: int) -> int:
    """Keep the host prototype usable on the older Python used by the flow."""
    return bin(int(value)).count("1")


def _area(record: Mapping[str, Any], destination: bool = False) -> int:
    if destination:
        if record.get("paired_area_dbu2") is not None:
            return int(record["paired_area_dbu2"])
        width = record.get("paired_width_dbu")
        height = record.get("paired_height_dbu")
    else:
        if record.get("area_dbu2") is not None:
            return int(record["area_dbu2"])
        width = record.get("width_dbu")
        height = record.get("height_dbu")
        if width is None:
            width = record.get("width")
        if height is None:
            height = record.get("height")
    if width is None or height is None:
        return 0
    return max(0, int(width)) * max(0, int(height))


def _xy(record: Mapping[str, Any]) -> Tuple[int, int]:
    xy = record.get("xy", (record.get("x", 0), record.get("y", 0)))
    return int(xy[0]), int(xy[1])


def _is_protected(record: Mapping[str, Any], protected: Set[str], name: str) -> bool:
    return bool(
        name in protected
        or record.get("protected")
        or record.get("sequential")
        or record.get("block")
        or record.get("dont_touch")
        or record.get("is_hbt")
        or record.get("kind") in {"hbt", "sequential", "block", "macro"}
    )


def pair_model_coverage(
    cells: Mapping[str, Mapping[str, Any]],
    pair_map: Mapping[str, str],
    baseline_masters: Iterable[str],
    model_masters: Iterable[str],
    *,
    protected: Iterable[str] = (),
) -> Dict[str, Any]:
    """Classify pair reachability using DB and Liberty/geometry catalogs.

    ``baseline_masters`` contains the full DB master export;
    ``model_masters`` contains the Liberty/geometry catalog.
    """

    protected_set = set(protected)
    baseline_set = set(baseline_masters)
    model_set = set(model_masters)
    status_counts: Dict[str, int] = defaultdict(int)
    records: List[Dict[str, Any]] = []
    movable: List[str] = []
    for name in sorted(cells):
        cell = cells[name]
        if cell.get("is_hbt") or cell.get("kind") == "hbt":
            continue
        master = str(cell.get("master", ""))
        paired = pair_map.get(master)
        if _is_protected(cell, protected_set, name):
            status = "protected_or_sequential"
        elif not paired:
            status = "pair_rule_missing"
        elif paired not in baseline_set:
            # Check the counterpart against the full DB master catalog.
            status = "counterpart_not_in_full_db_catalog"
        elif paired not in model_set:
            status = "counterpart_not_in_verified_model_catalog"
        else:
            status = "covered"
            movable.append(name)
        status_counts[status] += 1
        records.append({"cell": name, "master": master, "paired_master": paired, "status": status})
    return {
        "schema": "endpoint_bulk_pair_model_coverage_v1",
        "ordinary_cell_count": len(records),
        "movable_pair_covered_count": len(movable),
        "status_counts": dict(sorted(status_counts.items())),
        "records": records,
        "movable_cells": movable,
        "model_gap_claim_allowed": False,
        "interpretation": "counterpart_not_in_full_db_catalog is exporter/catalog evidence; only counterpart_not_in_verified_model_catalog is model-catalog evidence",
    }


def residual_debt_rows(
    baseline_rows: Iterable[Mapping[str, Any]],
    candidate_rows: Iterable[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    """Make a fresh residual endpoint stream from two complete STA tables.

    The candidate table is authoritative for the next neighborhood.  No
    improvements are added together: every later bundle is sent back through
    complete native timing.  This helper accepts only endpoint slacks and can
    therefore be fed by the current invocation's placement STA output.
    """

    def collect(rows: Iterable[Mapping[str, Any]]) -> Dict[str, float]:
        result: Dict[str, float] = {}
        for row in rows:
            if row.get("constrained", True) in {False, 0, "0", "false", "False"}:
                continue
            if row.get("mode", "max") not in {"max", "setup", ""}:
                continue
            endpoint = row.get("endpoint", row.get("name"))
            slack = _finite(row.get("slack", row.get("slack_ns")))
            if endpoint is not None and slack is not None:
                key = str(endpoint)
                result[key] = min(result.get(key, float("inf")), slack)
        return result

    before = collect(baseline_rows)
    after = collect(candidate_rows)
    output: List[Dict[str, Any]] = []
    for endpoint in sorted(after):
        candidate_slack = after[endpoint]
        if candidate_slack >= 0:
            continue
        previous_debt = max(0.0, -before.get(endpoint, 0.0))
        residual_debt = -candidate_slack
        output.append({
            "endpoint": endpoint,
            "mode": "max",
            "slack": candidate_slack,
            "reported": False,
            "residual_kind": "new_negative" if endpoint not in before or before[endpoint] >= 0 else "remaining",
            "previous_debt_ns": previous_debt,
            "residual_debt_ns": residual_debt,
            "debt_delta_ns": residual_debt - previous_debt,
            "source": "current_invocation_candidate_placement_sta",
            "residual_is_measured_sta": True,
        })
    return output


def derive_frontiers(
    endpoint_sources: Mapping[str, Iterable[str]],
    predecessors: Mapping[str, Iterable[str]],
    cells: Mapping[str, Mapping[str, Any]],
    pair_map: Mapping[str, str],
    *,
    protected: Iterable[str] = (),
    max_depth: int = 12,
    max_frontier_cells: int = 64,
    max_visited_nodes: Optional[int] = None,
) -> Tuple[Dict[str, Tuple[str, ...]], Dict[str, Any]]:
    """Build bounded eligible frontiers by reverse traversal of actual topology.

    Protected or sequential nodes are traversal stops.  HBT nodes are
    transparent only because the caller supplies a graph made from actual HBT
    side incidence; this function never joins nets by name suffix.  An
    unpaired combinational node is preserved and traversed, allowing an
    upstream paired cell to remain visible without treating the unpaired node
    as movable.
    """

    protected_set = set(protected)
    eligible: Set[str] = set()
    for name, cell in cells.items():
        master = str(cell.get("master", ""))
        if not _is_protected(cell, protected_set, name) and pair_map.get(master):
            eligible.add(name)
    output: Dict[str, Tuple[str, ...]] = {}
    truncated: Dict[str, int] = {}
    traversal_limited: Dict[str, int] = {}
    visit_budget = max(1, int(max_visited_nodes or max(256, max_frontier_cells * 8)))
    visited_total = 0
    for endpoint in sorted(endpoint_sources):
        queue = deque((str(source), 0) for source in sorted(set(endpoint_sources[endpoint])))
        visited: Set[str] = set()
        frontier: List[str] = []
        while queue and len(visited) < visit_budget and len(frontier) < max_frontier_cells:
            node, depth = queue.popleft()
            if node in visited or depth > max_depth:
                continue
            visited.add(node)
            visited_total += 1
            cell = cells.get(node, {})
            if node in eligible:
                frontier.append(node)
            # Sequential and protected objects anchor the timing cone.  HBTs
            # and ordinary non-movable cells may be traversed through actual
            # graph edges supplied by the native exporter.
            if cell and (_is_protected(cell, protected_set, node) or cell.get("sequential")):
                continue
            if depth == max_depth:
                continue
            for predecessor in sorted(set(predecessors.get(node, ()) )):
                if predecessor not in visited:
                    queue.append((predecessor, depth + 1))
        unique = list(dict.fromkeys(frontier))
        if queue or len(visited) >= visit_budget:
            traversal_limited[endpoint] = len(queue)
        output[endpoint] = tuple(unique)
    return output, {
        "endpoint_count": len(output),
        "eligible_cell_count": len(eligible),
        "frontier_truncated_endpoints": len(truncated),
        "frontier_truncated_cells": sum(truncated.values()),
        "traversal_limited_endpoints": len(traversal_limited),
        "traversal_queued_nodes_at_limit": sum(traversal_limited.values()),
        "visited_nodes": visited_total,
        "max_depth": max_depth,
        "max_frontier_cells": max_frontier_cells,
        "max_visited_nodes_per_endpoint": visit_budget,
        "graph_is_actual_hbt_incidence": True,
    }


class CoverageIndex:
    """A bounded integer-bitset index over complete negative endpoint debt."""

    def __init__(
        self,
        rows: Iterable[Mapping[str, Any]],
        frontiers: Mapping[str, Iterable[str]],
        *,
        movable: Iterable[str],
        max_endpoints: int = 65536,
        max_frontier_cells: int = 64,
    ) -> None:
        movable_set = set(movable)
        by_endpoint: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            if row.get("constrained", True) in {False, 0, "0", "false", "False"}:
                continue
            if row.get("mode", "max") not in {"max", "setup", ""}:
                continue
            endpoint = row.get("endpoint", row.get("name"))
            slack = _finite(row.get("slack", row.get("slack_ns")))
            if endpoint is None or slack is None or slack >= 0:
                continue
            key = str(endpoint)
            previous = by_endpoint.get(key)
            if previous is None or slack < float(previous["slack"]):
                by_endpoint[key] = {
                    "endpoint": key,
                    "slack": slack,
                    "reported": bool(row.get("reported", row.get("path_reported", False))),
                    "lane": row.get("lane"),
                    "cluster": row.get("cluster"),
                }
            elif row.get("reported", row.get("path_reported", False)):
                previous["reported"] = True
        if len(by_endpoint) > max_endpoints:
            raise ValueError("endpoint bitset bound exceeded; process complete rows in explicit chunks instead of dropping debt")
        self.endpoint_rows = [by_endpoint[name] for name in sorted(by_endpoint)]
        self.endpoint_names = tuple(row["endpoint"] for row in self.endpoint_rows)
        self.debt_ns = tuple(max(0.0, -float(row["slack"])) for row in self.endpoint_rows)
        self.reported = tuple(bool(row["reported"]) for row in self.endpoint_rows)
        self.movable = frozenset(movable_set)
        self.frontiers: List[Tuple[str, ...]] = []
        self.cluster: List[str] = []
        self.cell_masks: Dict[str, int] = defaultdict(int)
        self.cell_pressure: Dict[str, float] = defaultdict(float)
        self.truncated_frontiers: Dict[str, int] = {}
        for index, row in enumerate(self.endpoint_rows):
            cells = [name for name in dict.fromkeys(frontiers.get(row["endpoint"], ())) if name in movable_set]
            if len(cells) > max_frontier_cells:
                self.truncated_frontiers[row["endpoint"]] = len(cells) - max_frontier_cells
                cells = cells[:max_frontier_cells]
            frontier = tuple(sorted(cells))
            self.frontiers.append(frontier)
            cluster = row.get("cluster")
            self.cluster.append(str(cluster) if cluster else "frontier:" + _digest(frontier))
            bit = 1 << index
            share = float(self.debt_ns[index]) / max(1, len(frontier))
            for cell in frontier:
                self.cell_masks[cell] |= bit
                self.cell_pressure[cell] += share
        self.all_mask = (1 << len(self.endpoint_rows)) - 1
        self.reported_mask = sum((1 << i) for i, value in enumerate(self.reported) if value)
        self.unreported_mask = self.all_mask ^ self.reported_mask
        self.total_debt_ns = self.sum_debt(self.all_mask)
        self.reported_debt_ns = self.sum_debt(self.reported_mask)

    def sum_debt(self, mask: int) -> float:
        total = 0.0
        pending = int(mask)
        while pending:
            bit = pending & -pending
            total += self.debt_ns[bit.bit_length() - 1]
            pending ^= bit
        return total

    def mask_for(self, cells: Iterable[str]) -> int:
        mask = 0
        for cell in cells:
            mask |= self.cell_masks.get(cell, 0)
        return mask

    def stats(self, mask: int, previous: int = 0) -> Dict[str, Any]:
        covered = mask & self.all_mask
        newly = covered & (self.all_mask ^ previous)
        return {
            "covered_endpoint_count": _bit_count(covered),
            "new_endpoint_count": _bit_count(newly),
            "covered_debt_ns": self.sum_debt(covered),
            "new_debt_ns": self.sum_debt(newly),
            "covered_debt_fraction": self.sum_debt(covered) / self.total_debt_ns if self.total_debt_ns else None,
            "reported_covered_debt_ns": self.sum_debt(covered & self.reported_mask),
            "unreported_covered_debt_ns": self.sum_debt(covered & self.unreported_mask),
            "full_negative_debt_ns": self.total_debt_ns,
            "path_report_debt_ns": self.reported_debt_ns,
            "path_report_debt_fraction": self.reported_debt_ns / self.total_debt_ns if self.total_debt_ns else None,
            "report_fraction_is_upper_bound": False,
        }

    def _diverse_pick(self, indices: Sequence[int], count: int) -> List[int]:
        groups: Dict[str, List[int]] = defaultdict(list)
        for index in indices:
            groups[self.cluster[index]].append(index)
        for values in groups.values():
            values.sort(key=lambda i: (not self.reported[i], -self.debt_ns[i], self.endpoint_names[i]))
        selected: List[int] = []
        while groups and len(selected) < count:
            order = sorted(groups, key=lambda key: (
                not any(not self.reported[i] for i in groups[key]),
                -max(self.debt_ns[i] for i in groups[key]),
                key,
            ))
            for key in order:
                if len(selected) >= count:
                    break
                if groups[key]:
                    selected.append(groups[key].pop(0))
                if not groups[key]:
                    del groups[key]
        if len(selected) < count:
            rest = [i for i in indices if i not in set(selected)]
            rest.sort(key=lambda i: (not self.reported[i], -self.debt_ns[i], self.endpoint_names[i]))
            selected.extend(rest[: count - len(selected)])
        return selected

    def allocate_representatives(self, budget: int, *, wns_fraction: float = 0.25) -> Dict[str, Any]:
        """Allocate endpoint seeds across worst and broad-debt lanes.

        With no native lane annotation, the worst debt ranks form a bounded
        WNS seed lane and the remainder form the TNS coverage lane.  Unreported
        endpoints are preferred within each structural cluster, but reported
        endpoints remain eligible for WNS diversity.
        """

        budget = max(0, min(int(budget), len(self.endpoint_rows)))
        ranked = sorted(range(len(self.endpoint_rows)), key=lambda i: (-self.debt_ns[i], self.endpoint_names[i]))
        explicit_wns = [i for i, row in enumerate(self.endpoint_rows) if row.get("lane") == "wns"]
        explicit_tns = [i for i, row in enumerate(self.endpoint_rows) if row.get("lane") == "tns"]
        if explicit_wns or explicit_tns:
            wns_pool = explicit_wns
            tns_pool = explicit_tns + [i for i in ranked if i not in set(explicit_wns + explicit_tns)]
        else:
            wns_count = max(1, min(budget, int(math.ceil(budget * float(wns_fraction))))) if budget else 0
            wns_pool = ranked[:wns_count]
            tns_pool = ranked[wns_count:]
        wns_budget = min(len(wns_pool), max(1, int(math.ceil(budget * float(wns_fraction)))) if budget else 0)
        tns_budget = max(0, budget - wns_budget)
        selected_wns = self._diverse_pick(wns_pool, wns_budget)
        selected_tns = self._diverse_pick(tns_pool, tns_budget)
        selected = selected_wns + selected_tns
        if len(selected) < budget:
            selected_set = set(selected)
            remaining = [i for i in ranked if i not in selected_set]
            selected.extend(self._diverse_pick(remaining, budget - len(selected)))
        mask = sum(1 << i for i in selected)
        return {
            "selected_endpoints": [self.endpoint_names[i] for i in selected],
            "selected_indices": selected,
            "selected_mask": mask,
            "lane_counts": {"wns": len(selected_wns), "tns": len(selected_tns)},
            "selected_debt_ns": self.sum_debt(mask),
            "selected_unreported_debt_ns": self.sum_debt(mask & self.unreported_mask),
            "unreported_total_debt_ns": self.sum_debt(self.unreported_mask),
            "selected_cluster_count": len({self.cluster[i] for i in selected}),
            "selection_is_timing": False,
        }

    def overlap_groups(self, indices: Iterable[int]) -> List[Tuple[int, ...]]:
        """Join selected endpoints that share at least one movable frontier cell."""
        selected = sorted(set(int(index) for index in indices))
        parent = {index: index for index in selected}

        def find(index: int) -> int:
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index

        by_cell: Dict[str, int] = {}
        for index in selected:
            for cell in self.frontiers[index]:
                previous = by_cell.get(cell)
                if previous is None:
                    by_cell[cell] = index
                    continue
                left, right = find(index), find(previous)
                if left != right:
                    parent[right] = left
        groups: Dict[int, List[int]] = defaultdict(list)
        for index in selected:
            groups[find(index)].append(index)
        return [tuple(sorted(group)) for _, group in sorted(groups.items(), key=lambda item: tuple(item[1]))]


def _tier(record: Mapping[str, Any], destination: bool = False) -> Optional[str]:
    if destination:
        return record.get("paired_tier", record.get("destination_tier"))
    return record.get("tier", record.get("source_tier"))


def _paired_master(record: Mapping[str, Any], pair_map: Mapping[str, str]) -> Optional[str]:
    return record.get("paired_master") or pair_map.get(str(record.get("master", "")))


def _areas(
    cells: Mapping[str, Mapping[str, Any]],
    targets: Iterable[str],
    baseline_area: Mapping[str, int],
    pair_map: Mapping[str, str],
) -> Dict[str, int]:
    areas = {str(tier): int(value) for tier, value in baseline_area.items()}
    for name in sorted(set(targets)):
        cell = cells[name]
        source = _tier(cell)
        destination = _tier(cell, True)
        if source is None or destination is None or source == destination:
            continue
        areas[source] = areas.get(source, 0) - _area(cell)
        areas[destination] = areas.get(destination, 0) + _area(cell, True)
    return areas


def _excess(areas: Mapping[str, int], limits: Mapping[str, int]) -> int:
    return sum(max(0, int(areas.get(tier, 0)) - int(limit)) for tier, limit in limits.items())


def capacity_compensate(
    targets: Iterable[str],
    cells: Mapping[str, Mapping[str, Any]],
    pair_map: Mapping[str, str],
    *,
    movable: Iterable[str],
    baseline_area: Mapping[str, int],
    capacity_limits: Mapping[str, int],
    pressure: Mapping[str, float],
    max_donors: int = 4,
    branch_width: int = 8,
    beam_width: int = 16,
    radius_dbu: Optional[int] = None,
    donor_index: Optional[Mapping[str, Sequence[str]]] = None,
) -> Dict[str, Any]:
    """Find bounded ordinary donor exchanges using exact master areas.

    Donor pressure and distance only order alternatives.  HBT repair is not
    approximated here and remains a required native stage.
    """

    movable_set = set(movable)
    seed = frozenset(targets)
    initial = _areas(cells, seed, baseline_area, pair_map)
    initial_excess = _excess(initial, capacity_limits)
    if initial_excess <= 0:
        return {
            "status": "within_capacity",
            "targets": sorted(seed),
            "donors": [],
            "areas_dbu2": initial,
            "capacity_excess_dbu2": 0,
            "states": 0,
            "exact_area_accounting": True,
        }
    if donor_index is None:
        return {
            "status": "donor_index_required",
            "targets": sorted(seed),
            "donors": [],
            "areas_dbu2": initial,
            "capacity_excess_dbu2": initial_excess,
            "states": 0,
            "exact_area_accounting": True,
            "full_cell_scan_per_prefix": False,
        }
    anchors = [_xy(cells[name]) for name in seed if name in cells]
    frontier: List[Tuple[frozenset, Tuple[str, ...], float, int]] = [(seed, tuple(), 0.0, 0)]
    seen: Set[Tuple[Tuple[str, ...], Tuple[str, ...]]] = set()
    solutions: List[Dict[str, Any]] = []
    states = 0
    for depth in range(max(0, int(max_donors)) + 1):
        next_frontier: List[Tuple[frozenset, Tuple[str, ...], float, int]] = []
        for assignment, donors, cost, travel in frontier:
            areas = _areas(cells, assignment, baseline_area, pair_map)
            excess = _excess(areas, capacity_limits)
            if excess <= 0:
                solutions.append({
                    "targets": sorted(assignment),
                    "donors": list(donors),
                    "areas_dbu2": areas,
                    "capacity_excess_dbu2": 0,
                    "pressure_cost": cost,
                    "donor_distance_dbu": travel,
                    "states": states,
                })
                continue
            if depth >= max_donors:
                continue
            overloaded = sorted(
                capacity_limits,
                key=lambda tier: (-(areas.get(tier, 0) - capacity_limits[tier]), tier),
            )[0]
            candidates: List[Tuple[float, int, str]] = []
            for name in sorted(set(donor_index.get(overloaded, ())) - set(assignment) - set(donors)):
                if name not in movable_set or name not in cells:
                    continue
                cell = cells[name]
                if _tier(cell) != overloaded or _tier(cell, True) == overloaded:
                    continue
                distance = 0
                if anchors:
                    x, y = _xy(cell)
                    distance = min(abs(x - ax) + abs(y - ay) for ax, ay in anchors)
                if radius_dbu is not None and distance > int(radius_dbu):
                    continue
                candidates.append((float(pressure.get(name, 0.0)), distance, name))
            candidates.sort()
            for donor_pressure, distance, name in candidates[: max(0, int(branch_width))]:
                updated_donors = tuple(sorted(donors + (name,)))
                updated_targets = frozenset(set(assignment) | {name})
                key = (tuple(sorted(updated_targets)), updated_donors)
                if key in seen:
                    continue
                seen.add(key)
                states += 1
                new_cost = cost + donor_pressure
                next_frontier.append((updated_targets, updated_donors, new_cost, travel + distance))
        if solutions:
            break
        next_frontier.sort(key=lambda state: (
            _excess(_areas(cells, state[0], baseline_area, pair_map), capacity_limits),
            state[2], state[3], tuple(sorted(state[0])), state[1],
        ))
        frontier = next_frontier[: max(1, int(beam_width))]
        if not frontier:
            break
    solutions.sort(key=lambda result: (
        len(result["donors"]), result.get("pressure_cost", 0.0),
        result.get("donor_distance_dbu", 0), tuple(result["targets"]),
    ))
    return {
        "status": "capacity_compensated" if solutions else "bounded_search_exhausted",
        "targets": solutions[0]["targets"] if solutions else sorted(seed),
        "donors": solutions[0]["donors"] if solutions else [],
        "areas_dbu2": solutions[0]["areas_dbu2"] if solutions else initial,
        "capacity_excess_dbu2": 0 if solutions else initial_excess,
        "states": states,
        "alternatives": solutions[: max(1, int(beam_width))],
        "exact_area_accounting": True,
        "capacity_failure_is_bounded": not bool(solutions),
        "full_cell_scan_per_prefix": False,
    }


class BulkFrontierSearch:
    """Generate broad structural bundles from endpoint frontier coverage."""

    def __init__(
        self,
        index: CoverageIndex,
        cells: Mapping[str, Mapping[str, Any]],
        pair_map: Mapping[str, str],
        *,
        adjacency: Mapping[str, Iterable[str]],
        baseline_area: Mapping[str, int],
        capacity_limits: Mapping[str, int],
        protected: Iterable[str] = (),
        max_bundle_cells: int = 16,
        prefix_sizes: Sequence[int] = (4, 8, 12, 16),
        max_fm_steps: Optional[int] = None,
        seed_width: int = 2,
        max_pool_cells: int = 512,
        max_candidates: int = 32,
        branch_width: int = 8,
        beam_width: int = 16,
        max_donors: int = 4,
        donor_index: Optional[Mapping[str, Sequence[str]]] = None,
        move_cost: float = 0.02,
        distance_cost: float = 0.000001,
        capacity_cost: float = 0.000001,
        area_scale_dbu2: int = 1,
        radius_dbu: Optional[int] = None,
    ) -> None:
        self.index = index
        self.cells = cells
        self.pair_map = pair_map
        self.adjacency = adjacency
        self.baseline_area = dict(baseline_area)
        self.capacity_limits = dict(capacity_limits)
        self.protected = set(protected)
        self.movable = frozenset(
            name for name in index.movable
            if name in cells and not _is_protected(cells[name], self.protected, name)
            and _paired_master(cells[name], pair_map)
            and _tier(cells[name]) is not None and _tier(cells[name], True) is not None
        )
        self.max_bundle_cells = max(1, int(max_bundle_cells))
        self.prefix_sizes = tuple(sorted({max(1, min(self.max_bundle_cells, int(size))) for size in prefix_sizes}))
        self.max_fm_steps = int(max_fm_steps or max(2, self.max_bundle_cells * 2))
        self.seed_width = max(1, int(seed_width))
        self.max_pool_cells = max(1, int(max_pool_cells))
        self.max_candidates = max(1, int(max_candidates))
        self.branch_width = max(1, int(branch_width))
        self.beam_width = max(1, int(beam_width))
        self.max_donors = max(0, int(max_donors))
        self.donor_index = donor_index
        self.move_cost = float(move_cost)
        self.distance_cost = float(distance_cost)
        self.capacity_cost = float(capacity_cost)
        self.area_scale_dbu2 = max(1, int(area_scale_dbu2))
        self.radius_dbu = radius_dbu

    def _seed_cells(self, endpoint_index: int) -> List[str]:
        candidates = [cell for cell in self.index.frontiers[endpoint_index] if cell in self.movable]
        candidates.sort(key=lambda name: (not self.cells[name].get('timing_supported', False), -self.index.cell_pressure.get(name, 0.0), name))
        return candidates[: self.seed_width]

    def _pool(self, seeds: Iterable[str], endpoint_indices: Iterable[int]) -> Set[str]:
        pool: Set[str] = set()
        pool_truncated = False
        for name in sorted(set(seeds)):
            if len(pool) >= self.max_pool_cells:
                pool_truncated = True
                break
            pool.add(name)
        for index in endpoint_indices:
            for cell in self.index.frontiers[index]:
                if cell not in self.movable:
                    continue
                if len(pool) >= self.max_pool_cells:
                    pool_truncated = True
                    break
                pool.add(cell)
            if len(pool) >= self.max_pool_cells:
                break
        queue = deque((name, 0) for name in sorted(pool))
        visited = set(pool)
        while queue and len(pool) < self.max_pool_cells:
            name, depth = queue.popleft()
            if depth >= 3:
                continue
            for neighbor in sorted(set(self.adjacency.get(name, ()) )):
                if neighbor in visited or neighbor not in self.movable:
                    continue
                visited.add(neighbor)
                pool.add(neighbor)
                queue.append((neighbor, depth + 1))
                if len(pool) >= self.max_pool_cells:
                    break
        self._last_pool_truncated = pool_truncated
        return pool

    def _distance_cost(self, targets: Iterable[str]) -> float:
        points = [_xy(self.cells[name]) for name in targets if name in self.cells]
        if len(points) < 2:
            return 0.0
        x0 = sum(point[0] for point in points) / len(points)
        y0 = sum(point[1] for point in points) / len(points)
        return sum(abs(x - x0) + abs(y - y0) for x, y in points) * self.distance_cost

    def _proxy(self, targets: Set[str], previous_mask: int, lane: str) -> Dict[str, Any]:
        mask = self.index.mask_for(targets)
        stats = self.index.stats(mask, previous_mask)
        areas = _areas(self.cells, targets, self.baseline_area, self.pair_map)
        excess = _excess(areas, self.capacity_limits)
        shared = sum(1 for i, frontier in enumerate(self.index.frontiers) if mask & (1 << i) and len(frontier) > 1)
        cut = sum(
            1 for name in targets
            for neighbor in set(self.adjacency.get(name, ()))
            if neighbor not in targets
        )
        lane_weight = 1.15 if lane == "wns" else 1.0
        proxy_score = (
            lane_weight * stats["covered_debt_ns"]
            + 0.01 * stats["covered_endpoint_count"]
            + 0.02 * shared
            - self.move_cost * len(targets)
            - self.capacity_cost * (float(excess) / self.area_scale_dbu2)
            - self._distance_cost(targets)
        )
        return {
            **stats,
            "proxy_score": proxy_score,
            "shared_frontier_endpoint_count": shared,
            "structural_cut_edges_observed": cut,
            "tier_area_dbu2": areas,
            "capacity_excess_dbu2": excess,
            "score_is_timing_prediction": False,
        }

    def fm_pass(self, seeds: Iterable[str], endpoint_indices: Iterable[int], lane: str,
                initial_targets: Iterable[str] = (), state_rank=None, state_order=None) -> List[Dict[str, Any]]:
        """Run an anchored add/remove FM pass and retain every symbolic prefix.

        A prefix is recorded even when its proxy score decreases or its exact
        tier area is temporarily over capacity.  Such a prefix is only a
        research state; capacity compensation and native transaction checks
        decide whether it can become a candidate.
        """

        seed_set = set(seeds) & set(self.movable)
        if not seed_set:
            return []
        endpoint_indices = tuple(endpoint_indices)
        initial = set(initial_targets) & set(self.movable)
        mandatory = seed_set | initial
        if len(mandatory) > self.max_pool_cells:
            return []
        pool = self._pool(mandatory, endpoint_indices) | mandatory
        pool_truncated = bool(getattr(self, "_last_pool_truncated", False))
        active = set(mandatory)
        # One toggle per cell per pass permits negative intermediate states
        # without immediately undoing each addition. Unlocked parent cells
        # can be removed in an LNS pass initialized from a measured candidate.
        toggled = set(seed_set)
        states: List[Dict[str, Any]] = []
        previous_mask = 0
        for step in range(self.max_fm_steps + 1):
            current_mask = self.index.mask_for(active)
            current_proxy = self._proxy(active, previous_mask, lane)
            states.append({
                "step": step,
                "operation": "seed" if step == 0 else "prefix",
                "targets": sorted(active),
                "lane": lane,
                "fm_prefix": True,
                "negative_symbolic_prefix_allowed": True,
                "pool_truncated": pool_truncated,
                **current_proxy,
            })
            if step == self.max_fm_steps:
                break
            options: List[Tuple[float, int, int, str, Set[str], str]] = []
            add_candidates = set()
            for name in active:
                add_candidates.update(neighbor for neighbor in self.adjacency.get(name, ()) if neighbor in pool)
            add_candidates.update(pool - active)
            for name in sorted(add_candidates - active - toggled):
                if len(active) >= self.max_bundle_cells:
                    break
                next_targets = set(active)
                next_targets.add(name)
                score = self._proxy(next_targets, current_mask, lane)
                options.append((float(score["proxy_score"]), score["covered_debt_ns"], -len(next_targets), name, next_targets, "add"))
            # Keep seeds as anchors; other initial-candidate cells may be
            # removed once. Cells added in this pass stay locked.
            for name in sorted(active - seed_set - toggled):
                next_targets = set(active)
                next_targets.remove(name)
                score = self._proxy(next_targets, current_mask, lane)
                options.append((float(score["proxy_score"]), score["covered_debt_ns"], -len(next_targets), name, next_targets, "remove"))
            if not options:
                break
            options.sort(key=lambda item: ((tuple(-v for v in state_rank(item[4])) if state_rank else ()), -item[0], -item[1], item[2], item[3], item[5]))
            choice = state_order([item[4] for item in options])[0] if state_order else 0
            _, _, _, chosen, active, operation = options[choice]
            toggled.add(chosen)
            previous_mask = current_mask
        return states

    def _selected_states(self, states: Sequence[Mapping[str, Any]], state_rank=None,
                         state_order=None) -> List[Mapping[str, Any]]:
        selected: List[Mapping[str, Any]] = []
        for size in self.prefix_sizes:
            group = [state for state in states if len(state["targets"]) == size]
            if not group:
                below = [state for state in states if len(state["targets"]) <= size]
                if not below:
                    continue
                largest = max(len(state["targets"]) for state in below)
                group = [state for state in below if len(state["targets"]) == largest]
            group = sorted(group, key=lambda state: ((state_rank(state["targets"]) if state_rank else ()), state["covered_debt_ns"], state["covered_endpoint_count"], state["proxy_score"], tuple(state["targets"])), reverse=True)
            choice = state_order([state["targets"] for state in group])[0] if state_order else 0
            chosen = group[choice]
            if tuple(chosen["targets"]) not in {tuple(state["targets"]) for state in selected}:
                selected.append(chosen)
        return selected

    def generate(self, *, representative_budget: int = 16, wns_fraction: float = 0.25) -> Dict[str, Any]:
        allocation = self.index.allocate_representatives(representative_budget, wns_fraction=wns_fraction)
        descriptors: List[Dict[str, Any]] = []
        symbolic_prefixes: List[Dict[str, Any]] = []
        seen: Set[str] = set()
        wns_indices = set(allocation["selected_indices"][: allocation["lane_counts"]["wns"]])
        for endpoint_indices in self.index.overlap_groups(allocation["selected_indices"]):
            lane = "wns" if any(index in wns_indices for index in endpoint_indices) else "tns"
            seed_pool: List[str] = []
            for endpoint_index in endpoint_indices:
                seed_pool.extend(self._seed_cells(endpoint_index))
            seed_pool = sorted(
                set(seed_pool),
                key=lambda name: (-self.index.cell_pressure.get(name, 0.0), name),
            )[: max(self.seed_width, self.seed_width * 2)]
            states = self.fm_pass(seed_pool, endpoint_indices, lane)
            for state in self._selected_states(states):
                symbolic = {
                    "lane": lane,
                    "targets": list(state["targets"]),
                    "proxy": {key: value for key, value in state.items() if key not in {"targets"}},
                    "native_ready": False,
                    "capacity_status": "pending",
                }
                symbolic_prefixes.append(symbolic)
                capacity = capacity_compensate(
                    state["targets"], self.cells, self.pair_map,
                    movable=self.movable, baseline_area=self.baseline_area,
                    capacity_limits=self.capacity_limits, pressure=self.index.cell_pressure,
                    max_donors=self.max_donors, branch_width=self.branch_width,
                    beam_width=self.beam_width, radius_dbu=self.radius_dbu,
                    donor_index=self.donor_index,
                )
                if capacity["status"] not in {"within_capacity", "capacity_compensated"}:
                    continue
                target_names = capacity["targets"]
                target_map = {name: _paired_master(self.cells[name], self.pair_map) for name in target_names}
                value = {
                    "schema": "endpoint_coverage_bulk_fm_lns_descriptor_v1",
                    "family": "endpoint_coverage_bulk_fm_lns",
                    "lane": lane,
                    "targets": target_map,
                    "donors": capacity.get("donors", []),
                    "target_count": len(target_map),
                    "symbolic_prefix": symbolic,
                    "capacity": {
                        "status": capacity["status"],
                        "areas_dbu2": capacity["areas_dbu2"],
                        "capacity_excess_dbu2": capacity["capacity_excess_dbu2"],
                        "exact_area_accounting": capacity["exact_area_accounting"],
                    },
                    "endpoint_coverage_proxy": self.index.stats(self.index.mask_for(target_names)),
                    "structural_features": {
                        "seed_endpoint_digest": _digest(tuple(self.index.endpoint_names[index] for index in endpoint_indices)),
                        "frontier_cell_count": sum(len(self.index.frontiers[index]) for index in endpoint_indices),
                        "shared_frontier_endpoint_count": state.get("shared_frontier_endpoint_count", 0),
                        "structural_cut_edges_observed": state.get("structural_cut_edges_observed", 0),
                    },
                    "source": "fresh_B_complete_endpoint_debt_and_native_graph",
                    "proxy_is_not_predicted_timing": True,
                    "requires_native_hbt_repair_physical_rc_setup_hold": True,
                }
                digest = _digest({"lane": lane, "targets": target_map, "donors": capacity.get("donors", [])})
                if digest in seen:
                    continue
                seen.add(digest)
                descriptors.append({"bundle_digest": digest, **value})
                if len(descriptors) >= self.max_candidates:
                    break
            if len(descriptors) >= self.max_candidates:
                break
        return {
            "schema": "endpoint_coverage_bulk_fm_lns_search_v1",
            "allocation": allocation,
            "coverage_baseline": {
                "negative_endpoint_count": len(self.index.endpoint_names),
                "negative_debt_ns": self.index.total_debt_ns,
                "path_report_debt_ns": self.index.reported_debt_ns,
                "path_report_debt_fraction": self.index.reported_debt_ns / self.index.total_debt_ns if self.index.total_debt_ns else None,
                "path_report_fraction_is_not_timing_upper_bound": True,
            },
            "symbolic_prefixes": symbolic_prefixes,
            "descriptors": descriptors,
            "native_ready_count": len(descriptors),
            "hbt_native_gate": "joint affected-HBT assignment, bounded blocker scope, exact connectivity and 1um geometry audit",
            "negative_prefixes_retained": any(float(item["proxy"].get("proxy_score", 0.0)) < 0 for item in symbolic_prefixes),
        }
