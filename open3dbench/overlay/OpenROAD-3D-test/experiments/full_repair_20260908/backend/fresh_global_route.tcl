# Deliberately no pre/post repair hooks, clock-period updates, or hold deletion.
utl::set_metrics_stage "globalroute__{}"
source $::env(SCRIPTS_DIR)/fresh_route_contract.tcl
fresh_record_environment global_route
source $::env(SCRIPTS_DIR)/load.tcl
load_design 4_cts.odb 4_cts.sdc "Fresh global routing"
source $::env(SCRIPTS_DIR)/fresh_liberty_coverage.tcl
fresh_check_liberty "$::env(FRESH_ARTIFACT_DIR)/global_route.liberty"
fresh_timing_policy

# Inputs are placement databases. Never silently reuse old detailed wires.
foreach net [[ord::get_db_block] getNets] {
  if {[$net getSigType] ni {POWER GROUND} && [$net getWire] ne "NULL"} {
    error "Fresh routing input contains stale detailed wires on [$net getName]"
  }
}
# Load the twenty metal track grids and routing-layer limits from the platform.
if {![info exists ::env(FASTROUTE_TCL)]} { error "Platform track setup is required" }
source $::env(FASTROUTE_TCL)
global_route -guide_file $::env(RESULTS_DIR)/route.guide \
  -congestion_report_file $::env(REPORTS_DIR)/congestion.rpt \
  {*}$::env(GLOBAL_ROUTE_ARGS)
write_db $::env(RESULTS_DIR)/5_1_grt.odb
