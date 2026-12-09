utl::set_metrics_stage "detailedroute__{}"
source $::env(SCRIPTS_DIR)/fresh_route_contract.tcl
fresh_record_environment detailed_route
if {$::env(DRT_CHECKPOINT_GATE) ne "0"} { error "Checkpoint gating must be disabled" }
source $::env(SCRIPTS_DIR)/load.tcl
load_design 5_1_grt.odb 4_cts.sdc "Fresh detailed routing"
source $::env(SCRIPTS_DIR)/fresh_liberty_coverage.tcl
fresh_check_liberty "$::env(FRESH_ARTIFACT_DIR)/detailed_route.liberty"
fresh_timing_policy
set_thread_count $::env(NUM_CORES)
set arguments $::env(DETAILED_ROUTE_ARGS)
# Preserve platform pin-access limits when present, without overriding the
# common iteration/layer contract supplied on the make command line.
foreach {key option} {VIA_IN_PIN_MIN_LAYER -via_in_pin_bottom_layer
    VIA_IN_PIN_MAX_LAYER -via_in_pin_top_layer} {
  if {[info exists ::env($key)] && $::env($key) ne ""} { lappend arguments $option $::env($key) }
}
puts "FRESH_DETAILED_ROUTE_ARGUMENTS $arguments"
detailed_route -output_drc $::env(REPORTS_DIR)/5_route_drc.rpt \
  -output_maze $::env(RESULTS_DIR)/maze.log {*}$arguments
write_db $::env(RESULTS_DIR)/5_2_route.odb
