from __future__ import annotations

import csv
import json
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from .audit import spef_annotation_audit, endpoint_audit, liberty_coverage, parse_drc_count, repeat_timing_difference, route_coverage, compare_routed_state
from .common import append_jsonl, artifact, digest, jsonable, safe_id, sha256, verify_artifact, write_json
from .inventory import canonical_solution, graph_summary, logical_signature, parse, tier, component_groups
from .ledger import InvocationLedger
from .manifests import ACTIVE_DESIGNS, build_evaluation_bundle, build_search_bundle, load_json, validate_package
from .placement import emit_geometry_tcl, legalize_hbts, legalize_targets, physical_audit
from .ordinary_scope import legalize as legalize_ordinary_scope
from .explicit_ordinary import apply as apply_explicit_ordinary
from .geometry_contract import ordinary_ledger, make_contract, audit_readback, validate_record_binding
from .tier_dpl import (audit_merged_ordinary, merge_legalized_poses,
                       read_poses, retained_cells, write_protected)
from .errors import OrdinaryPlacementFailure
from .failure_reduction import failure_evidence, reduce_failed_bundles
from .complement_order import next_with_complement
from .bulk_search import propose_bulk
from .bulk_load_order import build_index
from .shared_libraries import libraries_for
from .bulk_observation import observation_kwargs
from .paired_closure_adapter import propose_paired_closures, admit_initial_paired
from .propose import generate_descriptors, read_clock_nets, read_endpoint_slacks, sdc_role_nets
from .resources import ResourceManager, auto_workers
from .runner import NativeRunner, read_metrics
from .selection import select_portfolio
from .search_policy import expand_capacity_descriptors, unique_complete, choose_placement_portfolio, next_descriptor, admit_feedback
from .path_feedback import read_native_paths, path_segments, feedback_unions
from .control import control_master_pins, discover_controls
from .topology import audit_transaction, emit_transaction_tcl, plan_migration, paired_master
from . import __version__ as ALGORITHM_VERSION


def _expand_initial_capacity_preserving_explicit(data, descriptors, endpoint_slacks,
        *, entry, options, cap, load_index=None):
    """Expand ordinary maps while preserving preregistered attempts exactly."""
    def bound(descriptor):
        return (bool(descriptor.get("explicit_ordinary_plan"))
                or (descriptor.get("family") == "timing_geometry"
                    and bool(descriptor.get("host_failure"))))

    explicit = [d for d in descriptors["descriptors"] if bound(d)]
    ordinary = [d for d in descriptors["descriptors"] if not bound(d)]
    if ordinary:
        expanded = expand_capacity_descriptors(data,
            {**descriptors, "descriptors": ordinary}, endpoint_slacks,
            entry=entry, options=options, cap=cap, load_index=load_index)
    else:
        expanded = {**descriptors, "descriptors": [], "capacity_expansion": {
            "input_count": 0, "output_count": 0, "seeds": [],
            "requires_native_whole_candidate_timing": True}}
    return {**expanded, "descriptors": explicit + expanded["descriptors"],
        "explicit_plan_capacity_bypass_count": len(explicit),
        "timing_geometry_host_failure_bypass_count": sum(
            d.get("family") == "timing_geometry" and bool(d.get("host_failure"))
            for d in explicit),
        "explicit_plan_targets_mutated": False}


REQUIRED_SEARCH_METRICS = ("setup_tns_ns", "setup_wns_ns")


def _load_feedback_admission(path, binding):
    if not path.exists():
        return {'schema': 'general_reassign_feedback_admission_v1', 'binding': binding,
                'processed_roots': {}, 'proposals': {}}
    state = json.loads(path.read_text(encoding='utf-8'))
    if (state.get('binding') != binding
            or state.get('schema') != 'general_reassign_feedback_admission_v1'):
        raise ValueError('feedback admission state binding mismatch')
    return state


def _save_feedback_admission(path, state):
    write_json(path, state)


def _waiting_feedback_proposals(state, records, pending):
    attempted = {tuple(sorted(r['descriptor']['targets'].items())): r['candidate_id'] for r in records}
    queued = {tuple(sorted(d['targets'].items())): d['candidate_id'] for d in pending}
    waiting = []
    for proposal in state['proposals'].values():
        key = tuple(sorted(proposal['descriptor']['targets'].items()))
        if key in attempted:
            proposal.update(admission_state='covered_by_attempt', covering_candidate_id=attempted[key])
        elif key in queued:
            proposal.update(admission_state='queued', covering_candidate_id=queued[key])
        else:
            # Keep the descriptor even after admission: if a same-invocation
            # caller restores an older pending list, it can be re-admitted
            # without re-running host placement. Actual records always win.
            proposal['admission_state'] = 'awaiting_admission'
            proposal.pop('covering_candidate_id', None)
            waiting.append(proposal['descriptor'])
    return waiting


def _join_files(paths: list[Path]) -> str:
    return " ".join(f"/input/{path.name}" for path in sorted(paths))


def _copy_if_needed(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def _run_ok(stage_dir: Path, expected: list[Path]) -> bool:
    result = stage_dir / "process.result.json"
    if not result.exists() or any(not path.exists() for path in expected):
        return False
    try:
        return json.loads(result.read_text(encoding="utf-8")).get("returncode") == 0
    except (OSError, ValueError):
        return False


def _required_metrics(metrics: dict[str, Any]) -> bool:
    return all(metrics.get(key) is not None for key in REQUIRED_SEARCH_METRICS)


def _interleave_descriptors(descriptors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_family: dict[str, list[dict[str, Any]]] = {}
    for descriptor in descriptors:
        by_family.setdefault(descriptor["family"], []).append(descriptor)
    result = []
    while any(by_family.values()):
        for family in sorted(by_family):
            if by_family[family]:
                result.append(by_family[family].pop(0))
    return result


def _replace_drt_iteration(arguments: str, iteration: int) -> str:
    marker = "-droute_end_iter "
    pieces = arguments.split()
    if marker.strip() not in " ".join(pieces):
        raise ValueError("frozen DRT contract has no droute_end_iter")
    for index, piece in enumerate(pieces[:-1]):
        if piece == "-droute_end_iter":
            pieces[index + 1] = str(iteration)
            return " ".join(pieces)
    raise ValueError("frozen DRT contract has malformed droute_end_iter")


class GeneralReassignWorkflow:
    def __init__(
        self,
        *,
        work_root: Path,
        out_root: Path,
        search_manifest_path: Path,
        evaluation_manifest_path: Path,
        config_path: Path,
        designs: list[str],
        n: int,
        max_workers: str | int = "auto",
    ):
        self.work_root = Path(work_root).resolve()
        self.out_root = Path(out_root).resolve()
        self.search_manifest_path = Path(search_manifest_path).resolve(strict=True)
        self.evaluation_manifest_path = Path(evaluation_manifest_path).resolve(strict=True)
        self.config_path = Path(config_path).resolve(strict=True)
        self.search = load_json(self.search_manifest_path)
        self.evaluation = load_json(self.evaluation_manifest_path)
        self.config = load_json(self.config_path)
        available = set(self.search['designs']) & set(self.evaluation['designs'])
        configured = [d for d in self.config.get('active_designs', []) if d in available]
        self.designs = designs or configured or sorted(available)
        if not self.designs or set(self.designs) - available:
            raise ValueError('requested designs must have search and evaluation manifest entries')
        self.n = max(1, int(n))
        self.requested_workers = max_workers
        resources = self.config.get("resources", {})
        worker_memory = int(resources.get("worker_memory_gib", 64))
        headroom = int(resources.get("system_headroom_gib", 64))
        self.effective_workers = auto_workers(memory_gib=worker_memory, headroom_gib=headroom, requested=max_workers)
        self.config_hash = digest(self.config)
        self.resource_manager = ResourceManager(self.work_root / "resource_manager", memory_gib=worker_memory, headroom_gib=headroom)
        self.search_program = self.work_root / "src" / "search_runtime"
        self.evaluation_program = self.work_root / "src" / "evaluation_runtime"
        # Keep reports from separate immutable invocations separate.  The
        # original v1.1.0 n=1 run predates this namespace and remains in the
        # legacy report locations; every later batch gets its own directory.
        self.report_root = self.work_root / "reports" / safe_id(self.out_root.name)
        self._prepare_programs()

    def _prepare_programs(self) -> None:
        source = self.work_root / "src" / "general_reassign"
        search_files = ("inventory.tcl", "placement_sta.tcl", "pin_geometry.tcl",
                        "tier_dpl.tcl")
        evaluation_files = ("inventory.tcl", "route_global.tcl", "route_detail.tcl", "route_rcx.tcl", "sta_final.tcl", "spef_guard.tcl")
        for destination, names in ((self.search_program, search_files), (self.evaluation_program, evaluation_files)):
            destination.mkdir(parents=True, exist_ok=True)
            for name in names:
                shutil.copy2(source / name, destination / name)

    def _runner(self, design: str, bundle: Path, *, binary_name: str = "openroad", stage: str = "search") -> NativeRunner:
        entry = self.search["designs"][design]
        return NativeRunner(image=entry["container_image"], program_root=self.search_program if stage == "search" else self.evaluation_program, binary_name=binary_name, threads=8,
                            memory_gib=int(self.config.get('resources', {}).get('worker_memory_gib', 64)))

    def _script(self, name: str, stage: str = "search") -> Path:
        return (self.search_program if stage == "search" else self.evaluation_program) / name

    def _path_report_environment(self):
        options = self.config["search"]["path_feedback"]
        stage = self.config["search"].get("early_rc_stage", "placement")
        if stage not in {"placement", "global_route"}:
            raise ValueError("unsupported early RC stage")
        grt = self.config["search"].get("early_grt", {})
        return {"EARLY_RC_STAGE": stage, "FASTROUTE": "/input/fastroute.tcl",
                "MIN_ROUTING_LAYER": grt.get("min_layer", "metal2"),
                "MAX_ROUTING_LAYER": grt.get("max_layer", "metal20"),
                "GRT_ARGS": grt.get("args", "-allow_congestion -verbose -congestion_iterations 5"),
                "PATH_REPORT_MIN_GROUP_COUNT": str(options["path_report_min_group_count"]),
                "PATH_REPORT_MAX_GROUP_COUNT": str(options["path_report_max_group_count"]),
                "PATH_REPORT_DEBT_COVERAGE": str(options["path_report_debt_coverage"])}

    def _design_root(self, design: str) -> Path:
        if len(self.designs) == 1:
            return self.out_root
        return self.out_root / design / self.batch_id

    def _preflight(self, design: str, design_root: Path) -> dict[str, Any]:
        search_entry = self.search["designs"][design]
        bundle_dir = design_root / "search" / "bundle"
        if bundle_dir.exists():
            bundle_manifest = load_json(bundle_dir / "manifest.json")
        else:
            bundle_dir, bundle_manifest = build_search_bundle(self.search, design, design_root)
        runner = self._runner(design, bundle_dir)
        search_root = design_root / "search"
        inventory_dir = search_root / "inventory"
        inventory_file = inventory_dir / "inventory.log"
        if not _run_ok(inventory_dir, [inventory_file]):
            runner.run_tcl(
                script=self._script("inventory.tcl"),
                bundle=bundle_dir,
                work=inventory_dir,
                environment={"INVENTORY_INPUT": "/input/B.odb", "INVENTORY_OUTPUT": "/output/inventory.log"},
                label=f"{design}:fresh_B_inventory",
            )
        data = parse(inventory_file)
        if data.get('manufacturing_grid_dbu', 0) <= 0:
            raise ValueError('fresh native B inventory lacks a positive manufacturing grid')
        electrical_geometry = None
        terminal_anchor_enabled = self.config['search'].get('hbt_new_anchor', {}).get('policy') == 'two_tier_terminal_hpwl_midpoint'
        if self.config['search'].get('electrical_rank', {}).get('enabled') or terminal_anchor_enabled:
            geometry_dir = search_root/'pin_geometry'
            electrical_geometry = geometry_dir/'pin_geometry.tsv'
            if not _run_ok(geometry_dir, [electrical_geometry]):
                runner.run_tcl(script=self._script('pin_geometry.tcl'), bundle=bundle_dir,
                    work=geometry_dir, environment={}, label=f'{design}:fresh_B_pin_geometry')
        terminal_geometry = None
        if electrical_geometry is not None:
            from .electrical.geometry_inputs import read_geometry
            terminal_geometry = read_geometry(electrical_geometry)
        signal_wires = [name for name, wired in data.get("wire_status", {}).items() if wired and data["nets"].get(name, {}).get("sigtype") == "SIGNAL"]
        if signal_wires:
            raise ValueError(f"{design}: search B contains pre-existing detailed signal wires: {signal_wires[:8]}")
        placement_dir = search_root / "placement_B"
        placement_output = placement_dir / "placement"
        if not _run_ok(placement_dir, [placement_output / "metrics.tsv", placement_output / "endpoints.tsv", placement_output / "endpoint_meta.tsv"]):
            libs = sorted(bundle_dir.glob("lib_*.lib"))
            runner.run_tcl(
                script=self._script("placement_sta.tcl"),
                bundle=bundle_dir,
                work=placement_dir,
                environment={
                    "INPUT_DB": "/input/B.odb", "SDC_FILE": "/input/approved.sdc", "SET_RC": "/input/setRC.tcl",
                    "LIB_FILES": _join_files(libs), "OUTPUT_DIR": "/output/placement", "NUM_CORES": "8",
                    **self._path_report_environment(),
                },
                label=f"{design}:fresh_B_early_rc_sta",
            )
        # placement_sta writes inside its work directory under placement/.
        if not placement_output.exists():
            # A preflight created by an older release may have used the stage
            # root; it is safe to accept only complete current-invocation data.
            placement_output = placement_dir
        placement_metrics = read_metrics(placement_output / "metrics.tsv")
        endpoint_file = placement_output / "endpoints.tsv"
        clock_file = placement_output / "clock_nets.hex"
        endpoint_slacks = read_endpoint_slacks(endpoint_file)
        clock_nets = read_clock_nets(clock_file)
        roles = sdc_role_nets(bundle_dir / "approved.sdc", data)
        control_scope = discover_controls(data, control_master_pins(data, sorted(bundle_dir.glob("lib_*.lib"))), clock_nets)
        control_scope["fixed_B_sha256"] = search_entry["baseline_odb"]["sha256"]
        control_scope["library_sha256"] = {p.name: sha256(p) for p in sorted(bundle_dir.glob("lib_*.lib"))}
        roles["protected_nets"] = sorted(set(roles["protected_nets"]) | set(control_scope["protected_nets"]))
        write_json(search_root / "control_scope.json", control_scope)
        baseline_physical = physical_audit(data, data,
            suffixes=search_entry["tier_master_suffixes"], targets={},
            displacement_cap_um=search_entry["constraints"].get("ordinary_max_displacement_um"),
            capacity_fraction=search_entry["constraints"]["tier_capacity"],
            hbt_budget_um=search_entry["constraints"]["hbt"]["local_repair_budget_um"],
            protected_instances=set(control_scope["protected_incident_instances"]),
            protected_hbts=set(control_scope["protected_hbts"]))
        write_json(search_root / "baseline_physical_noop.json", baseline_physical)
        if not baseline_physical["passed"]:
            raise ValueError("fixed B no-op physical audit failed: " + "; ".join(baseline_physical["errors"][:8]))
        return self._prepare_descriptors(design, search_root, search_entry, bundle_dir, bundle_manifest, data, placement_output, placement_metrics, endpoint_slacks, clock_nets, control_scope, roles, electrical_geometry, terminal_geometry)

    def _prepare_descriptors(self, design, search_root, search_entry, bundle_dir, bundle_manifest, data, placement_output, placement_metrics, endpoint_slacks, clock_nets, control_scope, roles, electrical_geometry, terminal_geometry):
        descriptors = generate_descriptors(
            data,
            endpoint_slacks,
            suffixes=search_entry["tier_master_suffixes"],
            clock_nets=clock_nets,
            protected_nets=set(roles["protected_nets"]),
            n=self.n,
            descriptor_cap=int(self.config["search"]["descriptor_cap"]),
        )
        paths = []
        path_options = self.config["search"].get("path_feedback", {})
        if path_options:
            paths = read_native_paths(placement_output / "setup_paths.rpt", data)
            segments = path_segments(data, paths, eligible=set(descriptors["eligible_cells"]),
                suffixes=search_entry["tier_master_suffixes"],
                max_segment_cells=int(path_options["max_segment_cells"]), cap=int(path_options["descriptor_cap"]),
                endpoint_slacks=endpoint_slacks["max"], source_candidate_id="fixed_B")
            descriptors["descriptors"] = segments + descriptors["descriptors"]
            write_json(search_root / "native_path_features.json", {
                "path_report":artifact(placement_output / "setup_paths.rpt", kind="fresh_early_paths", key="setup_paths.rpt"),
                "paths":paths, "path_segment_descriptors":segments,
                "complete_endpoint_metrics_authority":"fresh native STA; bounded report only generates features"})
        bulk_options = self.config["search"].get("endpoint_bulk", {})
        load_runtime = {'bundle': bundle_dir}
        load_index = None
        if bulk_options.get('enabled') and bulk_options.get('direct_pin_load', {}).get('enabled'):
            load_index = build_index(data, libraries_for(load_runtime), search_entry,
                                     bulk_options['direct_pin_load'])
        if bulk_options.get("enabled"):
            bulk = propose_bulk(data, endpoint_slacks, entry=search_entry,
                eligible=set(descriptors["eligible_cells"]),
                protected=set(control_scope["protected_incident_instances"]),
                reported_endpoints={p["endpoint"] for p in paths}, options=bulk_options, load_index=load_index,
                reported_path_cells={n for p in paths if p["slack_ns"] < 0 for n in p["cells"]},
                **observation_kwargs(bulk_options,control_scope,paths,'fixed_B','fixed_B'))
            descriptors["descriptors"] = bulk["descriptors"] + descriptors["descriptors"]
            write_json(search_root / "endpoint_bulk_features.json", bulk)
        interaction_options = self.config["search"].get("paired_interaction", {})
        if interaction_options.get("enabled"):
            from .paired_interaction import (
                certify_interaction_descriptors, generate_interaction_descriptors)
            generation_options = {**interaction_options,
                "tier_capacity": search_entry["constraints"]["tier_capacity"]}
            generated = generate_interaction_descriptors(
                data, paths, endpoint_slacks["max"],
                eligible=set(descriptors["eligible_cells"]),
                protected=set(control_scope["protected_incident_instances"]),
                suffixes=search_entry["tier_master_suffixes"],
                options=generation_options)
            write_json(search_root / "paired_interaction_generation.json", generated)
            capacity_options = self.config["search"].get("capacity_compensation")
            if not capacity_options:
                raise ValueError("paired interaction requires capacity compensation")
            capacity_complete = expand_capacity_descriptors(
                data, {**descriptors, "descriptors": generated["descriptors"]},
                endpoint_slacks, entry=search_entry, options=capacity_options,
                cap=min(256, max(1, len(generated["descriptors"]))
                        * int(capacity_options.get("variants_per_seed", 4))),
                load_index=None)
            write_json(search_root / "paired_interaction_capacity.json", {
                "capacity_expansion": capacity_complete["capacity_expansion"],
                "descriptors": capacity_complete["descriptors"],
                "interaction_masks_preserved": True,
                "geometry_planning_pending": True})
            certified = certify_interaction_descriptors(
                data, capacity_complete["descriptors"],
                eligible=set(descriptors["eligible_cells"]),
                protected=set(control_scope["protected_incident_instances"]),
                suffixes=search_entry["tier_master_suffixes"],
                capacity_fraction=search_entry["constraints"]["tier_capacity"],
                displacement_cap_um=search_entry["constraints"].get(
                    "ordinary_max_displacement_um"),
                options=interaction_options)
            write_json(search_root / "paired_interaction_certification.json", certified)
            interactions = certified["descriptors"]
            descriptors["descriptors"] = interactions + descriptors["descriptors"]
            descriptors["paired_interaction"] = {
                "enabled": True, "exclusive_dispatch": bool(
                    interaction_options.get("exclusive")),
                "certified_count": len(interactions),
                "fallback_to_mixed_if_empty_or_exhausted": True,
                "same_invocation_routed_feedback": False,
            }
        joint_options = self.config["search"].get("joint_partition", {})
        if joint_options.get("enabled"):
            from .joint_partition import generate_joint_partition_descriptors
            joint = generate_joint_partition_descriptors(data, paths, endpoint_slacks,
                set(descriptors["eligible_cells"]), search_entry["tier_master_suffixes"],
                joint_options, load_index=None,
                control_terminals={r['instance']+'/'+r['pin'] for r in control_scope['control_terminals']})
            row_options = joint_options.get("joint_row_assignment", {})
            joint_rows = None
            if row_options.get("enabled") and joint:
                capacity_options = self.config["search"].get("capacity_compensation")
                if not capacity_options:
                    raise ValueError("joint row assignment requires capacity compensation")
                capacity_complete = expand_capacity_descriptors(
                    data, {**descriptors, "descriptors": joint}, endpoint_slacks,
                    entry=search_entry, options=capacity_options,
                    cap=min(256, int(joint_options.get("descriptor_cap", 64))
                            * int(capacity_options.get("variants_per_seed", 4))),
                    load_index=None)
                write_json(search_root / "joint_row_capacity_features.json", {
                    "capacity_expansion": capacity_complete["capacity_expansion"],
                    "descriptors": capacity_complete["descriptors"],
                    "geometry_planning_pending": True})
                if row_options.get("timing_geometry", {}).get("enabled"):
                    if terminal_geometry is None:
                        raise ValueError("timing geometry requires fresh exact pin geometry")
                    from .timing_geometry import generate_timing_geometry_descriptors
                    joint_rows = generate_timing_geometry_descriptors(
                        data, capacity_complete["descriptors"], paths,
                        endpoint_slacks["max"], terminal_geometry,
                        eligible=set(descriptors["eligible_cells"]),
                        protected=set(control_scope["protected_incident_instances"]),
                        suffixes=search_entry["tier_master_suffixes"],
                        capacity_fraction=search_entry["constraints"]["tier_capacity"],
                        displacement_cap_um=search_entry["constraints"].get("ordinary_max_displacement_um"),
                        options=row_options["timing_geometry"])
                else:
                    from .joint_row_assignment import generate_joint_row_descriptors
                    joint_rows = generate_joint_row_descriptors(
                        data, capacity_complete["descriptors"],
                        eligible=set(descriptors["eligible_cells"]),
                        protected=set(control_scope["protected_incident_instances"]),
                        suffixes=search_entry["tier_master_suffixes"],
                        capacity_fraction=search_entry["constraints"]["tier_capacity"],
                        displacement_cap_um=search_entry["constraints"].get("ordinary_max_displacement_um"),
                        options=row_options)
                write_json(search_root / "joint_row_assignment_features.json", joint_rows)
                joint = joint_rows["descriptors"]
            write_json(search_root / "joint_partition_features.json", {
                "descriptors": joint, "primary_load_ranking": False,
                "capacity_donors_and_complete_electrical_window_pending": not bool(joint_rows),
                "explicit_joint_row_assignment": bool(joint_rows),
                "fallback_to_mixed_if_empty": not bool(joint)})
            descriptors["descriptors"] = (joint if joint_options.get("exclusive") and joint
                else joint + descriptors["descriptors"])
        partition_options = self.config["search"].get("path_partition", {})
        if partition_options.get("enabled"):
            from .path_partition import generate_path_partition_descriptors
            partitions = generate_path_partition_descriptors(data, paths, endpoint_slacks,
                set(descriptors["eligible_cells"]), search_entry["tier_master_suffixes"], partition_options,
                control_terminals={r['instance']+'/'+r['pin'] for r in control_scope['control_terminals']})
            write_json(search_root / "path_partition_features.json", {
                "descriptors": partitions, "capacity_and_geometry_pending": True,
                "cross_tier_edge_count_is_not_predicted_gain": True,
                "fallback_to_mixed_if_empty": not bool(partitions)})
            descriptors["descriptors"] = (partitions if partition_options.get("exclusive") and partitions
                else partitions + descriptors["descriptors"])
        options = self.config["search"].get("capacity_compensation")
        if options:
            # An explicit ordinary certificate already binds a capacity-checked
            # complete target map to concrete geometry.  Capacity expansion is
            # still required for ordinary initial and feedback descriptors, but
            # may not append a target behind the certificate's back or merge two
            # equal target maps whose physical plans differ.
            descriptors = _expand_initial_capacity_preserving_explicit(
                data, descriptors, endpoint_slacks, entry=search_entry,
                options=options, cap=int(self.config["search"]["descriptor_cap"]),
                load_index=load_index)
        if self.config["search"].get("paired_closure", {}).get("enabled"):
            paired = propose_paired_closures(data, endpoint_slacks,
                eligible=set(descriptors["eligible_cells"]),
                control_scope={**control_scope, "protected_nets":roles["protected_nets"]},
                entry=search_entry, paths=paths)
            descriptors = admit_initial_paired(descriptors, paired,
                cap=int(self.config["search"]["descriptor_cap"]))
            write_json(search_root / "paired_closure_features.json", paired)
        baseline_fingerprint = canonical_solution(data, search_entry["baseline_odb"]["sha256"],
            digest([record["sha256"] for record in search_entry["liberty_files"]]))
        preflight = {
            "canonical_baseline_fingerprint": baseline_fingerprint,
            "schema": "general_reassign_preflight_v1",
            "design": design,
            "algorithm_version": ALGORITHM_VERSION,
            "config_sha256": self.config_hash,
            "bundle_manifest_sha256": digest(bundle_manifest),
            "fixed_B_sha256": search_entry["baseline_odb"]["sha256"],
            "approved_sdc_sha256": search_entry["sdc"]["sha256"],
            "graph_summary": graph_summary(data, search_entry["tier_master_suffixes"]),
            "fresh_placement_metrics": placement_metrics, "early_rc_stage": self.config["search"].get("early_rc_stage", "placement"),
            "fresh_placement_endpoint_audit": endpoint_audit(placement_output),
            "clock_nets": sorted(clock_nets),
            "sdc_roles": roles,
            "control_scope": control_scope,
            "search_boundary": bundle_manifest,
            "search_stage_has_no_evaluator_metrics": True,
        }
        write_json(search_root / "preflight.json", preflight)
        write_json(search_root / "descriptors.json", descriptors)
        return {"_shared_libraries": load_runtime.get("_shared_libraries"), "_direct_pin_index": load_index, "terminal_geometry": terminal_geometry, "electrical_geometry": electrical_geometry, "bundle": bundle_dir, "bundle_manifest": bundle_manifest, "data": data, "placement_dir": placement_output, "descriptors": descriptors, "clock_nets": clock_nets, "protected_nets": set(roles["protected_nets"]), "control_scope": control_scope, "preflight": preflight}

    def _search_candidate(self, design: str, design_root: Path, preflight: dict[str, Any], descriptor: dict[str, Any]) -> dict[str, Any]:
        candidate_id = descriptor["candidate_id"]
        candidate_root = design_root / "candidates" / candidate_id
        result_path = candidate_root / "search_result.json"
        if result_path.exists():
            return json.loads(result_path.read_text(encoding="utf-8"))
        candidate_root.mkdir(parents=True, exist_ok=True)
        result: dict[str, Any] = {
            "schema": "general_reassign_search_candidate_v1", "design": design, "candidate_id": candidate_id,
            "descriptor": descriptor, "status": "started", "failure_terminal": False,
            "source_access": ["search/bundle/B.odb", "search/bundle/approved.sdc", "search/bundle/lib_*.lib", "search/bundle/setRC.tcl", "search/bundle/fastroute.tcl", "search/bundle/make_tracks.tcl", "fresh placement RC/STA"],
            "evaluator_metrics_visible": False,
        }
        write_json(candidate_root / "descriptor.json", descriptor)
        entry = self.search["designs"][design]
        suffixes = entry["tier_master_suffixes"]
        bundle = preflight["bundle"]
        runner = self._runner(design, bundle)
        before = preflight["data"]
        try:
            with self.resource_manager.reserve(f"{design}:{candidate_id}:search", workers=1):
                plan = plan_migration(
                    before,
                    descriptor["targets"],
                    eligible_cells=set(preflight["descriptors"]["eligible_cells"]),
                    suffixes=suffixes,
                    clock_nets=set(preflight["clock_nets"]) | set(preflight["protected_nets"]),
                    candidate_id=candidate_id,
                    terminal_geometry=preflight.get('terminal_geometry'),
                )
                write_json(candidate_root / "topology_plan.json", plan)
                topology_dir = candidate_root / "native" / "topology"
                topology_dir.mkdir(parents=True, exist_ok=True)
                write_json(topology_dir / "plan.json", plan)
                (topology_dir / "transaction.tcl").write_text(emit_transaction_tcl(plan), encoding="utf-8")
                runner.run_tcl(
                    script=topology_dir / "transaction.tcl", bundle=bundle, work=topology_dir,
                    environment={"TRANSACTION_INPUT": "/input/B.odb", "TRANSACTION_OUTPUT": "/output/topology.odb", "LIB_FILES": _join_files(sorted(bundle.glob("lib_*.lib")))},
                    label=f"{design}:{candidate_id}:topology_transaction",
                )
                topology_odb = topology_dir / "topology.odb"
                runner.run_tcl(
                    script=self._script("inventory.tcl"), bundle=bundle, work=topology_dir,
                    environment={"INVENTORY_INPUT": "/output/topology.odb", "INVENTORY_OUTPUT": "/output/topology.inventory.log"},
                    label=f"{design}:{candidate_id}:topology_inventory",
                )
                after_topology = parse(topology_dir / "topology.inventory.log")
                transaction_audit = audit_transaction(before, after_topology, plan)
                if logical_signature(before) != logical_signature(after_topology):
                    raise ValueError("logical endpoint signature changed in topology transaction")
                ordinary_config=self.config['search'].get('ordinary_repair',{})
                result['ordinary_scope'] = {}
                native_tier_dpl = bool(
                    descriptor.get("defer_geometry_to_native_tier_dpl"))
                if native_tier_dpl:
                    dpl_config = ordinary_config.get("native_tier_dpl", {})
                    if not dpl_config.get("enabled", False):
                        raise ValueError(
                            "descriptor requires disabled native tier DPL")
                    dpl_dir = candidate_root / "native" / "tier_dpl"
                    dpl_dir.mkdir(parents=True, exist_ok=True)
                    _copy_if_needed(topology_odb, dpl_dir / "topology.odb")
                    protected = (set(preflight["control_scope"][
                        "protected_incident_instances"])
                        | retained_cells(descriptor))
                    write_protected(dpl_dir / "protected.hex", protected)
                    pose_by_tier = {}
                    displacement = entry["constraints"].get(
                        "ordinary_max_displacement_um")
                    if displacement is None:
                        raise ValueError(
                            "native tier DPL requires a finite displacement cap")
                    for side in ("bottom", "upper"):
                        pose_path = dpl_dir / f"{side}_poses.tsv"
                        runner.run_tcl(
                            script=self._script("tier_dpl.tcl"),
                            bundle=bundle, work=dpl_dir,
                            environment={
                                "TIER_DPL_INPUT": "/output/topology.odb",
                                "TIER_DPL_SUFFIX": suffixes[side],
                                "TIER_DPL_PROTECTED": "/output/protected.hex",
                                "TIER_DPL_POSES":
                                    f"/output/{side}_poses.tsv",
                                "TIER_DPL_REPORT":
                                    f"/output/{side}_dpl.rpt",
                                "TIER_DPL_MAX_DISPLACEMENT_UM":
                                    str(displacement),
                            },
                            label=f"{design}:{candidate_id}:tier_dpl:{side}",
                            record_stem=f"process_{side}",
                        )
                        pose_by_tier[side] = read_poses(pose_path)
                    placement = merge_legalized_poses(
                        before, after_topology, descriptor["targets"],
                        pose_by_tier, suffixes=suffixes,
                        protected=protected,
                        displacement_cap_um=displacement)
                    result["ordinary_scope"].update(
                        placement["ordinary_scope"])
                elif descriptor.get("explicit_ordinary_plan"):
                    placement = apply_explicit_ordinary(
                        before, after_topology, descriptor["targets"],
                        descriptor["explicit_ordinary_plan"], suffixes=suffixes,
                        displacement_cap_um=entry["constraints"].get("ordinary_max_displacement_um"),
                        protected=set(preflight['control_scope']['protected_incident_instances']))
                    result['ordinary_scope'].update(placement['ordinary_scope'])
                else:
                    placement = legalize_ordinary_scope(
                        before,
                        after_topology,
                        descriptor["targets"],
                        suffixes=suffixes,
                        displacement_cap_um=entry["constraints"].get("ordinary_max_displacement_um"),
                        protected=set(preflight['control_scope']['protected_incident_instances']),
                        config=ordinary_config,
                        report=result['ordinary_scope'],
                    )
                placement['placements'] = ordinary_ledger(before, after_topology, placement, descriptor['targets'], suffixes)
                plan['ordinary_placements']=placement['placements']
                write_json(candidate_root / 'ordinary_plan_pre_hbt.json', {
                    'stage': ('native_tier_dpl_planned_before_HBT_repair'
                              if native_tier_dpl
                              else 'host_planned_before_HBT_repair'),
                    'native_geometry_committed': False,
                    'candidate_id': candidate_id, 'dbu': before['dbu'],
                    'source_topology_plan': str(candidate_root / 'topology_plan.json'),
                    'targets': descriptor['targets'], 'placements': placement['placements'],
                    'planned_boxes': {n: placement['instances'][n]['box'] for n in placement['placements']},
                    'ordinary_config': ordinary_config, 'ordinary_scope': result['ordinary_scope']})
                after_placement = dict(after_topology)
                after_placement["instances"] = placement["instances"]
                pre_hbt_ordinary_audit = audit_merged_ordinary(
                    after_placement, suffixes=suffixes)
                write_json(
                    candidate_root / "ordinary_physical_audit_pre_hbt.json",
                    pre_hbt_ordinary_audit)
                result["ordinary_scope"]["pre_hbt_ordinary_audit"] = {
                    "passed": pre_hbt_ordinary_audit["passed"],
                    "path": str(candidate_root /
                                "ordinary_physical_audit_pre_hbt.json"),
                    "ordinary_cells_by_die":
                        pre_hbt_ordinary_audit["ordinary_cells_by_die"],
                }
                if not pre_hbt_ordinary_audit["passed"]:
                    raise ValueError(
                        "ordinary physical audit before HBT repair failed: "
                        + "; ".join(
                            pre_hbt_ordinary_audit["errors"][:8]))
                repair_config = self.config["search"].get("hbt_repair", {})
                hbt = legalize_hbts(before, after_placement, plan,
                    budget_um=entry["constraints"]["hbt"]["local_repair_budget_um"],
                    max_blockers=int(repair_config.get("max_blockers", 8)),
                    node_budget=int(repair_config.get("node_budget", 20000)),
                    scope_budget=int(repair_config.get("scope_budget", 16)),
                    protected_hbts=set(preflight["control_scope"]["protected_hbts"]),
                    critical_sites=bool(repair_config.get("critical_sites", True)),
                    critical_axis_budget=int(repair_config.get("critical_axis_budget", 64)),
                    deduplicate_scopes=bool(repair_config.get("deduplicate_scopes", True)),
                    guided_scopes=bool(repair_config.get("guided_scopes", True)),
                    per_scope_node_budget=int(repair_config.get("per_scope_node_budget", 2048)),
                    point_fallback=repair_config.get('point_fallback'),
                    vacancy_chain=repair_config.get('vacancy_chain'))
                plan["hbt_repair"] = hbt["hbts"]
                write_json(candidate_root / "topology_plan_with_repair.json", plan)
                write_json(candidate_root / "hbt_repair.json", {k: v for k, v in hbt.items() if k != "instances"})
                after_geometry = dict(after_placement)
                after_geometry["instances"] = hbt["instances"]
                audit_transaction(before, after_geometry, plan, stage='geometry')
                geometry_contract = make_contract(after_topology, after_geometry, placement['placements'], hbt['hbts'],
                    targets=descriptor['targets'], descriptor=descriptor, repair_steps=placement['repair_steps'],
                    collateral_summary=placement['ordinary_repair'],
                    hbt_summary={k: v for k, v in hbt.items() if k != 'instances'})
                write_json(candidate_root / 'geometry_contract.json', geometry_contract)
                physical_before_geometry = physical_audit(
                    before,
                    after_geometry,
                    suffixes=suffixes,
                    targets=descriptor["targets"],
                    displacement_cap_um=entry["constraints"].get("ordinary_max_displacement_um"),
                    capacity_fraction=entry["constraints"]["tier_capacity"],
                    hbt_budget_um=entry["constraints"]["hbt"]["local_repair_budget_um"],
                    hbt_records=hbt["hbts"],
                    ordinary_records=placement['placements'],
                    protected_instances=set(preflight["control_scope"]["protected_incident_instances"]),
                    protected_hbts=set(preflight["control_scope"]["protected_hbts"]),
                )
                if not physical_before_geometry["passed"]:
                    raise ValueError("physical audit before geometry write failed: " + "; ".join(physical_before_geometry["errors"][:8]))
                write_json(candidate_root / "placement_plan.json", {"placements": placement["placements"], "search_radius_um": placement["search_radius_um"], "displacement_cap_um": placement["displacement_cap_um"], "ordinary_scope": placement['ordinary_scope']})
                write_json(candidate_root / "hbt_plan.json", {"hbts": hbt["hbts"], "budget_um": hbt["budget_um"], "grid_step_dbu": hbt["grid_step_dbu"]})
                geometry_dir = candidate_root / "native" / "geometry"
                geometry_dir.mkdir(parents=True, exist_ok=True)
                _copy_if_needed(topology_odb, geometry_dir / "topology.odb")
                (geometry_dir / "geometry.tcl").write_text(emit_geometry_tcl(placement["placements"], hbt["hbts"]), encoding="utf-8")
                runner.run_tcl(
                    script=geometry_dir / "geometry.tcl", bundle=bundle, work=geometry_dir,
                    environment={"GEOMETRY_INPUT": "/output/topology.odb", "GEOMETRY_OUTPUT": "/output/geometry.odb"},
                    label=f"{design}:{candidate_id}:geometry_transaction",
                )
                runner.run_tcl(
                    script=self._script("inventory.tcl"), bundle=bundle, work=geometry_dir,
                    environment={"INVENTORY_INPUT": "/output/geometry.odb", "INVENTORY_OUTPUT": "/output/geometry.inventory.log"},
                    label=f"{design}:{candidate_id}:geometry_inventory",
                )
                geometry_odb = geometry_dir / "geometry.odb"
                geometry_data = parse(geometry_dir / "geometry.inventory.log")
                geometry_transaction_audit = audit_transaction(before, geometry_data, plan, stage='geometry')
                readback_audit = audit_readback(geometry_contract, geometry_data)
                if logical_signature(before) != logical_signature(geometry_data):
                    raise ValueError("logical endpoint signature changed after geometry transaction")
                physical_after_geometry = physical_audit(
                    before,
                    geometry_data,
                    suffixes=suffixes,
                    targets=descriptor["targets"],
                    displacement_cap_um=entry["constraints"].get("ordinary_max_displacement_um"),
                    capacity_fraction=entry["constraints"]["tier_capacity"],
                    hbt_budget_um=entry["constraints"]["hbt"]["local_repair_budget_um"],
                    hbt_records=hbt["hbts"],
                    ordinary_records=placement['placements'],
                    protected_instances=set(preflight["control_scope"]["protected_incident_instances"]),
                    protected_hbts=set(preflight["control_scope"]["protected_hbts"]),
                )
                if not physical_after_geometry["passed"]:
                    raise ValueError("physical audit after geometry write failed: " + "; ".join(physical_after_geometry["errors"][:8]))
                sta_dir = candidate_root / "native" / "placement_sta"
                sta_dir.mkdir(parents=True, exist_ok=True)
                _copy_if_needed(geometry_odb, sta_dir / "geometry.odb")
                runner.run_tcl(
                    script=self._script("placement_sta.tcl"), bundle=bundle, work=sta_dir,
                    environment={
                        "INPUT_DB": "/output/geometry.odb", "SDC_FILE": "/input/approved.sdc", "SET_RC": "/input/setRC.tcl",
                        "LIB_FILES": _join_files(sorted(bundle.glob("lib_*.lib"))), "OUTPUT_DIR": "/output/placement", "NUM_CORES": "8",
                        **self._path_report_environment(),
                    },
                    label=f"{design}:{candidate_id}:fresh_candidate_early_rc_sta",
                )
                sta_output = sta_dir / "placement"
                metrics = read_metrics(sta_output / "metrics.tsv")
                timing_audit = endpoint_audit(sta_output)
                if not _required_metrics(metrics) or not timing_audit["complete"]:
                    raise ValueError("fresh candidate STA did not produce complete endpoint metrics")
                _copy_if_needed(geometry_odb, candidate_root / "geometry.odb")
                _copy_if_needed(geometry_dir / "geometry.inventory.log", candidate_root / "geometry.inventory.log")
                model_sha = digest([record["sha256"] for record in entry["liberty_files"]])
                result.update({
                    "status": "complete", "failure_terminal": False,
                    "early_rc_stage": self.config["search"].get("early_rc_stage", "placement"),
                    "metrics": metrics, "timing_passed": True, "physical_passed": True,
                    "transaction_audit": {"topology": transaction_audit, "geometry": geometry_transaction_audit},
                    "physical_audit": physical_after_geometry,
                    "hbt_repair": {k: v for k, v in hbt.items() if k != "instances"},
                    "ordinary_placements":placement['placements'],
                    "ordinary_repair":placement['ordinary_repair'],
                    "ordinary_repair_steps":placement['repair_steps'],
                    'geometry_contract': geometry_contract,
                    'geometry_contract_sha256': digest(geometry_contract),
                    'geometry_readback_audit': readback_audit,
                    "fresh_endpoint_audit": timing_audit,
                    "geometry_odb": artifact(candidate_root / "geometry.odb", kind="search_candidate_odb", key="geometry.odb"),
                    "geometry_inventory": artifact(candidate_root / "geometry.inventory.log", kind="search_candidate_inventory", key="geometry.inventory.log"),
                    "canonical_solution_fingerprint": canonical_solution(geometry_data, entry["baseline_odb"]["sha256"], model_sha),
                    "lineage_fingerprint": digest({"parent": entry["baseline_odb"]["sha256"], "execution_config": self.config_hash, "descriptor": descriptor["descriptor_digest"]}),
                    "native_calls": {"placement": 1, "tier_dpl": 2 if native_tier_dpl else 0, "sta": 1, "global_route": int(self.config["search"].get("early_rc_stage") == "global_route"), "detailed_route": 0, "rcx": 0},
                    "search_boundary_evidence": {"bundle": bundle_manifest_hash(bundle), "candidate_work_mount": str(candidate_root / "native"), "evaluator_metrics_visible": False},
                })
        except Exception as exc:
            result.update({"status": "failed", "failure_terminal": True, "error_type": type(exc).__name__, "failure_reason": str(exc), "physical_passed": False, "timing_passed": False})
            if hasattr(exc,'point_repair_details'):
                result['hbt_point_failure_details']=exc.point_repair_details
            if hasattr(exc, 'vacancy_repair_details'):
                result['hbt_vacancy_failure_details'] = exc.vacancy_repair_details
                result['hbt_joint_failure'] = exc.joint_repair_failure
                result['hbt_repair_dispatch'] = exc.repair_dispatch
            if isinstance(exc, OrdinaryPlacementFailure):
                result['failure_evidence'] = failure_evidence(descriptor['targets'], exc.target)
        write_json(result_path, result)
        append_jsonl(design_root / "search" / "candidate_measurements.jsonl", result)
        return result

    def _freeze(self, design: str, design_root: Path, preflight: dict[str, Any], records: list[dict[str, Any]]) -> dict[str, Any]:
        portfolio_path = design_root / "portfolio.json"
        if portfolio_path.exists():
            return json.loads(portfolio_path.read_text(encoding="utf-8"))
        selected = choose_placement_portfolio(records, preflight["preflight"]["fresh_placement_metrics"],
            self.n, preflight["preflight"]["canonical_baseline_fingerprint"])
        frozen = []
        for record in selected:
            geometry_contract = validate_record_binding(record)
            verify_artifact(record['geometry_odb'])
            audit_readback(geometry_contract, parse(verify_artifact(record['geometry_inventory'])))
            frozen.append({
                "candidate_id": record["candidate_id"], "geometry_odb": record["geometry_odb"], "geometry_inventory": record["geometry_inventory"],
                "canonical_solution_fingerprint": record["canonical_solution_fingerprint"], "lineage_fingerprint": record["lineage_fingerprint"],
                "parent_B_sha256": preflight["preflight"]["fixed_B_sha256"], "constraints_sha256": preflight["preflight"]["search_boundary"]["files"][3]["sha256"] if len(preflight["preflight"]["search_boundary"].get("files", [])) > 3 else None,
                "reason": "distinct non-baseline physical solution selected by fresh TNS/WNS lanes and setup-only ranking",
                'geometry_contract': record['geometry_contract'],
                'geometry_contract_sha256': record['geometry_contract_sha256'],
                'geometry_readback_audit': record['geometry_readback_audit'],
                'ordinary_repair_steps': record['ordinary_repair_steps'],
            })
        portfolio = {
            "schema": "general_reassign_frozen_portfolio_v1", "design": design, "algorithm_version": ALGORITHM_VERSION, "config_sha256": self.config_hash,
            "fixed_B_sha256": preflight["preflight"]["fixed_B_sha256"], "approved_sdc_sha256": preflight["preflight"]["approved_sdc_sha256"],
            "n_requested": self.n, "n_selected": len(frozen), "shortage": max(0, self.n - len(frozen)), "candidates": frozen,
            "frozen_unix": time.time(), "search_access_closed": True, "evaluator_metrics_accessed": False,
            "no_routed_feedback_after_freeze": True, "final_attempt_policy": "one per frozen candidate; no replacement",
        }
        write_json(portfolio_path, portfolio)
        write_json(design_root / "search" / "shortage.json", {"schema": "general_reassign_shortage_v1", "requested": self.n, "selected": len(frozen), "shortage": max(0, self.n - len(frozen)), "reason": "only complete distinct legalized candidates enter the frozen portfolio; fixed B is not used to fill slots"})
        return portfolio

    def _final_candidate(self, design: str, design_root: Path, preflight: dict[str, Any], frozen: dict[str, Any]) -> dict[str, Any]:
        candidate_id = frozen["candidate_id"]
        eval_root = design_root / "evaluation" / candidate_id
        result_path = eval_root / "final_result.json"
        ledger = InvocationLedger(design_root / "ledger.json")
        if result_path.exists():
            cached = json.loads(result_path.read_text(encoding="utf-8"))
            if cached.get("timing_passed"):
                primary = spef_annotation_audit(eval_root / "native/sta/final_sta", eval_root / "native/sta/process.log")
                repeat = spef_annotation_audit(eval_root / "native/sta_repeat", eval_root / "native/sta_repeat/process.log")
                if not primary["passed"] or not repeat["passed"]:
                    cached = {**cached, "timing_passed": False, "measurement_requires_spef_reevaluation": True,
                              "primary_spef_audit": primary, "repeat_spef_audit": repeat}
            return cached
        # A saved terminal result can be reused. An unfinished consumed
        # attempt cannot be claimed again or implicitly restarted.
        ledger.begin_final(candidate_id)
        eval_root.mkdir(parents=True, exist_ok=True)
        result: dict[str, Any] = {"schema": "general_reassign_final_candidate_v1", "design": design, "candidate_id": candidate_id, "status": "started", "portfolio_frozen": True, "evaluator_metrics_visible": True, "search_feedback_closed": True}
        try:
            search_result = load_json(design_root / 'candidates' / candidate_id / 'search_result.json')
            validate_record_binding(search_result)
            geometry_contract = frozen['geometry_contract']
            if (digest(search_result['geometry_contract']) != frozen['geometry_contract_sha256']
                or digest(geometry_contract) != frozen['geometry_contract_sha256']
                or frozen['geometry_readback_audit']['contract_sha256'] != frozen['geometry_contract_sha256']
                or not frozen['geometry_readback_audit']['passed']
                or frozen['ordinary_repair_steps'] != geometry_contract['ordinary_repair_steps']):
                raise ValueError('geometry ledger changed after freeze')
            result.update(descriptor=geometry_contract['descriptor'], hbt_repair=geometry_contract['hbt_repair_summary'],
                ordinary_placements=geometry_contract['ordinary_placements'], ordinary_repair=geometry_contract['ordinary_repair'],
                ordinary_repair_steps=geometry_contract['ordinary_repair_steps'], geometry_contract=geometry_contract,
                geometry_contract_sha256=frozen['geometry_contract_sha256'], geometry_readback_audit=frozen['geometry_readback_audit'])
            with self.resource_manager.reserve(f"{design}:{candidate_id}:final", workers=1):
                candidate_odb = verify_artifact(frozen['geometry_odb'])
                frozen_data = parse(verify_artifact(frozen['geometry_inventory']))
                audit_readback(geometry_contract, frozen_data)
                bundle, bundle_manifest = build_evaluation_bundle(self.search, self.evaluation, design, candidate_odb, eval_root) if not (eval_root / 'bundle').exists() else ((eval_root / 'bundle'), load_json(eval_root / 'bundle/manifest.json'))
                if sha256(bundle / 'input.odb') != frozen['geometry_odb']['sha256']:
                    raise ValueError('evaluation ODB differs from frozen artifact')
                runner = self._runner(design, bundle, stage='evaluation')
                contract = self.evaluation['designs'][design]['contract']
                libs = sorted(bundle.glob('lib_*.lib'))
                lib_env = _join_files(libs)
                native_root = eval_root / "native"
                grt = native_root / "global_route"
                if not _run_ok(grt, [grt / "grt.odb"]):
                    runner.run_tcl(
                        script=self._script("route_global.tcl", "evaluation"), bundle=bundle, work=grt,
                        environment={"INPUT_DB": "/input/input.odb", "OUTPUT_DB": "/output/grt.odb", "OUTPUT_DIR": "/output", "SDC_FILE": "/input/approved.sdc", "SET_RC": "/input/setRC.tcl", "FASTROUTE": "/input/fastroute.tcl", "MIN_ROUTING_LAYER": "metal2", "MAX_ROUTING_LAYER": "metal20", "LIB_FILES": lib_env, "GRT_ARGS": contract["grt_args"], "NUM_CORES": "8"},
                        label=f"{design}:{candidate_id}:global_route",
                    )
                d0 = native_root / "detailed_route_iter0"
                _copy_if_needed(grt / "grt.odb", d0 / "input.odb")
                if not _run_ok(d0, [d0 / "route_iter0.odb"]):
                    runner.run_tcl(
                        script=self._script("route_detail.tcl", "evaluation"), bundle=bundle, work=d0,
                        environment={"INPUT_DB": "/output/input.odb", "OUTPUT_DB": "/output/route_iter0.odb", "OUTPUT_DIR": "/output", "SDC_FILE": "/input/approved.sdc", "SET_RC": "/input/setRC.tcl", "FASTROUTE": "/input/fastroute.tcl", "MIN_ROUTING_LAYER": "metal2", "MAX_ROUTING_LAYER": "metal20", "LIB_FILES": lib_env, "DRT_ARGS": _replace_drt_iteration(contract["drt_args"], 0), "NUM_CORES": "8"},
                        label=f"{design}:{candidate_id}:detailed_route_iter0",
                    )
                d1 = native_root / "detailed_route_iter1"
                # OpenROAD's detailed router mutates its input. Start the
                # fixed iter=1 invocation from the same fresh GRT database as
                # iter=0; feeding the iter=0 routed database back into DRT
                # causes a second initialization pass to lose pin-access
                # points. Both exact contract invocations are retained and
                # iter=1 remains the sole selected route.
                _copy_if_needed(grt / "grt.odb", d1 / "input.odb")
                if not _run_ok(d1, [d1 / "route_iter1.odb"]):
                    runner.run_tcl(
                        script=self._script("route_detail.tcl", "evaluation"), bundle=bundle, work=d1,
                        environment={"INPUT_DB": "/output/input.odb", "OUTPUT_DB": "/output/route_iter1.odb", "OUTPUT_DIR": "/output", "SDC_FILE": "/input/approved.sdc", "SET_RC": "/input/setRC.tcl", "FASTROUTE": "/input/fastroute.tcl", "MIN_ROUTING_LAYER": "metal2", "MAX_ROUTING_LAYER": "metal20", "LIB_FILES": lib_env, "DRT_ARGS": contract["drt_args"], "NUM_CORES": "8"},
                        label=f"{design}:{candidate_id}:detailed_route_iter1",
                    )
                route_audit_dir = native_root / "route_audit"
                _copy_if_needed(d1 / "route_iter1.odb", route_audit_dir / "route_iter1.odb")
                if not _run_ok(route_audit_dir, [route_audit_dir / "route.inventory.log"]):
                    runner.run_tcl(
                        script=self._script("inventory.tcl", "evaluation"), bundle=bundle, work=route_audit_dir,
                        environment={"INVENTORY_INPUT": "/output/route_iter1.odb", "INVENTORY_OUTPUT": "/output/route.inventory.log"},
                        label=f"{design}:{candidate_id}:route_inventory_audit",
                    )
                route_data = parse(route_audit_dir / "route.inventory.log")
                route_state = compare_routed_state(frozen_data, route_data)
                entry = self.search["designs"][design]
                final_physical = physical_audit(
                    preflight["data"], route_data,
                    suffixes=entry["tier_master_suffixes"],
                    targets=geometry_contract['targets'],
                    displacement_cap_um=entry["constraints"].get("ordinary_max_displacement_um"),
                    capacity_fraction=entry["constraints"]["tier_capacity"],
                    hbt_budget_um=entry["constraints"]["hbt"]["local_repair_budget_um"],
                    hbt_records=geometry_contract['hbt_repair'],
                    ordinary_records=geometry_contract['ordinary_placements'],
                    protected_instances=set(preflight["control_scope"]["protected_incident_instances"]),
                    protected_hbts=set(preflight["control_scope"]["protected_hbts"]),
                )
                write_json(route_audit_dir / "physical_audit.json", final_physical)
                coverage = route_coverage(route_data)
                rcx = native_root / "rcx"
                _copy_if_needed(d1 / "route_iter1.odb", rcx / "input.odb")
                if not _run_ok(rcx, [rcx / "candidate.spef"]):
                    runner.run_tcl(
                        script=self._script("route_rcx.tcl", "evaluation"), bundle=bundle, work=rcx,
                        environment={"INPUT_DB": "/output/input.odb", "SPEF_OUTPUT": "/output/candidate.spef", "RCX_RULES": "/input/RCX_RULES.rules", "SDC_FILE": "/input/approved.sdc", "SET_RC": "/input/setRC.tcl", "LIB_FILES": lib_env, "NUM_CORES": "8"},
                        label=f"{design}:{candidate_id}:openrcx_iter1",
                    )
                sta = native_root / "sta"
                _copy_if_needed(d1 / "route_iter1.odb", sta / "route_iter1.odb")
                _copy_if_needed(rcx / "candidate.spef", sta / "candidate.spef")
                if not _run_ok(sta, [sta / "final_sta" / "metrics.tsv", sta / "final_sta" / "endpoints.tsv", sta / "final_sta" / "endpoint_meta.tsv"]):
                    runner.run_tcl(
                        script=self._script("sta_final.tcl", "evaluation"), bundle=bundle, work=sta,
                        environment={"INPUT_DB": "/output/route_iter1.odb", "SPEF_INPUT": "/output/candidate.spef", "SPEF_MAX_PARTIAL_NETS": str(self.config["evaluation"]["spef_max_partial_nets"]), "SPEF_MAX_MISSING_LOADS": str(self.config["evaluation"]["spef_max_missing_loads"]), "SDC_FILE": "/input/approved.sdc", "SET_RC": "/input/setRC.tcl", "LIB_FILES": lib_env, "OUTPUT_DIR": "/output/final_sta", "NUM_CORES": "8"},
                        label=f"{design}:{candidate_id}:independent_final_sta",
                    )
                sta_output = sta / "final_sta"
                repeat = native_root / "sta_repeat"
                _copy_if_needed(d1 / "route_iter1.odb", repeat / "route_iter1.odb")
                _copy_if_needed(rcx / "candidate.spef", repeat / "candidate.spef")
                if not _run_ok(repeat, [repeat / "metrics.tsv", repeat / "endpoints.tsv", repeat / "endpoint_meta.tsv"]):
                    runner.run_tcl(
                        script=self._script("sta_final.tcl", "evaluation"), bundle=bundle, work=repeat,
                        environment={"INPUT_DB": "/output/route_iter1.odb", "SPEF_INPUT": "/output/candidate.spef", "SPEF_MAX_PARTIAL_NETS": str(self.config["evaluation"]["spef_max_partial_nets"]), "SPEF_MAX_MISSING_LOADS": str(self.config["evaluation"]["spef_max_missing_loads"]), "SDC_FILE": "/input/approved.sdc", "SET_RC": "/input/setRC.tcl", "LIB_FILES": lib_env, "OUTPUT_DIR": "/output", "NUM_CORES": "8"},
                        label=f"{design}:{candidate_id}:repeat_independent_final_sta",
                    )
                metrics = read_metrics(sta_output / "metrics.tsv")
                repeat_metrics = read_metrics(repeat / "metrics.tsv")
                primary_endpoints = endpoint_audit(sta_output)
                repeat_endpoints = endpoint_audit(repeat)
                repeat_audit = repeat_timing_difference(metrics, repeat_metrics, float(contract["repeat_sta_tolerance_ns"]))
                primary_spef = spef_annotation_audit(sta_output, sta / "process.log")
                repeat_spef = spef_annotation_audit(repeat, repeat / "process.log")
                coverage_complete = coverage["complete"]
                liberty_audit = liberty_coverage(libs, route_data)
                timing_passed = bool(primary_spef["passed"] and repeat_spef["passed"] and route_state["passed"] and coverage_complete and primary_endpoints["complete"] and repeat_endpoints["complete"] and repeat_audit["passed"] and liberty_audit["complete"] and _required_metrics(metrics))
                physical_passed = bool(route_state["passed"] and final_physical["passed"] and frozen.get("candidate_id") == candidate_id)
                result.update({
                    "status": "complete", "metrics": metrics, "physical_passed": physical_passed, "timing_passed": timing_passed,
                    "route_contract": contract, "route_state_audit": route_state, "route_coverage": coverage,
                    "physical_audit": final_physical,
                    'frozen_to_routed_max_displacement_um': 0.0 if route_state['passed'] else None,
                    "openrcx": {"spef": artifact(rcx / "candidate.spef", kind="candidate_iter1_spef", key="candidate.spef"), "rules_sha256": next((item["sha256"] for item in bundle_manifest.get("files", []) if item.get("key") == "RCX_RULES"), None)},
                    "primary_spef_audit": primary_spef, "repeat_spef_audit": repeat_spef,
                    "primary_endpoint_audit": primary_endpoints, "repeat_endpoint_audit": repeat_endpoints, "repeat_sta_audit": repeat_audit,
                    "drc_iter1": parse_drc_count(d1 / "drc.rpt"), "liberty_coverage": liberty_audit,
                    "route_odb": artifact(d1 / "route_iter1.odb", kind="selected_iter1_route_odb", key="route_iter1.odb"),
                    "evaluation_bundle": bundle_manifest, "native_calls": {"global_route": 1, "detailed_route_iter0": 1, "detailed_route_iter1": 1, "rcx": 1, "sta": 1, "repeat_sta": 1, "repeat_router": 0},
                })
        except Exception as exc:
            result.update({"status": "failed", "failure_terminal": True, "error_type": type(exc).__name__, "failure_reason": str(exc), "physical_passed": False, "timing_passed": False})
        eval_root.mkdir(parents=True, exist_ok=True)
        write_json(result_path, result)
        ledger.finish_final(candidate_id, status=result["status"], result_path=str(result_path), failure_reason=result.get("failure_reason"))
        return result

    def _publish(self, design: str, design_root: Path, portfolio: dict[str, Any], final_records: list[dict[str, Any]]) -> dict[str, Any]:
        baseline = self._baseline_metrics(design)
        selection = select_portfolio(baseline, final_records, n=self.n, target_percent=float(self.config["objective"]["target_percent"]))
        best_id = selection["best_eligible_candidate_id"]
        if best_id is None:
            best = {"candidate_id": "fixed_B", "source": "fixed_B", "metrics": baseline, "status": "fallback", "reason": selection["fallback_reason"]}
        else:
            best = next(record for record in final_records if record["candidate_id"] == best_id)
        report = {
            "schema": "general_reassign_design_report_v1", "design": design, "algorithm_version": ALGORITHM_VERSION, "config_sha256": self.config_hash,
            "baseline": baseline, "portfolio": portfolio, "candidates": final_records, "selection": selection, "best": best,
            "claim_policy": "target_met only when an eligible candidate has one defined setup gain strictly greater than the configured target_percent; fallback B carries no improvement claim",
            "evaluator_manifest_sha256": digest(self.evaluation),
        }
        write_json(design_root / "reports" / "final_report.json", report)
        write_json(self.report_root / f"{design}.json", report)
        return report

    def _baseline_metrics(self, design: str) -> dict[str, Any]:
        """Load evaluator-only scalar B metrics after portfolio freeze."""
        record = self.evaluation["designs"][design]["baseline_metrics"]
        path = verify_artifact(record)
        raw = load_json(path)
        return {
            "setup_tns_ns": raw.get("max_tns_ns"), "setup_wns_ns": raw.get("max_wns_ns", raw.get("max_worst_slack_ns")),
            "hold_tns_ns": raw.get("min_tns_ns"), "hold_wns_ns": raw.get("min_wns_ns", raw.get("min_worst_slack_ns")),
            "power_total_w": raw.get("power_total_w"), "area_um2": raw.get("design_area_um2"),
            "route_iteration": raw.get("route_iteration"), "source_metrics_sha256": record["sha256"],
            "hold_violating_endpoints": raw.get("min_violating_endpoints"), "setup_violating_endpoints": raw.get("max_violating_endpoints"),
        }

    def _update_csv(self, reports: list[dict[str, Any]], portfolios: dict[str, dict[str, Any]], records_by_design: dict[str, list[dict[str, Any]]], preflights: dict[str, dict[str, Any]]) -> None:
        trials_path = self.work_root / "trials.csv"
        trial_fields = ["design", "algorithm_version", "config_sha256", "batch_id", "candidate_id", "parent_id", "algorithm_family", "rc_stage", "status", "baseline_sha256", "candidate_sha256", "source_sha256", "measured_tns_ns", "measured_wns_ns", "measured_hold_tns_ns", "measured_hold_wns_ns", "same_stage_B_tns_ns", "same_stage_B_wns_ns", "predicted_tns_ns", "predicted_wns_ns", "ordinary_migration_count", "hbt_added", "hbt_removed", "hbt_direction_changes", "max_B_cell_displacement_um", "max_B_existing_hbt_displacement_um", "native_sta_calls", "grt_calls", "detailed_route_calls", "rcx_calls", "runtime_s", "peak_memory_gib", "validation_status", "evidence_path", "failure_reason"]
        existing_keys = set()
        if trials_path.exists():
            with trials_path.open(encoding="utf-8", newline="") as fh:
                existing_keys = {(row.get("design"), row.get("candidate_id"), row.get("rc_stage"), row.get("batch_id")) for row in csv.DictReader(fh)}
        with trials_path.open("a", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=trial_fields, extrasaction="ignore")
            if fh.tell() == 0:
                writer.writeheader()
            for design, records in records_by_design.items():
                fresh = preflights[design].get("preflight", {}).get("fresh_placement_metrics", {})
                for record in records:
                    metrics = record.get("metrics", {})
                    stage = "final_iter1" if "route_odb" in record else "fresh_" + record.get("early_rc_stage", "placement")
                    key = (design, record.get("candidate_id"), stage, self.batch_id)
                    if key in existing_keys:
                        continue
                    audit = record.get("physical_audit", {})
                    distances = list(audit.get("ordinary_displacement_um", {}).values())
                    hbt_distances = list(audit.get("hbt_displacement_um", {}).values())
                    writer.writerow({"design": design, "algorithm_version": ALGORITHM_VERSION, "config_sha256": self.config_hash, "batch_id": self.batch_id, "candidate_id": record.get("candidate_id"), "parent_id": record.get("lineage_fingerprint"), "algorithm_family": record.get("descriptor", {}).get("family", ""), "rc_stage": stage, "status": record.get("status"), "baseline_sha256": self.search["designs"][design]["baseline_odb"]["sha256"], "candidate_sha256": record.get("geometry_odb", {}).get("sha256", record.get("route_odb", {}).get("sha256")), "source_sha256": digest(record.get("source_access", [])), "measured_tns_ns": metrics.get("setup_tns_ns"), "measured_wns_ns": metrics.get("setup_wns_ns"), "measured_hold_tns_ns": metrics.get("hold_tns_ns"), "measured_hold_wns_ns": metrics.get("hold_wns_ns"), "same_stage_B_tns_ns": fresh.get("setup_tns_ns"), "same_stage_B_wns_ns": fresh.get("setup_wns_ns"), "ordinary_migration_count": len(record.get("descriptor", {}).get("targets", {})), "hbt_added": len(record.get("transaction_audit", {}).get("geometry", {}).get("created_instances", [])), "hbt_removed": len(record.get("transaction_audit", {}).get("geometry", {}).get("deleted_instances", [])), "max_B_cell_displacement_um": max(distances, default=None), "max_B_existing_hbt_displacement_um": max(hbt_distances, default=None), "native_sta_calls": sum(record.get("native_calls", {}).get(key, 0) for key in ("sta", "repeat_sta")), "grt_calls": record.get("native_calls", {}).get("global_route", 0), "detailed_route_calls": record.get("native_calls", {}).get("detailed_route_iter1", 0), "rcx_calls": record.get("native_calls", {}).get("rcx", 0), "validation_status": "complete" if record.get("status") == "complete" else "failed", "evidence_path": str(self._design_root(design)), "failure_reason": record.get("failure_reason")})
                    existing_keys.add(key)
        comparison_path = self.work_root / "comparison.csv"
        comparison_fields = ["design", "status", "release_id", "algorithm_version", "config_sha256", "batch_id", "candidate_id", "algorithm_families", "n_requested", "n_selected", "n_completed", "baseline_sha256", "candidate_sha256", "baseline_path", "candidate_path", "routing_iteration", "B_tns_ns", "M_tns_ns", "delta_tns_ns", "gain_percent_tns", "B_wns_ns", "M_wns_ns", "delta_wns_ns", "gain_percent_wns", "B_hold_tns_ns", "M_hold_tns_ns", "B_hold_wns_ns", "M_hold_wns_ns", "B_power_total_w", "M_power_total_w", "delta_power_total_w", "B_area_um2", "M_area_um2", "delta_area_um2", "B_hpwl_um", "M_hpwl_um", "delta_hpwl_um", "B_drc_count", "M_drc_count", "delta_drc_count", "setup_eligible", "hold_passed", "legality_passed", "connectivity_passed", "liberty_passed", "rc_passed", "repeat_passed", "transaction_passed", "target_percent", "target_met", "evidence_path", "failure_reason"]
        with comparison_path.open("a", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=comparison_fields, extrasaction="ignore")
            if fh.tell() == 0:
                writer.writeheader()
            for report in reports:
                design = report["design"]
                best = report["best"]
                baseline = report["baseline"]
                metrics = best.get("metrics", {})
                assessment = next((item.get("assessment", {}) for item in report["candidates"] if item.get("candidate_id") == best.get("candidate_id")), {})
                writer.writerow({"design": design, "status": report["selection"]["fallback"] and "fallback_B" or "candidate_selected", "release_id": ALGORITHM_VERSION, "algorithm_version": ALGORITHM_VERSION, "config_sha256": self.config_hash, "batch_id": self.batch_id, "candidate_id": best.get("candidate_id"), "algorithm_families": "|".join(sorted({r.get("descriptor", {}).get("family", "") for r in records_by_design.get(design, [])} - {""})), "n_requested": report["portfolio"]["n_requested"], "n_selected": report["portfolio"]["n_selected"], "n_completed": len(report["candidates"]), "baseline_sha256": self.evaluation["designs"][design]["fixed_B"]["sha256"], "candidate_sha256": best.get("route_odb", {}).get("sha256", self.evaluation["designs"][design]["fixed_B"]["sha256"]), "baseline_path": self.evaluation["designs"][design]["fixed_B"]["path"], "candidate_path": best.get("route_odb", {}).get("path", self.evaluation["designs"][design]["fixed_B"]["path"]), "routing_iteration": 1, "B_tns_ns": baseline.get("setup_tns_ns"), "M_tns_ns": metrics.get("setup_tns_ns"), "delta_tns_ns": (metrics.get("setup_tns_ns") - baseline.get("setup_tns_ns")) if metrics.get("setup_tns_ns") is not None else None, "gain_percent_tns": assessment.get("gains_percent", {}).get("setup_tns_ns"), "B_wns_ns": baseline.get("setup_wns_ns"), "M_wns_ns": metrics.get("setup_wns_ns"), "delta_wns_ns": (metrics.get("setup_wns_ns") - baseline.get("setup_wns_ns")) if metrics.get("setup_wns_ns") is not None else None, "gain_percent_wns": assessment.get("gains_percent", {}).get("setup_wns_ns"), "B_hold_tns_ns": baseline.get("hold_tns_ns"), "M_hold_tns_ns": metrics.get("hold_tns_ns"), "B_hold_wns_ns": baseline.get("hold_wns_ns"), "M_hold_wns_ns": metrics.get("hold_wns_ns"), "B_power_total_w": baseline.get("power_total_w"), "M_power_total_w": metrics.get("power_total_w"), "delta_power_total_w": (metrics.get("power_total_w") - baseline.get("power_total_w")) if metrics.get("power_total_w") is not None and baseline.get("power_total_w") is not None else None, "B_area_um2": baseline.get("area_um2"), "M_area_um2": metrics.get("design_area_um2"), "delta_area_um2": (metrics.get("design_area_um2") - baseline.get("area_um2")) if metrics.get("design_area_um2") is not None and baseline.get("area_um2") is not None else None, "setup_eligible": assessment.get("setup_nonregression"), "hold_passed": assessment.get("hold_nonregression"), "legality_passed": assessment.get("physical_passed"), "connectivity_passed": best.get("route_state_audit", {}).get("logical_signature_equal"), "liberty_passed": best.get("liberty_coverage", {}).get("complete"), "rc_passed": bool(best.get("primary_spef_audit", {}).get("passed") and best.get("repeat_spef_audit", {}).get("passed")), "repeat_passed": best.get("repeat_sta_audit", {}).get("passed"), "transaction_passed": best.get("route_state_audit", {}).get("passed"), "target_percent": float(self.config["objective"]["target_percent"]), "target_met": assessment.get("target_met", False), "evidence_path": str(self._design_root(design)), "failure_reason": best.get("reason", best.get("failure_reason"))})

    @property
    def batch_id(self) -> str:
        return getattr(self, "_batch_id", "")

    def _next_search_descriptor(self, design_root, preflight, records, pending, budget):
        partition_options = self.config['search'].get('path_partition', {})
        if partition_options.get('enabled') and partition_options.get('minimum_native_fraction', 0) > 0:
            from .path_partition_dispatch import reserve_path_partitions
            chosen = reserve_path_partitions(pending, records, budget,
                                             partition_options['minimum_native_fraction'])
            if chosen is not None:
                append_jsonl(design_root/'search/path_partition_dispatch.jsonl', {
                    'candidate_id': chosen['candidate_id'], 'attempt': len(records)+1,
                    'budget': budget, 'minimum_native_fraction': partition_options['minimum_native_fraction'],
                    'segment_size': chosen['path_partition_evidence']['segment_size'],
                    'pattern': chosen['path_partition_evidence']['pattern'],
                    'phase': chosen['path_partition_evidence']['phase']})
                return chosen
        joint_options = self.config['search'].get('joint_partition', {})
        if joint_options.get('enabled') and joint_options.get('minimum_native_fraction', 0) > 0:
            from .joint_dispatch import reserve_joint
            chosen = reserve_joint(pending, records, preflight['preflight']['fresh_placement_metrics'],
                                   budget, joint_options['minimum_native_fraction'])
            if chosen is not None:
                append_jsonl(design_root/'search/joint_dispatch.jsonl', {
                    'candidate_id': chosen['candidate_id'], 'attempt': len(records)+1,
                    'budget': budget, 'minimum_native_fraction': joint_options['minimum_native_fraction']})
                return chosen
        nominal = self._next_search_descriptor_policy(design_root, preflight, records, pending, budget)
        if nominal is None:
            return None
        # S1 and scheduled paired opportunities precede structural exploration.
        if preflight.get('last_complement_order_event', {}).get('hint'):
            return nominal
        paired_reserved = (nominal.get('family') == 'paired_closure_exchange' and
            nominal.get('paired_closure_evidence', {}).get('initial_attempt_slot') is not None)
        launch_options = self.config['search'].get('direct_launch_exploration', {})
        if launch_options.get('enabled') and not paired_reserved:
            from .launch_exploration import DirectLaunchExplorer, dispatch_launch
            state_path = design_root/'search/direct_launch_exploration_state.json'
            if '_direct_launch_state' not in preflight:
                preflight['_direct_launch_state'] = json.loads(state_path.read_text()) if state_path.exists() else {}
            state = preflight['_direct_launch_state']
            if not state.get('used'):
                with self.resource_manager.reserve('direct_launch_exploration:dispatch',
                        memory_gib=int(launch_options['host_memory_gib'])):
                    try:
                        if '_direct_launch_explorer' not in preflight:
                            entry = self.search['designs'][preflight['preflight']['design']]
                            preflight['_direct_launch_explorer'] = DirectLaunchExplorer(preflight, entry, launch_options)
                        chosen, event = dispatch_launch(nominal, pending, records,
                            preflight['_direct_launch_explorer'], state,
                            remaining_native_attempts=budget-len(records))
                    except (ValueError, KeyError, TypeError, RuntimeError, OSError) as exc:
                        chosen, event = nominal, {'override': False, 'reason': 'optional_launch_features_unknown',
                            'detail': str(exc), 'nominal_candidate_id': nominal['candidate_id']}
                    write_json(state_path, state)
                    append_jsonl(design_root/'search/direct_launch_exploration_events.jsonl', event)
                    if event['override']:
                        return chosen
        options = self.config['search'].get('electrical_rank', {})
        if not options.get('enabled'):
            return nominal
        from .electrical.ranking import ElectricalScorer, select_window
        with self.resource_manager.reserve('electrical_rank:dispatch', memory_gib=int(options['host_memory_gib'])):
            scorer = preflight.get('_electrical_scorer')
            if scorer is None:
                entry = self.search['designs'][preflight['preflight']['design']]
                scorer = ElectricalScorer(preflight, entry, options, design_root/'search/electrical_models')
                preflight['_electrical_scorer'] = scorer
            try:
                scorer.open_window()
                if (options.get('partial_prefix_enabled') and
                        launch_options.get('enabled') and not paired_reserved):
                    from .electrical.prefix_policy import select_window_with_prefix
                    chosen, event = select_window_with_prefix(nominal, pending, scorer.score,
                        window_size=int(options['window_size']), records=records,
                        baseline=preflight['preflight']['fresh_placement_metrics'],
                        shared_state=preflight['_direct_launch_state'],
                        remaining_native_attempts=budget-len(records))
                    write_json(design_root/'search/direct_launch_exploration_state.json',
                        preflight['_direct_launch_state'])
                else:
                    chosen, event = select_window(nominal, pending, scorer.score,
                        window_size=int(options['window_size']), records=records,
                        baseline=preflight['preflight']['fresh_placement_metrics'])
            except (ValueError, KeyError, TypeError, RuntimeError, OSError) as exc:
                chosen = nominal
                event = {'nominal_candidate_id':nominal['candidate_id'],
                    'selected_candidate_id':nominal['candidate_id'], 'priority_applied':False,
                    'unsupported_model':str(exc)}
            finally:
                scorer.close_window()
            event['model_evaluations_used'] = len(scorer.completed)
            append_jsonl(design_root/'search/electrical_rank_events.jsonl', event)
            return chosen

    def _next_search_descriptor_policy(self, design_root, preflight, records, pending, budget):
        preflight['last_complement_order_event'] = {}
        if not self.config['search'].get('complement_order', {}).get('enabled'):
            return next_descriptor(pending, records, preflight['preflight']['fresh_placement_metrics'])
        state_path = design_root/'search/complement_order_state.json'
        if 'complement_order_state' not in preflight:
            preflight['complement_order_state'] = json.loads(state_path.read_text()) if state_path.exists() else {}
        if 'complement_migration_targets' not in preflight:
            suffixes = self.search['designs'][preflight['preflight']['design']]['tier_master_suffixes']
            preflight['complement_migration_targets'] = {
                n: paired_master(preflight['data']['instances'][n]['master'], suffixes)
                for n in preflight['descriptors']['eligible_cells']}
        chosen, event = next_with_complement(pending, records,
            preflight['preflight']['fresh_placement_metrics'], preflight.get('complement_observations', {}),
            preflight['complement_migration_targets'], preflight['complement_order_state'],
            remaining_native_attempts=budget-len(records))
        preflight['last_complement_order_event'] = event
        write_json(state_path, preflight['complement_order_state'])
        append_jsonl(design_root/'search/complement_order_events.jsonl', event)
        return chosen

    def _refresh_path_feedback(self, design, design_root, preflight, records, pending):
        if (design_root / "portfolio.json").exists():
            raise RuntimeError("path feedback is closed after portfolio freeze")
        options = self.config["search"]["path_feedback"]
        entry = self.search["designs"][design]
        baseline = preflight["preflight"]["fresh_placement_metrics"]
        complete = unique_complete(records, preflight["preflight"]["canonical_baseline_fingerprint"])
        leaders = choose_placement_portfolio(complete, baseline, int(options["feedback_beam"]))
        segments = []
        supported_cells = {}
        for record in leaders:
            root = design_root / "candidates" / record["candidate_id"]
            observed = parse(Path(record['geometry_inventory']['path']))
            paths = read_native_paths(root / "native" / "placement_sta" / "placement" / "setup_paths.rpt",
                                      observed)
            current_slacks = read_endpoint_slacks(root / 'native/placement_sta/placement/endpoints.tsv')['max']
            preflight.setdefault('complement_observations', {})[record['candidate_id']] = {
                'observation_candidate_id': record['candidate_id'], 'endpoint_slacks': current_slacks,
                'paths': paths, 'tier_by_instance': {n: tier(i['master'], entry['tier_master_suffixes'])
                                                    for n, i in observed['instances'].items()}}
            supported_cells[record["candidate_id"]] = {n for p in paths if p["slack_ns"] < 0 for n in p["cells"]}
            segments.extend(path_segments(preflight["data"], paths,
                eligible=set(preflight["descriptors"]["eligible_cells"]), suffixes=entry["tier_master_suffixes"],
                max_segment_cells=int(options["max_segment_cells"]), cap=int(options["descriptor_cap"]),
                endpoint_slacks=current_slacks,
                source_candidate_id=record["candidate_id"]))
        segments.sort(key=lambda d:(-d["lane_score"],d["candidate_id"]))
        unions = feedback_unions(preflight["data"], records, segments, baseline=baseline,
            suffixes=entry["tier_master_suffixes"], eligible=set(preflight["descriptors"]["eligible_cells"]),
            beam=int(options["feedback_beam"]), max_union_cells=int(options["max_union_cells"]),
            cap=int(options["descriptor_cap"]))
        additions = unions + segments[:int(options["descriptor_cap"])]
        reduction_options = self.config['search'].get('failed_bundle_reduction', {})
        admission_path = design_root/'search/feedback_admission_state.json'
        admission_state = None
        if reduction_options.get('enabled'):
            binding = {'design': design, 'design_root': str(design_root.resolve()),
                       'search_options': self.config['search']}
            admission_state = _load_feedback_admission(admission_path, binding)
            seen = set(admission_state['processed_roots'])
            new_failures = [r for r in records if r['candidate_id'] not in seen
                            and r.get('failure_evidence', {}).get('stage') == 'ordinary_legalization']
            reductions = []
            if new_failures:
                reductions = reduce_failed_bundles(preflight['data'], new_failures,
                    read_endpoint_slacks(preflight['placement_dir']/'endpoints.tsv'), entry=entry,
                    eligible=set(preflight['descriptors']['eligible_cells']),
                    protected=set(preflight['control_scope']['protected_incident_instances']),
                    ordinary_options=self.config['search']['ordinary_repair'],
                    capacity_options=self.config['search']['capacity_compensation'], options=reduction_options, processed=seen)
            for reduction in reductions:
                root = reduction['source_candidate_id']
                admission_state['processed_roots'][root] = {k: v for k, v in reduction.items() if k != 'descriptor'}
                if reduction['status'] == 'proposed':
                    admission_state['proposals'][root] = {
                        'descriptor': reduction['descriptor'],
                        'ordinary_plan_sha256': reduction['ordinary_plan_sha256'],
                        'admission_state': 'awaiting_admission'}
            additions.extend(_waiting_feedback_proposals(admission_state, records, pending))
            # Commit the produced proposals and processed markers together,
            # BEFORE any expansion/admission truncation or diagnostic append.
            _save_feedback_admission(admission_path, admission_state)
            preflight['failed_reduction_processed'] = set(admission_state['processed_roots'])
            for reduction in reductions:
                append_jsonl(design_root/'search/failed_bundle_reduction.jsonl', reduction)
        bulk_options = self.config["search"].get("endpoint_bulk", {})
        if bulk_options.get("enabled"):
            for record in leaders[:int(bulk_options["feedback_sources"])]:
                root = design_root / "candidates" / record["candidate_id"]
                current_endpoints = read_endpoint_slacks(root / "native/placement_sta/placement/endpoints.tsv")
                parent_observation=preflight['complement_observations'][record['candidate_id']]
                if bulk_options.get('frontier_policy')=='bidirectional_reported':
                    current_endpoints={'max':parent_observation['endpoint_slacks']}
                bulk = propose_bulk(preflight["data"], current_endpoints, entry=entry,
                    eligible=set(preflight["descriptors"]["eligible_cells"]),
                    protected=set(preflight["control_scope"]["protected_incident_instances"]),
                    reported_endpoints=set(), options=bulk_options, load_index=preflight.get("_direct_pin_index"),
                    reported_path_cells=supported_cells[record["candidate_id"]],
                    initial_targets=record["descriptor"]["targets"],
                    **observation_kwargs(bulk_options,preflight['control_scope'],parent_observation['paths'],
                        record['candidate_id'],parent_observation['observation_candidate_id']))
                for desc in bulk["descriptors"]:
                    targets = desc["targets"]
                    if len(targets) > int(bulk_options["residual_union_max_cells"]):
                        continue
                    if targets == record["descriptor"]["targets"]:
                        continue
                    value = {k:v for k,v in desc.items() if k not in ("candidate_id", "descriptor_digest")}
                    value["targets"] = targets
                    value["bulk_evidence"] = {**desc["bulk_evidence"],
                        "current_seed_candidate_id":record["candidate_id"],
                        "residual_endpoint_file_sha256":sha256(root / "native/placement_sta/placement/endpoints.tsv"),
                        "can_undo_nonanchor_parent_moves":True,
                        "native_union_measurement_required":True}
                    token = digest(value)
                    additions.append({**value, "candidate_id":"c_" + token[:20], "descriptor_digest":token})
        room = max(0, int(self.config['search']['descriptor_cap']) - len(pending))
        admitted = []
        expanded_count = 0
        if additions and room:
            known = {tuple(sorted(d['targets'].items())) for d in pending}
            known.update(tuple(sorted(r['descriptor']['targets'].items())) for r in records)
            expanded = expand_capacity_descriptors(preflight["data"],
                {**preflight["descriptors"], "descriptors":additions},
                read_endpoint_slacks(preflight["placement_dir"] / "endpoints.tsv"), entry=entry,
                options=self.config["search"]["capacity_compensation"], cap=int(options["descriptor_cap"]),
                feedback_records=records, baseline=baseline, known_targets=known,
                load_index=preflight.get("_direct_pin_index"))
            expanded_count = len(expanded['descriptors'])
            new = []
            for descriptor in expanded["descriptors"]:
                key = tuple(sorted(descriptor["targets"].items()))
                if key not in known:
                    known.add(key)
                    new.append(descriptor)
            admitted = admit_feedback(new, records, baseline, room)
            pending.extend(admitted)
        if admission_state is not None:
            _waiting_feedback_proposals(admission_state, records, pending)
            _save_feedback_admission(admission_path, admission_state)
        if additions or admission_state is not None:
            append_jsonl(design_root / "search" / "feedback_refresh.jsonl", {
                "after_candidate_attempts":len(records), "current_native_path_sources":[r["candidate_id"] for r in leaders],
                "new_descriptors":admitted, "unions_generated":len(unions),
                'feedback_expanded_count': expanded_count, 'pool_room_before_admission': room,
                'reduction_admission_states': {root: p['admission_state'] for root, p in admission_state['proposals'].items()} if admission_state else {},
                "fixed_B_reconstruction":True, "routed_feedback":False})

    def _run_design(self, design: str) -> dict[str, Any]:
        """Run one design in an isolated tree.

        The controller may run different designs concurrently, while all
        native stages still take the shared atomic memory reservation. Search
        candidates and final candidates within one design remain ordered so a
        frozen portfolio and its one-attempt ledger are deterministic.
        """
        design_root = self._design_root(design)
        ledger = InvocationLedger(design_root / "ledger.json")
        try:
            with self.resource_manager.reserve(f"{design}:preflight", workers=1):
                preflight = self._preflight(design, design_root)
        except Exception as exc:
            # Keep a durable per-design record so one bad input or exhausted
            # native stage cannot erase evidence for the other active designs.
            reason = f"preflight failed: {type(exc).__name__}: {exc}"
            preflight = {"design": design, "preflight": {"fresh_placement_metrics": {}, "fixed_B_sha256": self.search["designs"][design]["baseline_odb"]["sha256"]}, "preflight_failure": reason}
            write_json(design_root / "search" / "preflight_failure.json", {"schema": "general_reassign_preflight_failure_v1", "design": design, "reason": reason, "terminal": True})
            portfolio = {
                "schema": "general_reassign_frozen_portfolio_v1", "design": design,
                "algorithm_version": ALGORITHM_VERSION, "config_sha256": self.config_hash,
                "fixed_B_sha256": self.search["designs"][design]["baseline_odb"]["sha256"],
                "n_requested": self.n, "n_selected": 0, "shortage": self.n,
                "candidates": [], "frozen_unix": time.time(),
                "search_access_closed": True, "evaluator_metrics_accessed": False,
                "preflight_failed": True, "failure_reason": reason,
                "final_attempt_policy": "one per frozen candidate; no replacement",
            }
            write_json(design_root / "portfolio.json", portfolio)
            final_records: list[dict[str, Any]] = []
            report = self._publish(design, design_root, portfolio, final_records)
            report["status"] = "preflight_failed_fallback_B"
            report["preflight_failure"] = reason
            write_json(design_root / "reports" / "final_report.json", report)
            write_json(self.report_root / f"{design}.json", report)
            ledger.stage("preflight_failed", reason=reason, terminal=True)
            ledger.stage("final_evaluation_complete", candidate_count=0, router_calls=0, repeat_router_calls=0)
            return {"design": design, "report": report, "portfolio": portfolio, "records": [], "preflight": preflight}

        if (design_root / "portfolio.json").exists():
            portfolio = json.loads((design_root / "portfolio.json").read_text(encoding="utf-8"))
            records = [json.loads(path.read_text(encoding="utf-8")) for path in sorted((design_root / "candidates").glob("*/search_result.json"))]
        else:
            pending = _interleave_descriptors(preflight["descriptors"]["descriptors"])
            budget = int(self.config["search"]["native_candidate_evaluation_budget"])
            limit = min(budget, max(int(self.config["search"].get("minimum_native_evaluations", 16)), self.n * 2))
            records = []
            baseline = preflight["preflight"]["fresh_placement_metrics"]
            baseline_fingerprint = preflight["preflight"]["canonical_baseline_fingerprint"]
            while pending and len(records) < budget:
                if len(records) >= limit and len(unique_complete(records, baseline_fingerprint)) >= self.n:
                    break
                descriptor = self._next_search_descriptor(design_root, preflight, records, pending, budget)
                records.append(self._search_candidate(design, design_root, preflight, descriptor))
                path_options = self.config["search"].get("path_feedback", {})
                search_will_continue = len(records) < budget and not (
                    len(records) >= limit and len(unique_complete(records, baseline_fingerprint)) >= self.n)
                if path_options and search_will_continue and len(records) % int(path_options["feedback_refresh_interval"]) == 0:
                    with self.resource_manager.reserve(f"{design}:path_feedback_refresh"):
                        self._refresh_path_feedback(design, design_root, preflight, records, pending)
            write_json(design_root / "search" / "search_coverage.json", {
                "native_candidate_attempts":len(records), "remaining_descriptors":len(pending),
                "distinct_legal_nonbaseline_solutions":len(unique_complete(records, baseline_fingerprint)),
                "stopping_uses_physical_identity":True, "candidate_budget":budget})
            portfolio = self._freeze(design, design_root, preflight, records)
        ledger.stage("search_complete", candidate_count=len(records), complete_count=sum(record.get("status") == "complete" for record in records), n_selected=portfolio["n_selected"], frozen=bool(portfolio.get("search_access_closed")))
        final_records = [self._final_candidate(design, design_root, preflight, frozen) for frozen in portfolio["candidates"]]
        ledger.stage("final_evaluation_complete", candidate_count=len(final_records), router_calls=sum(record.get("native_calls", {}).get("detailed_route_iter1", 0) for record in final_records), repeat_router_calls=0)
        report = self._publish(design, design_root, portfolio, final_records)
        return {"design": design, "report": report, "portfolio": portfolio, "records": records + final_records, "preflight": preflight}

    def run(self) -> dict[str, Any]:
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.report_root.mkdir(parents=True, exist_ok=True)
        package_validation = validate_package(self.search_manifest_path, self.evaluation_manifest_path, require_image=True)
        write_json(self.report_root / "package_validation_runtime.json", package_validation)
        self._batch_id = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        all_reports: list[dict[str, Any]] = []
        portfolios: dict[str, dict[str, Any]] = {}
        records_by_design: dict[str, list[dict[str, Any]]] = {}
        preflights: dict[str, dict[str, Any]] = {}
        worker_count = max(1, min(self.effective_workers, len(self.designs)))
        with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="general-reassign") as executor:
            pending = {executor.submit(self._run_design, design): design for design in self.designs}
            completed: dict[str, dict[str, Any]] = {}
            for future in as_completed(pending):
                design = pending[future]
                completed[design] = future.result()
        for design in self.designs:
            item = completed[design]
            all_reports.append(item["report"])
            portfolios[design] = item["portfolio"]
            records_by_design[design] = item["records"]
            preflights[design] = item["preflight"]
        self._update_csv(all_reports, portfolios, records_by_design, preflights)
        write_json(self.report_root / "release_matrix.json", {"schema": "general_reassign_release_matrix_v1", "algorithm_version": ALGORITHM_VERSION, "config_sha256": self.config_hash, "active_designs": self.designs, "target_percent": float(self.config["objective"]["target_percent"]), "reports": [{"design": report["design"], "best": report["best"].get("candidate_id"), "target_met": [record.get("assessment", {}).get("target_met") for record in report["candidates"] if record.get("assessment")] } for report in all_reports], "same_release_and_config": True})
        return {"status": "complete", "algorithm_version": ALGORITHM_VERSION, "batch_id": self.batch_id, "designs": self.designs, "reports": all_reports, "effective_workers": self.effective_workers, "requested_workers": self.requested_workers}


def bundle_manifest_hash(bundle: Path) -> str:
    manifest = Path(bundle) / "manifest.json"
    return digest(json.loads(manifest.read_text(encoding="utf-8"))) if manifest.exists() else ""


def reports_by_design_metric(reports: list[dict[str, Any]], design: str, section: str, metric: str) -> Any:
    for report in reports:
        if report.get("design") == design:
            return report.get("baseline", {}).get(metric)
    return None
