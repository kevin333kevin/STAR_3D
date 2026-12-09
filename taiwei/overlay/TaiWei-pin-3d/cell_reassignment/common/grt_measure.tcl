# Restore measurement from the already routed global checkpoint; no GRT call.
source $::env(OPENROAD_SCRIPTS_DIR)/load.tcl
load_design $::env(TARGET_DB) $::env(TARGET_SDC) "Read-only GRT measurement recovery"
if {![grt::have_routes]} { error "saved GRT checkpoint has no routes" }
set_propagated_clock [all_clocks]
estimate_parasitics -global_routing
source [file join $::env(FLOW_HOME) cell_reassignment common export_metrics.tcl]
exit
