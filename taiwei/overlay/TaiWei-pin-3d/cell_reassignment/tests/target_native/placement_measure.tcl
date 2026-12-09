# Fresh placement RC/STA on this candidate; no route or extraction command.
source $::env(OPENROAD_SCRIPTS_DIR)/load.tcl
source $::env(OPENROAD_SCRIPTS_DIR)/placement_utils.tcl
load_design $::env(TARGET_DB) $::env(TARGET_SDC) "Independent candidate fresh placement RC/STA"
source [file join $::env(FLOW_HOME) cell_reassignment common inventory.tcl]
source [file join $::env(TARGET_HARNESS_HOME) state.tcl]
dump_target_inventory $::env(TARGET_INVENTORY)
native_fixture_state $::env(TARGET_STATE)
estimate_parasitics -placement
source [file join $::env(FLOW_HOME) cell_reassignment common export_metrics.tcl]
puts "TARGET_NATIVE_FRESH_PLACEMENT_STA_COMPLETE"
exit
