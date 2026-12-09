# Apply one deterministic tier-aware DPL migration batch to the common LoL
# legal seed, then hand the result to the unchanged route/finish flow.

source $::env(SCRIPTS_DIR)/load.tcl

proc lol_env_default {name default} {
  if {[info exists ::env($name)] && $::env($name) ne ""} {
    return $::env($name)
  }
  return $default
}

set refine_db [lol_env_default LOL_REFINE_DB lol_legal_seed.odb]
set refine_sdc [lol_env_default LOL_REFINE_SDC 1_synth.sdc]
load_design $refine_db $refine_sdc \
  "Loading the common LoL legal seed for 3D refinement."
if {[info exists ::env(IDEAL_CLOCK)] && $::env(IDEAL_CLOCK) == 1} {
  unset_propagated_clock [all_clocks]
  foreach clock [all_clocks] {
    if {[$clock is_propagated]} { error "LoL reassignment requires ideal clocks" }
  }
}

set report_stem [lol_env_default LOL_REPORT_STEM lol_3d_refine]
set report_file "$::env(REPORTS_DIR)/${report_stem}.json"
set reject_file "$::env(REPORTS_DIR)/${report_stem}.reject.json"
set check_file "$::env(REPORTS_DIR)/${report_stem}.check.json"
set checkpoint_file "$::env(RESULTS_DIR)/${report_stem}.checkpoint.odb"
set batch_file "$::env(RESULTS_DIR)/${report_stem}.batch.odb"
if {[info exists ::env(FRESH_LIBERTY_COVERAGE_SCRIPT)]} {
  source $::env(FRESH_LIBERTY_COVERAGE_SCRIPT)
  fresh_check_liberty "$::env(REPORTS_DIR)/${report_stem}.input_liberty"
}

set critical_paths [lol_env_default LOL_CRITICAL_PATHS 100]
set max_cluster_size [lol_env_default LOL_MAX_CLUSTER_SIZE 8]
set batch_migration_percent [lol_env_default LOL_BATCH_MIGRATION_PERCENT 0.25]
set max_total_migration_percent [lol_env_default LOL_MAX_TOTAL_MIGRATION_PERCENT 1.0]
set max_displacement [lol_env_default LOL_MAX_DISPLACEMENT_UM 50]
set hbt_spacing [lol_env_default LOL_HBT_SPACING_UM 1.0]
set weight_spec [lol_env_default LOL_WEIGHTS "timing hpwl hbt density thermal displacement"]
set mode [lol_env_default LOL_MODE legacy]
set path_tns_coverage [lol_env_default LOL_PATH_TNS_COVERAGE 0.95]
set path_cap [lol_env_default LOL_PATH_CAP 2000]
set wns_band [lol_env_default LOL_WNS_BAND 0.05]
set max_segment_size [lol_env_default LOL_MAX_SEGMENT_SIZE $max_cluster_size]
set sta_verify_topk [lol_env_default LOL_STA_VERIFY_TOPK 64]
set candidate_rank_offset [lol_env_default LOL_CANDIDATE_RANK_OFFSET 0]
set forced_cells [lol_env_default LOL_FORCED_CELLS {}]
set forced_reciprocal_cells \
  [lol_env_default LOL_FORCED_RECIPROCAL_CELLS {}]
set route_probe [lol_env_default LOL_ROUTE_PROBE none]
set route_probe_topk [lol_env_default LOL_ROUTE_PROBE_TOPK 8]
set timing_priority [lol_env_default LOL_TIMING_PRIORITY wns_then_tns]
set ablation [lol_env_default LOL_ABLATION none]
if {$ablation eq "no_hbt_penalty"} {
  regsub -all {(^| )hbt=[^ ]+} $weight_spec { hbt=0} weight_spec
} elseif {$ablation eq "no_thermal_proxy"} {
  regsub -all {(^| )thermal=[^ ]+} $weight_spec { thermal=0} weight_spec
} elseif {$ablation ne "none" && $ablation ne ""} {
  error "unknown LOL_ABLATION: $ablation"
}
set dry_run_args {}
if {[info exists ::env(LOL_DRY_RUN)] && $::env(LOL_DRY_RUN) ne "" \
    && $::env(LOL_DRY_RUN) ne "0"} {
  lappend dry_run_args -dry_run
}
set preexisting_check_args {}
if {[info exists ::env(LOL_ALLOW_PREEXISTING_VIOLATIONS)] \
    && $::env(LOL_ALLOW_PREEXISTING_VIOLATIONS) ne "" \
    && $::env(LOL_ALLOW_PREEXISTING_VIOLATIONS) ne "0"} {
  lappend preexisting_check_args -allow_preexisting_violations
}
set data_register_args {}
if {[info exists ::env(LOL_ALLOW_DATA_REGISTERS)] \
    && $::env(LOL_ALLOW_DATA_REGISTERS) ne "" \
    && $::env(LOL_ALLOW_DATA_REGISTERS) ne "0"} {
  lappend data_register_args -allow_data_registers
}
set forced_cell_args {}
if {[llength $forced_cells] > 0} {
  lappend forced_cell_args -forced_cells $forced_cells
}
if {[llength $forced_reciprocal_cells] > 0} {
  lappend forced_cell_args -forced_reciprocal_cells $forced_reciprocal_cells
}
set route_feedback_sta_waiver_args {}
if {[info exists ::env(LOL_ALLOW_ROUTE_FEEDBACK_STA_WAIVER)] \
    && $::env(LOL_ALLOW_ROUTE_FEEDBACK_STA_WAIVER) ne "" \
    && $::env(LOL_ALLOW_ROUTE_FEEDBACK_STA_WAIVER) ne "0"} {
  lappend route_feedback_sta_waiver_args -allow_route_feedback_sta_waiver
}

estimate_parasitics -placement
set pre_wns [worst_negative_slack -max]
set pre_tns [total_negative_slack -max]
write_db $checkpoint_file
detailed_placement_3d \
  -mode $mode \
  -bottom_suffix _bottom \
  -upper_suffix _upper \
  -hbt_masters {HBT_BOTIN HBT_TOPIN} \
  -hbt_spacing $hbt_spacing \
  -critical_paths $critical_paths \
  -max_cluster_size $max_cluster_size \
  -batch_migration_percent $batch_migration_percent \
  -max_total_migration_percent $max_total_migration_percent \
  -max_displacement $max_displacement \
  -thermal_grid {10 10} \
  -weights $weight_spec \
  -path_tns_coverage $path_tns_coverage \
  -path_cap $path_cap \
  -wns_band $wns_band \
  -max_segment_size $max_segment_size \
  -sta_verify_topk $sta_verify_topk \
  -candidate_rank_offset $candidate_rank_offset \
  {*}$forced_cell_args \
  {*}$route_feedback_sta_waiver_args \
  -route_probe $route_probe \
  -route_probe_topk $route_probe_topk \
  -timing_priority $timing_priority \
  {*}$preexisting_check_args \
  {*}$data_register_args \
  -report_file $report_file \
  -reject_file $reject_file \
  {*}$dry_run_args

estimate_parasitics -placement
set post_wns [worst_negative_slack -max]
set post_tns [total_negative_slack -max]
if {[info exists ::env(FRESH_LIBERTY_COVERAGE_SCRIPT)]} {
  fresh_check_liberty "$::env(REPORTS_DIR)/${report_stem}.output_liberty"
}
proc lol_json_number {value} {
  if {[string equal -nocase $value "inf"]
      || [string equal -nocase $value "+inf"]
      || [string equal -nocase $value "-inf"]
      || [string equal -nocase $value "nan"]} {
    return null
  }
  return [format %.12g $value]
}
set timing_file "$::env(REPORTS_DIR)/${report_stem}.timing.json"
set timing_out [open $timing_file w]
puts $timing_out "{\"schema_version\":2,\"mode\":\"$mode\",\"ablation\":\"$ablation\",\"path_tns_coverage\":[lol_json_number $path_tns_coverage],\"path_cap\":$path_cap,\"wns_band_ns\":[lol_json_number $wns_band],\"sta_verify_topk\":$sta_verify_topk,\"candidate_rank_offset\":$candidate_rank_offset,\"route_probe\":\"$route_probe\",\"pre_wns\":[lol_json_number $pre_wns],\"pre_tns\":[lol_json_number $pre_tns],\"post_wns\":[lol_json_number $post_wns],\"post_tns\":[lol_json_number $post_tns]}"
close $timing_out
write_db $batch_file
check_placement_3d -hbt_spacing $hbt_spacing -report_file $check_file
write_db "$::env(RESULTS_DIR)/4_cts.odb"
write_def "$::env(RESULTS_DIR)/4_cts.def"
write_sdc "$::env(RESULTS_DIR)/4_cts.sdc"
