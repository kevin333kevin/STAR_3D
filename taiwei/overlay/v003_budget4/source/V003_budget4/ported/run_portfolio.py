"""Feature-directed, bounded policy searches followed by one frozen final pool."""
import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from copy import deepcopy
import gc
import json
import os
from pathlib import Path
import resource
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "src"))
from general_reassign.common import append_jsonl, digest, sha256, write_json
from general_reassign.electrical.geometry_inputs import read_path_observations
from general_reassign.ledger import InvocationLedger
from general_reassign.inventory import parse
from general_reassign.common_run_collapse import (
    propose_featured_common_run_maps as propose_endpoint_coloring_maps)
from general_reassign.native_repair import (bound_path_evidence,
    next_descriptor as next_native_repair_descriptor, observation_candidate_ids)
from general_reassign.paired_interaction import (endpoint_contrasts,
    next_interaction_descriptor)
from general_reassign.path_feedback import read_native_paths
from general_reassign.policy_portfolio import (characterize,
    policy_weights, select_distinct)
from general_reassign.propose import read_endpoint_slacks
from general_reassign.response_portfolio import endpoint_profile
from general_reassign.response_union import (analyze_response_unions,
    materialize_registry as materialize_response_union_registry)
from general_reassign.selection import select_portfolio
from general_reassign.feedback_cache import cached_feedback_inventory
from general_reassign.workflow import GeneralReassignWorkflow
from general_reassign.budget4_rules import representative_registry


PRECURSOR_POLICIES = ("grt_joint_partition", "grt_paired_interaction",
                      "grt_native_repair")
ADAPTIVE_POLICIES = ("grt_response_union", "grt_endpoint_coloring")
# Retained for the synthetic controller API.  The configured fourth arm can
# either be fixed endpoint coloring or selected from fresh GRT responses.
POLICIES = PRECURSOR_POLICIES + ("grt_endpoint_coloring",)
RESPONSE_UNION_OPTIONS = {
    "enabled": True, "exclusive": True,
    "defer_geometry_to_native_tier_dpl": True,
    "max_endpoint_keys": 250000, "max_parents": 16,
    "max_parent_regression_percent": 1.0,
    "min_parent_win_loss_ratio": 2.0,
    "subset_state_cap": 32768, "max_targets": 64,
    "gate_min_arity": 3,
    "gate_min_predicted_gain_percent": 5.0,
    "tradeoff_recovery_min_predicted_gain_percent": 1.0,
    "max_collateral": 8, "max_rows": 64, "max_slots": 64,
    "row_scan_cap": 512, "state_cap_per_seed": 8192,
    "solutions_per_seed": 1, "search_radius_um": 50,
    "helper_wall_seconds": 10, "helper_cpu_seconds": 8,
    "helper_memory_mib": 1024,
    "max_representative_paths": 64,
    "max_path_stages": 4096, "max_pin_records": 8192,
    "max_helper_io_bytes": 16777216,
}


def program_source_sha256():
    files = [HERE / "run_portfolio.py"]
    files.extend(sorted((HERE / "src/general_reassign").rglob("*.py")))
    files.extend(sorted((HERE / "src/general_reassign").glob("*.tcl")))
    return digest([(str(path.relative_to(HERE)), sha256(path)) for path in files])


def policy_config(common, policy):
    config = deepcopy(common)
    config["policy_id"] = policy
    config["search"]["early_rc_stage"] = "placement" if policy == "placement_mixed" else "global_route"
    config["search"]["grt_enabled"] = policy != "placement_mixed"
    if policy == "grt_path_partition":
        config["search"]["path_partition"] = {
            "enabled": True, "exclusive": True, "representative_budget": 8,
            "segment_lengths": [4, 8, 16], "segment_cap": 24, "descriptor_cap": 64,
            "minimum_native_fraction": 0.75}
    if policy == "grt_joint_partition":
        config["search"]["joint_partition"] = {
            "enabled": True, "exclusive": True, "max_windows": 8,
            "window_selection": "stage_exposure_split",
            "max_window_cells": 8, "states_per_window": 256,
            "variants_per_window": 8, "descriptor_cap": 64,
            "minimum_native_fraction": 0.75}
    if policy == "grt_native_repair":
        config["search"]["native_repair"] = {
            "enabled": True, "exclusive": True,
            "trajectories": 2, "steps_per_trajectory": 2,
            "max_targets": 12, "max_edit_cells": 3,
            "max_collateral": 4, "max_rows": 12, "max_slots": 8,
            "row_scan_cap": 128, "state_cap_per_seed": 4096,
            "solutions_per_seed": 1, "search_radius_um": 50,
            "helper_wall_seconds": 5, "helper_cpu_seconds": 4,
            "helper_memory_mib": 256,
            "max_representative_paths": 64,
            "max_path_stages": 4096, "max_pin_records": 8192,
            "max_loaded_parents_per_trajectory": 4,
            "max_helper_io_bytes": 16777216}
    if policy == "grt_response_union":
        config["search"]["response_union"] = deepcopy(
            RESPONSE_UNION_OPTIONS)
    if policy == "grt_endpoint_coloring":
        config["search"]["endpoint_coloring"] = {
            "enabled": True, "exclusive": True,
            "solver_mode": config.get("policy_portfolio", {}).get(
                "endpoint_coloring_solver_mode", "variable_coloring"),
            "defer_geometry_to_native_tier_dpl": True,
            "max_representative_paths": 256, "max_path_stages": 16384,
            "endpoints_per_context": 16, "paths_per_context": 32,
            "arcs_per_context": 192, "variables_per_context": 160,
            "core_arc_reserve": 128, "core_variable_reserve": 64,
            "core_driver_reserve": 24,
            "delay_driver_reserve": 40,
            "anchors_per_context": 6, "component_terminal_cap": 4096,
            "max_inventory_instances": 250000,
            "max_component_groups": 250000,
            "max_component_terminals_total": 1000000,
            "max_endpoint_table": 250000, "max_input_paths": 10000,
            "max_rows": 250000, "max_nets": 250000,
            "max_net_pins": 1000000, "max_library_bytes": 134217728,
            "beam_width": 16, "children_per_state": 16,
            "states_per_role": 2048, "retained_states": 8,
            "max_moves": 80,
            "max_targets": 80, "max_collateral": 8,
            "geometry_max_rows": 32, "geometry_max_slots": 32,
            "row_scan_cap": 512, "geometry_states_per_map": 2048,
            "geometry_alternatives_per_slot": 4,
            "geometry_helper_memory_mib": 256,
            "geometry_helper_cpu_seconds": 2,
            "geometry_helper_wall_seconds": 2.5,
            "geometry_max_helper_io_bytes": 16777216,
            "search_radius_um": 50,
            "helper_memory_mib": 1024, "helper_cpu_seconds": 60,
            "helper_wall_seconds": 80,
            "max_helper_io_bytes": 67108864}
        config["search"]["endpoint_coloring"].update({
            "critical_cone_max_groups": 8,
            "critical_cone_max_trunk_cells": 8,
            "critical_cone_near_fraction": 0.8,
            "critical_cone_max_donors": 48,
            "critical_cone_donor_beam_width": 4,
            "critical_cone_donor_branch_width": 8,
            "critical_prefix_max_components": 8,
            "critical_prefix_max_group_cells": 16,
            "critical_prefix_max_intent": 64,
            "critical_prefix_max_targets": 160,
            "critical_prefix_max_donors": 128,
            "critical_prefix_donor_beam_width": 4,
            "critical_prefix_donor_branch_width": 8,
            "common_run_min_endpoints": 100,
            "common_run_min_runs": 8,
            "common_run_min_cells": 32,
            "common_run_max_runs": 24,
            "common_run_max_cells": 96,
            "common_run_max_targets": 160,
            "common_run_max_donors": 128,
            "common_run_donor_beam_width": 4,
            "common_run_donor_branch_width": 8,
            "extended_prefix_near_fraction": 0.5,
            "extended_prefix_min_endpoints": 200,
            "extended_prefix_max_components": 12,
            "extended_prefix_max_group_cells": 16,
            "extended_prefix_max_intent": 80,
            "extended_prefix_max_targets": 160,
            "extended_prefix_max_donors": 128,
            "extended_prefix_donor_beam_width": 4,
            "extended_prefix_donor_branch_width": 8,
        })
    if policy in ADAPTIVE_POLICIES:
        config["search"].setdefault("ordinary_repair", {})[
            "native_tier_dpl"] = {
                "enabled": True,
                "temporary_overlap_allowed_on_both_dies": True,
                "final_overlap_allowed": False,
            }
    if policy == "grt_paired_interaction":
        config["search"]["paired_interaction"] = {
            "enabled": True, "exclusive": True,
            "max_endpoint_neighborhoods": 8,
            "max_blocks": 16, "max_pairs": 8, "max_block_cells": 3,
            "capacity_probe_cap": 32, "capacity_probes_per_endpoint": 4,
            "scheduled_pair_count": 1, "continuation_cap": 1,
            "pair_build_state_cap": 4096, "pair_build_wall_seconds": 15,
            "max_targets": 12, "continuation_pool_cap": 16,
            "max_collateral": 4, "max_cells": 16, "state_cap": 32768,
            "state_cap_per_seed": 4096, "descriptor_cap": 32,
            "capacity_variants_per_member": 2, "member_wall_seconds": 8,
            "max_rows": 12, "max_slots": 8, "row_scan_cap": 128,
            "search_radius_um": 50, "design_wall_seconds": 60,
            "helper_wall_seconds": 5, "helper_cpu_seconds": 4,
            "helper_memory_mib": 256}
    if policy in ("grt_paired_interaction", "grt_endpoint_coloring",
                  "grt_path_partition", "grt_native_repair",
                  "grt_response_union", "grt_joint_partition"):
        config["search"]["paired_closure"]["enabled"] = False
        config["search"]["endpoint_bulk"]["enabled"] = False
        config["search"]["direct_launch_exploration"]["enabled"] = False
        # Preserve the new mixed-assignment state classes at dispatch. Complete
        # fresh GRT/STA, not a marginal cap surrogate, chooses successful moves.
        config["search"]["electrical_rank"]["enabled"] = False
    if policy in ("grt_paired_interaction", "grt_endpoint_coloring",
                  "grt_response_union", "grt_joint_partition"):
        config["search"].setdefault("complement_order", {})["enabled"] = False
    if policy == "grt_native_repair":
        config["search"].setdefault("complement_order", {})["enabled"] = False
        config["search"]["failed_bundle_reduction"]["enabled"] = False
    return config


def evaluate_parallel_candidate(wf, design, pre, descriptor):
    import sys
    driver=sys.modules.get('__main__')
    if hasattr(driver,'COUNTERS'):
        driver.COUNTERS.clear()
    started=time.perf_counter()
    cpu=time.process_time()
    try:
        return wf._search_candidate(design,wf.out_root,pre,descriptor)
    finally:
        import sys
        driver=sys.modules.get('__main__')
        if hasattr(driver,'COUNTERS') and hasattr(driver,'ROOT'):
            write_json(driver.ROOT/('candidate_profile_'+descriptor['candidate_id']+'.json'),dict(
                candidate_id=descriptor['candidate_id'],host_cpu_s=time.process_time()-cpu,
                wall_s=time.perf_counter()-started,profile=list(driver.COUNTERS.values())))


class Study:
    def __init__(self, out, common):
        self.out, self.common = out, common
        self.started = time.time()

    def event(self, phase, **fields):
        item = {"unix": time.time(), "phase": phase, **fields}
        append_jsonl(self.out / "events.jsonl", item)
        print(json.dumps(item), flush=True)

    def workflow(self, design, policy):
        root = self.out / design / "policies" / policy
        root.mkdir(parents=True)
        config_path = root / "config.json"
        write_json(config_path, policy_config(self.common, policy))
        return GeneralReassignWorkflow(work_root=HERE, out_root=root,
            search_manifest_path=HERE / "search_inputs.json", evaluation_manifest_path=HERE / "evaluation_inputs.json",
            config_path=config_path, designs=[design], n=self.common["policy_portfolio"]["final_n"], max_workers=1)

    def preflight(self, wf, design, policy):
        self.event("preflight_start", design=design, policy=policy)
        with wf.resource_manager.reserve(f"{design}:{policy}:preflight"):
            pre = wf._preflight(design, wf.out_root)
        self.event("preflight_complete", design=design, policy=policy,
                   stage=pre["preflight"]["early_rc_stage"], baseline=pre["preflight"]["fresh_placement_metrics"])
        return pre

    def search_arm(self, wf, design, policy, budget, pre=None,
                   union_parents=None, union_choice=None):
        pre = pre or self.preflight(wf, design, policy)
        baseline = pre["preflight"]["fresh_placement_metrics"]
        records, pending = [], list(pre["descriptors"]["descriptors"])
        terminal_error = None
        repair_executor = None
        repair_pending = None
        interaction_arm = policy == "grt_paired_interaction"
        geometry_arm = policy == "grt_timing_geometry"
        repair_arm = policy == "grt_native_repair"
        load_arm = policy == "grt_endpoint_coloring"
        union_arm = policy == "grt_response_union"
        interaction_state_path = wf.out_root / "search/paired_interaction_dispatch_state.json"
        interaction_state = {}
        interaction_binding = {
            "algorithm_version": wf.config.get(
                "algorithm_version", self.common.get("algorithm_version")),
            "config_sha256": getattr(wf, "config_hash", None),
            "fixed_B_sha256": pre["preflight"].get("fixed_B_sha256"),
        }
        if interaction_arm and interaction_state_path.exists():
            interaction_state = json.loads(interaction_state_path.read_text())
            if interaction_state.get("binding") != interaction_binding:
                raise ValueError("paired interaction dispatch state binding mismatch")
            pending_by_id = {item["candidate_id"]: item for item in pending}
            for candidate_id in interaction_state.get("dispatched_ids", ()):
                descriptor = pending_by_id.get(candidate_id)
                if descriptor in pending:
                    pending.remove(descriptor)
                result_path = (wf.out_root / "candidates" / candidate_id /
                               "search_result.json")
                if result_path.exists():
                    record = json.loads(result_path.read_text())
                    if record.get("status") not in {"complete", "failed"}:
                        record = {"candidate_id": candidate_id,
                                  "descriptor": descriptor or record.get("descriptor", {}),
                                  "status": "failed", "physical_passed": False,
                                  "timing_passed": False,
                                  "failure_reason": "interrupted_after_dispatch"}
                else:
                    record = {"candidate_id": candidate_id,
                              "descriptor": descriptor or {}, "status": "failed",
                              "physical_passed": False, "timing_passed": False,
                              "failure_reason": "interrupted_after_dispatch"}
                records.append(record)
        elif interaction_arm:
            interaction_state = {"binding": interaction_binding}
        geometry_state_path = wf.out_root / "search/timing_geometry_dispatch_state.json"
        geometry_state = {}
        geometry_binding = {
            "algorithm_version": wf.config.get(
                "algorithm_version", self.common.get("algorithm_version")),
            "config_sha256": getattr(wf, "config_hash", None),
            "fixed_B_sha256": pre["preflight"].get("fixed_B_sha256"),
        }
        if geometry_arm and geometry_state_path.exists():
            geometry_state = json.loads(geometry_state_path.read_text())
            if geometry_state.get("binding") != geometry_binding:
                raise ValueError("timing geometry dispatch state binding mismatch")
            pending_by_id = {item["candidate_id"]: item for item in pending}
            for candidate_id in geometry_state.get("dispatched_ids", ()):
                descriptor = pending_by_id.get(candidate_id)
                if descriptor in pending:
                    pending.remove(descriptor)
                result_path = (wf.out_root / "candidates" / candidate_id /
                               "search_result.json")
                if result_path.exists():
                    record = json.loads(result_path.read_text())
                    if record.get("status") not in {"complete", "failed"}:
                        record = {"candidate_id": candidate_id,
                                  "descriptor": descriptor or record.get("descriptor", {}),
                                  "status": "failed", "physical_passed": False,
                                  "timing_passed": False,
                                  "failure_reason": "interrupted_after_dispatch"}
                else:
                    record = {"candidate_id": candidate_id,
                              "descriptor": descriptor or {}, "status": "failed",
                              "physical_passed": False, "timing_passed": False,
                              "failure_reason": "interrupted_after_dispatch"}
                records.append(record)
        elif geometry_arm:
            geometry_state = {"binding": geometry_binding}
        repair_state_path = wf.out_root / "search/native_repair_dispatch_state.json"
        repair_state = {}
        repair_binding = {
            "algorithm_version": wf.config.get(
                "algorithm_version", self.common.get("algorithm_version")),
            "config_sha256": getattr(wf, "config_hash", None),
            "fixed_B_sha256": pre["preflight"].get("fixed_B_sha256"),
            "approved_sdc_sha256": pre["preflight"].get("approved_sdc_sha256"),
            "bundle_manifest_sha256": pre["preflight"].get(
                "bundle_manifest_sha256"),
            "program_source_sha256": program_source_sha256(),
        }
        if repair_arm and repair_state_path.exists():
            repair_state = json.loads(repair_state_path.read_text())
            if repair_state.get("binding") != repair_binding:
                raise ValueError("native repair dispatch state binding mismatch")
            pending_by_id = {item["candidate_id"]: item for item in pending}
            for candidate_id in repair_state.get("dispatched_ids", ()):
                descriptor = repair_state.get("descriptors", {}).get(
                    candidate_id, pending_by_id.get(candidate_id))
                if descriptor in pending:
                    pending.remove(descriptor)
                result_path = (wf.out_root / "candidates" / candidate_id /
                               "search_result.json")
                if result_path.exists():
                    record = json.loads(result_path.read_text())
                    if record.get("status") not in {"complete", "failed"}:
                        record = {"candidate_id": candidate_id,
                                  "descriptor": descriptor or record.get("descriptor", {}),
                                  "status": "failed", "physical_passed": False,
                                  "timing_passed": False,
                                  "failure_reason": "interrupted_after_dispatch"}
                else:
                    record = {"candidate_id": candidate_id,
                              "descriptor": descriptor or {}, "status": "failed",
                              "physical_passed": False, "timing_passed": False,
                              "failure_reason": "interrupted_after_dispatch"}
                records.append(record)
        elif repair_arm:
            repair_state = {"binding": repair_binding}
        load_state_path = wf.out_root / "search/endpoint_coloring_dispatch_state.json"
        load_binding = {
            "schema": "general_reassign_endpoint_coloring_dispatch_v1",
            "algorithm_version": wf.config.get(
                "algorithm_version", self.common.get("algorithm_version")),
            "config_sha256": getattr(wf, "config_hash", None),
            "fixed_B_sha256": pre["preflight"].get("fixed_B_sha256"),
            "approved_sdc_sha256": pre["preflight"].get("approved_sdc_sha256"),
            "bundle_manifest_sha256": pre["preflight"].get(
                "bundle_manifest_sha256"),
            "program_source_sha256": program_source_sha256(),
        }
        load_state = {}
        if load_arm:
            if load_state_path.exists():
                load_state = json.loads(load_state_path.read_text())
                if load_state.get("binding") != load_binding:
                    raise ValueError("endpoint-coloring dispatch state binding mismatch")
                pending = list(load_state["descriptors"])
            else:
                entry = wf.search["designs"][design]
                endpoints = read_endpoint_slacks(
                    pre["placement_dir"] / "endpoints.tsv")["max"]
                paths = read_native_paths(
                    pre["placement_dir"] / "setup_paths.rpt", pre["data"])
                observations = read_path_observations(
                    pre["placement_dir"] / "setup_paths.rpt")
                pending, load_diagnostics = propose_endpoint_coloring_maps(
                    pre["data"], observations, paths, endpoints,
                    library_paths=sorted(pre["bundle"].glob("lib_*.lib")),
                    suffixes=entry["tier_master_suffixes"],
                    eligible=set(pre["descriptors"]["eligible_cells"]),
                    protected=set(pre["control_scope"][
                        "protected_incident_instances"]),
                    capacity_fraction=entry["constraints"]["tier_capacity"],
                    displacement_cap_um=entry["constraints"].get(
                        "ordinary_max_displacement_um"),
                    capacity_options=wf.config["search"][
                        "capacity_compensation"],
                    options=wf.config["search"]["endpoint_coloring"])
                pending, reduction = representative_registry(pending, budget)
                write_json(wf.out_root / 'search/budget4_representatives.json', reduction)
                load_state = {"binding": load_binding,
                              # This is the immutable all-eight registry.  The
                              # work queue below is a separate list so dispatch
                              # retains restart records on disk.
                              "descriptors": deepcopy(pending),
                              "dispatched_ids": [],
                              "dispatch_count": 0}
                # Save the complete eight-slot candidate registry before the
                # first native call; later measurements cannot alter it.
                write_json(load_state_path, load_state)
                write_json(wf.out_root / "search/endpoint_coloring_diagnostics.json",
                           load_diagnostics)
            pending_by_id = {item["candidate_id"]: item for item in pending}
            dispatched = list(load_state.get("dispatched_ids", ()))
            for candidate_id in dispatched:
                descriptor = pending_by_id.get(candidate_id)
                if descriptor in pending:
                    pending.remove(descriptor)
                result_path = (wf.out_root / "candidates" / candidate_id /
                               "search_result.json")
                if result_path.exists():
                    record = json.loads(result_path.read_text())
                    if record.get("status") not in {"complete", "failed"}:
                        record = {"candidate_id": candidate_id,
                                  "descriptor": descriptor or record.get("descriptor", {}),
                                  "status": "failed", "physical_passed": False,
                                  "timing_passed": False,
                                  "failure_reason": "interrupted_after_dispatch"}
                else:
                    record = {"candidate_id": candidate_id,
                              "descriptor": descriptor or {}, "status": "failed",
                              "physical_passed": False, "timing_passed": False,
                              "failure_reason": "interrupted_after_dispatch"}
                records.append(record)
        union_state_path = wf.out_root / "search/response_union_registry.json"
        union_state = {}
        if union_arm:
            if union_parents is None or union_choice is None:
                raise ValueError("response union requires bound precursor evidence")
            union_options = wf.config["search"]["response_union"]
            baseline_endpoints = read_endpoint_slacks(
                pre["placement_dir"] / "endpoints.tsv")["max"]
            slots, union_diagnostics = analyze_response_unions(
                baseline_endpoints, baseline, union_parents, union_options,
                data=pre["data"])
            if (not union_diagnostics["response_union_admissible"]
                    or union_diagnostics["baseline_endpoint_sha256"]
                    != union_choice["baseline_endpoint_sha256"]):
                raise ValueError("response-union admission changed at selected fresh B")
            precursor_source_bindings = union_choice.get(
                "precursor_bindings", ())
            if precursor_source_bindings and any(
                    row.get("fixed_B_sha256") != pre["preflight"].get(
                        "fixed_B_sha256")
                    or row.get("approved_sdc_sha256") != pre["preflight"].get(
                        "approved_sdc_sha256")
                    for row in precursor_source_bindings):
                raise ValueError("response-union selected-arm B/SDC binding mismatch")
            union_binding = {
                "schema": "same_invocation_grt_response_union_binding_v1",
                "algorithm_version": wf.config.get(
                    "algorithm_version", self.common.get("algorithm_version")),
                "config_sha256": getattr(wf, "config_hash", None),
                "fixed_B_sha256": pre["preflight"].get("fixed_B_sha256"),
                "approved_sdc_sha256": pre["preflight"].get(
                    "approved_sdc_sha256"),
                "bundle_manifest_sha256": pre["preflight"].get(
                    "bundle_manifest_sha256"),
                "program_source_sha256": program_source_sha256(),
                "baseline_endpoint_sha256": union_diagnostics[
                    "baseline_endpoint_sha256"],
                "precursor_source_bindings_sha256": digest(
                    precursor_source_bindings),
                "precursor_evidence_sha256": digest([{
                    "policy": parent["policy"],
                    "candidate_id": parent["candidate_id"],
                    "canonical_solution_fingerprint": parent.get(
                        "canonical_solution_fingerprint"),
                    "metrics": parent["metrics"],
                    "descriptor_digest": parent["descriptor"].get(
                        "descriptor_digest"),
                    "ordinary_footprint_sha256": digest(
                        parent.get("ordinary_footprint", ())),
                    "hbt_footprint_sha256": digest(
                        parent.get("hbt_footprint", ())),
                    "endpoint_sha256": digest(sorted(
                        parent["endpoints"].items())),
                } for parent in union_parents]),
            }
            if union_state_path.exists():
                union_state = json.loads(union_state_path.read_text())
                if union_state.get("binding") != union_binding:
                    raise ValueError("response-union registry binding mismatch")
            else:
                union_options = wf.config["search"]["response_union"]
                baseline_paths, baseline_path_bounds = bound_path_evidence(
                    read_native_paths(pre["placement_dir"] /
                                      "setup_paths.rpt", pre["data"]),
                    max_representatives=union_options[
                        "max_representative_paths"],
                    max_stages=union_options["max_path_stages"],
                    max_pin_records=union_options["max_pin_records"])
                entry = wf.search["designs"][design]
                union_state = materialize_response_union_registry(
                    slots, union_diagnostics, data=pre["data"],
                    eligible=set(pre["descriptors"]["eligible_cells"]),
                    protected=set(pre["control_scope"][
                        "protected_incident_instances"]),
                    suffixes=entry["tier_master_suffixes"],
                    capacity_fraction=entry["constraints"]["tier_capacity"],
                    displacement_cap_um=entry["constraints"].get(
                        "ordinary_max_displacement_um"),
                    capacity_options=wf.config["search"][
                        "capacity_compensation"],
                    options=union_options,
                    baseline_endpoints=baseline_endpoints,
                    baseline_paths=baseline_paths, binding=union_binding)
                write_json(wf.out_root /
                    "search/response_union_path_bounds.json",
                    baseline_path_bounds)
                # All eight descriptors and charged failures are durable before
                # the first native candidate can begin.
                write_json(union_state_path, union_state)
                write_json(wf.out_root /
                    "search/response_union_diagnostics.json",
                    union_diagnostics)
            pending = list(union_state["descriptors"])
            pending_by_id = {item["candidate_id"]: item for item in pending}
            for candidate_id in union_state.get("dispatched_ids", ()):
                descriptor = pending_by_id.get(candidate_id)
                if descriptor in pending:
                    pending.remove(descriptor)
                result_path = (wf.out_root / "candidates" / candidate_id /
                               "search_result.json")
                if result_path.exists():
                    record = json.loads(result_path.read_text())
                    if record.get("status") not in {"complete", "failed"}:
                        record = {"candidate_id": candidate_id,
                                  "descriptor": descriptor or record.get(
                                      "descriptor", {}),
                                  "status": "failed", "physical_passed": False,
                                  "timing_passed": False,
                                  "failure_reason": "interrupted_after_dispatch"}
                else:
                    record = {"candidate_id": candidate_id,
                              "descriptor": descriptor or {},
                              "status": "failed", "physical_passed": False,
                              "timing_passed": False,
                              "failure_reason": "interrupted_after_dispatch"}
                records.append(record)
        write_json(wf.out_root / "allocated_budget.json", {"attempts": budget, "final_calls_during_search": 0})
        while pending and len(records) < budget:
            try:
                descriptor = None
                if interaction_arm:
                    endpoint_tables = {}
                    for record in records:
                        if record.get("status") != "complete":
                            continue
                        endpoint_path = (wf.out_root / "candidates" /
                            record["candidate_id"] /
                            "native/placement_sta/placement/endpoints.tsv")
                        if endpoint_path.exists():
                            endpoint_tables[record["candidate_id"]] = \
                                read_endpoint_slacks(endpoint_path)["max"]
                    endpoint_baseline = read_endpoint_slacks(
                        pre["placement_dir"] / "endpoints.tsv")["max"]
                    descriptor, dispatch = next_interaction_descriptor(
                        pending, records, interaction_state,
                        endpoint_tables=endpoint_tables,
                        baseline=endpoint_baseline,
                        pair_count=wf.config['search']['paired_interaction']['scheduled_pair_count'],
                        continuation_cap=wf.config['search']['paired_interaction']['continuation_cap'])
                    write_json(interaction_state_path, interaction_state)
                    append_jsonl(wf.out_root /
                        "search/paired_interaction_dispatch_events.jsonl", dispatch)
                    write_json(wf.out_root /
                        "search/paired_interaction_contrasts.json", {
                            "schema": "general_reassign_paired_interaction_contrasts_v1",
                            "uses_routed_metrics": False,
                            "rows": endpoint_contrasts(
                                records, endpoint_tables, endpoint_baseline)})
                    if descriptor is None:
                        generic = [item for item in pending
                                   if item.get("family") != "paired_interaction_search"]
                        if not generic:
                            break
                        descriptor = wf._next_search_descriptor(
                            wf.out_root, pre, records, generic, budget)
                        pending.remove(descriptor)
                        interaction_state.setdefault("dispatched_ids", []).append(
                            descriptor["candidate_id"])
                        interaction_state["dispatch_count"] = int(
                            interaction_state.get("dispatch_count", 0)) + 1
                        write_json(interaction_state_path, interaction_state)
                elif load_arm:
                    descriptor = pending.pop(0)
                    load_state.setdefault("dispatched_ids", []).append(
                        descriptor["candidate_id"])
                    load_state["dispatch_count"] = len(
                        load_state["dispatched_ids"])
                    write_json(load_state_path, load_state)
                elif repair_arm:
                    baseline_endpoints = read_endpoint_slacks(
                        pre["placement_dir"] / "endpoints.tsv")["max"]
                    repair_options = wf.config["search"]["native_repair"]
                    baseline_paths, baseline_path_bounds = bound_path_evidence(
                        read_native_paths(pre["placement_dir"] /
                                          "setup_paths.rpt", pre["data"]),
                        max_representatives=repair_options[
                            "max_representative_paths"],
                        max_stages=repair_options["max_path_stages"],
                        max_pin_records=repair_options["max_pin_records"])
                    observations = {}
                    observation_bounds = {}
                    load_ids = observation_candidate_ids(
                        records, baseline,
                        per_trajectory=repair_options[
                            "max_loaded_parents_per_trajectory"])
                    for record in records:
                        if (record.get("status") != "complete"
                                or not record.get("physical_passed")
                                or not record.get("timing_passed")
                                or record.get("candidate_id") not in load_ids):
                            continue
                        candidate_root = (wf.out_root / "candidates" /
                                          record["candidate_id"])
                        endpoint_path = (candidate_root /
                            "native/placement_sta/placement/endpoints.tsv")
                        path_report = (candidate_root /
                            "native/placement_sta/placement/setup_paths.rpt")
                        inventory = record.get("geometry_inventory", {}).get("path")
                        if endpoint_path.exists() and path_report.exists() and inventory:
                            bounded_paths, bounds = bound_path_evidence(
                                read_native_paths(path_report,
                                                  cached_feedback_inventory(Path(inventory))),
                                max_representatives=repair_options[
                                    "max_representative_paths"],
                                max_stages=repair_options["max_path_stages"],
                                max_pin_records=repair_options[
                                    "max_pin_records"])
                            observations[record["candidate_id"]] = {
                                "endpoints": read_endpoint_slacks(endpoint_path)["max"],
                                "paths": bounded_paths,
                            }
                            observation_bounds[record["candidate_id"]] = bounds
                    write_json(wf.out_root /
                        "search/native_repair_observation_bounds.json", {
                            "baseline": baseline_path_bounds,
                            "parents": observation_bounds,
                            "loaded_parent_ids": sorted(load_ids),
                            "complete_endpoint_vectors_untruncated": True,
                        })
                    entry = wf.search["designs"][design]
                    descriptor, dispatch = next_native_repair_descriptor(
                        pending, records, repair_state, data=pre["data"],
                        baseline_endpoints=baseline_endpoints,
                        baseline_paths=baseline_paths,
                        observations=observations,
                        baseline_metrics=baseline,
                        eligible=set(pre["descriptors"]["eligible_cells"]),
                        protected=set(pre["control_scope"][
                            "protected_incident_instances"]),
                        suffixes=entry["tier_master_suffixes"],
                        capacity_fraction=entry["constraints"]["tier_capacity"],
                        displacement_cap_um=entry["constraints"].get(
                            "ordinary_max_displacement_um"),
                        capacity_options=wf.config["search"][
                            "capacity_compensation"],
                        options=repair_options)
                    # The complete descriptor, including its adaptive branch,
                    # is durable before any native invocation begins.
                    write_json(repair_state_path, repair_state)
                    append_jsonl(wf.out_root /
                        "search/native_repair_dispatch_events.jsonl", dispatch)
                    if descriptor is None:
                        break
                elif union_arm:
                    descriptor = pending.pop(0)
                    union_state.setdefault("dispatched_ids", []).append(
                        descriptor["candidate_id"])
                    union_state["dispatch_count"] = len(
                        union_state["dispatched_ids"])
                    write_json(union_state_path, union_state)
                else:
                    descriptor = wf._next_search_descriptor(
                        wf.out_root, pre, records, pending, budget)
            except Exception as exc:
                terminal_error = f"dispatch: {type(exc).__name__}: {exc}"
                break
            self.event("candidate_start", design=design, policy=policy, attempt=len(records)+1,
                       candidate_id=descriptor["candidate_id"], family=descriptor["family"], targets=len(descriptor["targets"]))
            if descriptor.get("host_failure"):
                record = {"candidate_id": descriptor["candidate_id"], "descriptor": descriptor,
                          "status": "failed", "physical_passed": False, "timing_passed": False,
                          "failure_reason": descriptor["host_failure"]["reason"],
                          "native_attempted": False,
                          "host_failure_consumed_attempt": True}
                candidate_root = wf.out_root / "candidates" / descriptor["candidate_id"]
                candidate_root.mkdir(parents=True, exist_ok=True)
                write_json(candidate_root / "search_result.json", record)
            else:
                try:
                    if repair_arm:
                        if repair_executor is None:
                            repair_executor=ProcessPoolExecutor(max_workers=2)
                        if len(records)%2==0:
                            repair_pending=repair_executor.submit(evaluate_parallel_candidate,
                                wf,design,pre,descriptor)
                            records.append(dict(candidate_id=descriptor['candidate_id'],descriptor=descriptor,
                                status='pending_other_trajectory',physical_passed=False,timing_passed=False))
                            self.event('candidate_queued',design=design,policy=policy,attempt=len(records),
                                candidate_id=descriptor['candidate_id'],parallel_scope='independent_repair_trajectory')
                            continue
                        current=repair_executor.submit(evaluate_parallel_candidate,wf,design,pre,descriptor)
                        if repair_pending is not None:
                            previous=repair_pending.result()
                            records[-1]=previous
                            self.event('candidate_complete',design=design,policy=policy,attempt=len(records),
                                **{k:previous.get(k) for k in ('candidate_id','status','failure_reason','metrics')})
                            repair_pending=None
                        record=current.result()
                    else:
                        record = wf._search_candidate(design, wf.out_root, pre, descriptor)
                except Exception as exc:
                    terminal_error = f"candidate: {type(exc).__name__}: {exc}"
                    record = {"candidate_id": descriptor["candidate_id"], "descriptor": descriptor,
                              "status": "failed", "physical_passed": False, "timing_passed": False,
                              "failure_reason": terminal_error}
            records.append(record)
            self.event("candidate_complete", design=design, policy=policy, attempt=len(records),
                       **{k: record.get(k) for k in ("candidate_id", "status", "failure_reason", "metrics")})
            if terminal_error:
                break
            interval = wf.config["search"]["path_feedback"]["feedback_refresh_interval"]
            if (not interaction_arm and not geometry_arm and not repair_arm
                    and not load_arm and not union_arm
                    and len(records) < budget
                    and len(records) % interval == 0):
                try:
                    with wf.resource_manager.reserve(f"{design}:{policy}:feedback"):
                        wf._refresh_path_feedback(design, wf.out_root, pre, records, pending)
                except Exception as exc:
                    terminal_error = f"feedback: {type(exc).__name__}: {exc}"
                    break
        if repair_pending is not None:
            previous=repair_pending.result()
            records[-1]=previous
            self.event('candidate_complete',design=design,policy=policy,attempt=len(records),
                **{k:previous.get(k) for k in ('candidate_id','status','failure_reason','metrics')})
        if repair_executor is not None:
            repair_executor.shutdown()
        write_json(wf.out_root / "search_complete.json", {"attempts": len(records), "allocated": budget,
                   "terminal_error": terminal_error, "completed_candidates_preserved": True,
                   "legal": sum(r.get("status") == "complete" for r in records), "early_rc_stage": wf.config["search"]["early_rc_stage"]})
        if terminal_error:
            self.event("policy_stopped_with_preserved_candidates", design=design, policy=policy,
                       error=terminal_error, attempts=len(records))
        # Release model caches and per-candidate feature indexes. Final audits
        # need fixed B and controls; no early timing observation is recomputed.
        minimal = {"data": pre["data"], "control_scope": pre["control_scope"], "preflight": pre["preflight"]}
        for key in list(pre):
            if key.startswith("_"):
                del pre[key]
        return {"wf": wf, "records": records, "baseline": baseline, "pre": minimal, "terminal_error": terminal_error}

    def response_union_sources(self, arms):
        """Load complete same-stage precursor evidence with an exact B join."""
        parents = []
        baseline_endpoints = None
        baseline_metrics = None
        bindings = []
        for policy in ("grt_paired_interaction", "grt_native_repair",
                       "grt_joint_partition"):
            if policy == "grt_joint_partition" and policy not in arms:
                continue
            arm = arms[policy]
            # A precursor can terminate before creating its fresh-GRT B.  That
            # is a bounded lack of response evidence, so select the independent
            # endpoint-coloring arm instead of treating it as a source mismatch.
            if not arm.get("baseline"):
                if policy == "grt_joint_partition":
                    continue
                raise FileNotFoundError(
                    f"response-union precursor {policy} has no completed baseline")
            if arm["wf"].config["search"]["early_rc_stage"] != "global_route":
                raise ValueError("response-union precursor is not a GRT arm")
            policy_root = arm["wf"].out_root
            current_B = read_endpoint_slacks(
                policy_root / "search/placement_B/placement/endpoints.tsv")["max"]
            if baseline_endpoints is None:
                baseline_endpoints = current_B
                baseline_metrics = arm["baseline"]
            elif current_B != baseline_endpoints or arm["baseline"] != baseline_metrics:
                raise ValueError("response-union precursor fresh-GRT B mismatch")
            bindings.append({
                "policy": policy,
                "fixed_B_sha256": arm["pre"]["preflight"].get("fixed_B_sha256"),
                "approved_sdc_sha256": arm["pre"]["preflight"].get(
                    "approved_sdc_sha256"),
                "bundle_manifest_sha256": arm["pre"]["preflight"].get(
                    "bundle_manifest_sha256"),
            })
            for record in arm["records"]:
                if (record.get("status") != "complete"
                        or not record.get("physical_passed")
                        or not record.get("timing_passed")):
                    continue
                endpoint_path = (policy_root / "candidates" /
                    record["candidate_id"] /
                    "native/placement_sta/placement/endpoints.tsv")
                if not endpoint_path.exists():
                    continue
                # Native DPL can move hundreds of collateral cells.  A union
                # may compose only physically disjoint *complete* changes,
                # not merely disjoint requested tier targets.
                placements = record.get("ordinary_placements")
                repairs = record.get("ordinary_repair")
                if not isinstance(placements, dict) or not isinstance(repairs, dict):
                    continue
                hbt_repair = record.get("hbt_repair", {})
                hbt_footprint = set()
                if isinstance(hbt_repair, dict):
                    if isinstance(hbt_repair.get("hbts"), dict):
                        hbt_footprint.update(
                            name for name, pose in hbt_repair["hbts"].items()
                            if isinstance(pose, dict)
                            and pose.get("before_xy") != pose.get("after_xy"))
                parents.append({
                    "policy": policy,
                    "candidate_id": record["candidate_id"],
                    "canonical_solution_fingerprint": record.get(
                        "canonical_solution_fingerprint"),
                    "descriptor": deepcopy(record["descriptor"]),
                    "ordinary_footprint": sorted(set(placements) | set(repairs)),
                    "hbt_footprint": sorted(hbt_footprint),
                    "metrics": deepcopy(record["metrics"]),
                    "endpoints": read_endpoint_slacks(endpoint_path)["max"],
                })
        if baseline_endpoints is None:
            raise ValueError("response-union has no GRT precursor baseline")
        # Policy bundle manifests legitimately differ because they bind distinct
        # policy configs.  Fixed B and the approved SDC must still be identical;
        # Retain each parent bundle digest.
        if len({(row["fixed_B_sha256"], row["approved_sdc_sha256"])
                for row in bindings}) != 1:
            raise ValueError("response-union precursor source binding mismatch")
        return parents, baseline_endpoints, baseline_metrics, bindings

    def response_profiles(self, arms, options, root):
        profiles = {}
        for policy, arm in arms.items():
            policy_root = arm["wf"].out_root
            profiles[policy] = {}
            eligible = [record for record in arm["records"]
                        if record.get("status") == "complete" and record.get("physical_passed")
                        and record.get("timing_passed")]
            # A failed arm intentionally preserves the other arms.  It may not
            # have produced a B endpoint table, so avoid touching its files.
            if not eligible:
                continue
            baseline_path = policy_root / "search/placement_B/placement/endpoints.tsv"
            baseline = read_endpoint_slacks(baseline_path)["max"]
            for record in eligible:
                endpoint_path = (policy_root / "candidates" / record["candidate_id"] /
                                 "native/placement_sta/placement/endpoints.tsv")
                measured = read_endpoint_slacks(endpoint_path)["max"]
                profiles[policy][record["candidate_id"]] = endpoint_profile(
                    baseline, measured, critical_k=options["critical_endpoint_k"],
                    epsilon_ns=options["epsilon_ns"])
        write_json(root / "response_profiles.json", {
            "schema": "fresh_early_endpoint_response_profiles_v1",
            "uses_routed_metrics": False,
            "cross_stage_delay_comparison": False,
            "profiles": profiles,
        })
        return profiles

    def run_design(self, design):
        root = self.out / design
        workflows = {policy: self.workflow(design, policy)
                     for policy in PRECURSOR_POLICIES}
        first = PRECURSOR_POLICIES[0]
        pre = self.preflight(workflows[first], design, first)
        features = characterize(pre["data"], read_endpoint_slacks(pre["placement_dir"] / "endpoints.tsv")["max"])
        available_weights = policy_weights(features)
        options = self.common["policy_portfolio"]
        adaptive_count = int(options.get("adaptive_attempts", 8))
        precursor_budgets = {policy: int(options.get(
            "precursor_attempts", {}).get(policy, 8))
            for policy in PRECURSOR_POLICIES}
        if (set(options.get("precursor_attempts", {}))
                - set(PRECURSOR_POLICIES)
                or sum(precursor_budgets.values()) + adaptive_count
                != int(options["native_attempts_per_design"])
                or min([*precursor_budgets.values(), adaptive_count])
                < int(options["minimum_attempts_per_policy"])):
            raise ValueError("adaptive portfolio requires exact bounded arms")
        write_json(root / "allocation.json", {
            "features": features,
            "precursor_weights": {policy: available_weights[policy]
                                  for policy in PRECURSOR_POLICIES},
            "precursor_native_attempts": precursor_budgets,
            "adaptive_fourth_attempts": adaptive_count,
            "final_budget": options["final_n"],
            "uses_design_name": False, "uses_final_metrics": False,
            "fourth_policy_pending_same_invocation_grt_response":
                options.get("fourth_policy_mode") != "fixed_endpoint_coloring"})
        self.event("allocated", design=design, budgets=precursor_budgets,
                   adaptive_fourth_attempts=adaptive_count, features=features)
        arms = {}
        fallback_pre = {"data": pre["data"], "control_scope": pre["control_scope"], "preflight": pre["preflight"]}
        with ProcessPoolExecutor(max_workers=4) as pool:
            futures = {policy: pool.submit(self.search_arm, workflows[policy], design, policy,
                                           precursor_budgets[policy],
                                           pre if policy == first else None)
                       for policy in PRECURSOR_POLICIES}
            fixed_fourth_future = None
            if options.get("fourth_policy_mode") == "fixed_endpoint_coloring":
                workflows["grt_endpoint_coloring"] = self.workflow(design, "grt_endpoint_coloring")
                fixed_fourth_future = pool.submit(self.search_arm, workflows["grt_endpoint_coloring"],
                    design, "grt_endpoint_coloring", adaptive_count)
            del pre
            for policy in PRECURSOR_POLICIES:
                try:
                    arms[policy] = futures[policy].result()
                except Exception as exc:
                    self.event("policy_failed", design=design, policy=policy, error=repr(exc))
                    arms[policy] = {"wf": workflows[policy], "records": [], "baseline": {}, "pre": fallback_pre}
        baseline_identity = fallback_pre["preflight"]["canonical_baseline_fingerprint"]
        for arm in arms.values():
            if arm["pre"]["preflight"]["canonical_baseline_fingerprint"] != baseline_identity:
                raise ValueError("policies do not share the same physical baseline")
            arm["pre"]["data"] = fallback_pre["data"]
        union_parents = []
        precursor_bindings = []
        if options.get("fourth_policy_mode") == "fixed_endpoint_coloring":
            union_choice = {
                "schema": "fixed_endpoint_coloring_fourth_selection_v1",
                "response_union_admissible": False,
                "baseline_endpoint_sha256": None,
                "best_gate_predicted_gain_percent": None,
                "selection_reason": "bounded B-zero endpoint-coloring scorer ablation",
                "response_union_analyzed": False,
                "uses_design_name": False, "uses_routed_metrics": False,
                "cross_stage_comparison": False,
            }
            selected_fourth = "grt_endpoint_coloring"
        else:
            union_options = deepcopy(RESPONSE_UNION_OPTIONS)
            try:
                union_parents, union_B, union_baseline, precursor_bindings = \
                    self.response_union_sources(arms)
                _, union_choice = analyze_response_unions(
                    union_B, union_baseline, union_parents, union_options,
                    data=fallback_pre["data"])
            except FileNotFoundError as exc:
                union_choice = {
                    "schema": "same_invocation_grt_response_union_analysis_v1",
                    "response_union_admissible": False,
                    "baseline_endpoint_sha256": None,
                    "best_gate_predicted_gain_percent": None,
                    "bounded_source_failure": f"{type(exc).__name__}: {exc}",
                    "uses_design_name": False, "uses_routed_metrics": False,
                    "cross_stage_comparison": False,
                    "prediction_is_candidate_generation_surrogate_only": True,
                }
            selected_fourth = ("grt_response_union"
                               if union_choice["response_union_admissible"]
                               else "grt_endpoint_coloring")
        union_choice = {**union_choice,
            "selected_fourth_policy": selected_fourth,
            "precursor_bindings": precursor_bindings,
            "selection_uses_design_name": False,
            "selection_uses_routed_metrics": False,
            "unselected_policy_native_attempts": 0}
        write_json(root / "adaptive_fourth_selection.json", union_choice)
        self.event("adaptive_fourth_selected", design=design,
                   policy=selected_fourth,
                   best_gate_predicted_gain_percent=union_choice[
                       "best_gate_predicted_gain_percent"])
        if selected_fourth not in workflows:
            workflows[selected_fourth] = self.workflow(design, selected_fourth)
        try:
            if fixed_fourth_future is not None:
                arms[selected_fourth] = fixed_fourth_future.result()
            elif selected_fourth == "grt_response_union":
                arms[selected_fourth] = self.search_arm(
                    workflows[selected_fourth], design, selected_fourth,
                    adaptive_count, union_parents=union_parents,
                    union_choice=union_choice)
            else:
                arms[selected_fourth] = self.search_arm(
                    workflows[selected_fourth], design, selected_fourth,
                    adaptive_count)
        except Exception as exc:
            self.event("policy_failed", design=design, policy=selected_fourth,
                       error=repr(exc))
            arms[selected_fourth] = {"wf": workflows[selected_fourth],
                "records": [], "baseline": {}, "pre": fallback_pre,
                "terminal_error": f"adaptive_fourth: {type(exc).__name__}: {exc}"}
        if (arms[selected_fourth]["pre"]["preflight"][
                "canonical_baseline_fingerprint"] != baseline_identity):
            raise ValueError("adaptive fourth policy physical baseline mismatch")
        arms[selected_fourth]["pre"]["data"] = fallback_pre["data"]
        budgets = {**precursor_budgets, selected_fourth: adaptive_count}
        weights = {policy: available_weights[policy]
                   for policy in PRECURSOR_POLICIES}
        weights[selected_fourth] = (available_weights["grt_endpoint_coloring"]
            if selected_fourth == "grt_endpoint_coloring"
            else max(available_weights["grt_paired_interaction"],
                     available_weights["grt_native_repair"]))
        allocation = json.loads((root / "allocation.json").read_text())
        allocation.update({"adaptive_fourth_policy": selected_fourth,
                           "native_attempts": budgets,
                           "weights": weights,
                           "fourth_policy_pending_same_invocation_grt_response": False})
        write_json(root / "allocation.json", allocation)
        gc.collect()
        response_options = options.get("response_diversity", {})
        responses = self.response_profiles(arms, response_options, root) if response_options.get("enabled") else None
        chosen = select_distinct({k: a["records"] for k, a in arms.items()},
            {k: a["baseline"] for k, a in arms.items()}, weights, options["final_n"],
            arms[first]["pre"]["preflight"]["canonical_baseline_fingerprint"],
            options["minimum_final_rounds_per_policy"], response_profiles=responses,
            response_beam_width=response_options.get("beam_width", 128))
        selected_by_policy = defaultdict(list)
        for row in chosen["selected"]:
            selected_by_policy[row["policy"]].append(row["record"])
        frozen = {}
        for policy, arm in arms.items():
            selected = selected_by_policy[policy]
            if not selected:
                write_json(arm["wf"].out_root / "search_closed.json", {"selected": 0, "final_attempts": 0})
                continue
            arm["wf"].n = len(selected)
            portfolio = arm["wf"]._freeze(design, arm["wf"].out_root, arm["pre"], selected)
            frozen[policy] = {r["candidate_id"]: r for r in portfolio["candidates"]}
        global_portfolio = {**{k: v for k, v in chosen.items() if k != "selected"},
            "algorithm_version": self.common["algorithm_version"], "design": design,
            "frozen_unix": time.time(), "all_policy_search_closed": True,
            "final_feedback_to_search": False, "candidates": [
                {k: v for k, v in row.items() if k != "record"} for row in chosen["selected"]]}
        write_json(root / "portfolio.json", global_portfolio)
        self.event("global_frozen", design=design, selected=chosen["n_selected"], policy_counts=chosen["policy_counts"])
        report = dict(design=design, allocation=budgets, portfolio=global_portfolio,
            status="early_complete", detailed_route_calls=0)
        write_json(root / "early_report.json", report)
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", required=True)
    args = parser.parse_args()
    if not args.name.replace("_", "").isalnum():
        parser.error("invalid invocation name")
    resource.setrlimit(resource.RLIMIT_AS, (8 * 2**30, 8 * 2**30))
    out = HERE / "runs" / args.name
    out.mkdir(parents=True, exist_ok=False)
    common = json.loads((HERE / "config.json").read_text())
    write_json(out / "config.json", common)
    write_json(out / "process.json", {"pid": os.getpid(), "started_unix": time.time(), "restart_policy": "do_not_relaunch_consumed_invocation"})
    study = Study(out, common)
    reports = []
    for design in common["active_designs"]:
        try:
            reports.append(study.run_design(design))
        except Exception as exc:
            reports.append({"design": design, "status": "failed", "reason": repr(exc), "target_met": False})
            study.event("controller_failure", design=design, error=repr(exc))
        write_json(out / "progress.json", reports)
        gc.collect()
    write_json(out / "summary.json", {"algorithm_version": common["algorithm_version"], "reports": reports,
        "same_shared_policy_controller": True, "all_targets_met": all(r["target_met"] for r in reports),
        "requires_final_evidence_audit": True})


if __name__ == "__main__":
    main()
