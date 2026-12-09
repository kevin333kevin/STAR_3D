source $::env(OPENROAD_SCRIPTS_DIR)/load.tcl
source $::env(OPENROAD_SCRIPTS_DIR)/placement_utils.tcl
load_design $::env(TARGET_DB) $::env(TARGET_SDC) "Independent native fixture readback"
source [file join $::env(FLOW_HOME) cell_reassignment common inventory.tcl]
source [file join $::env(TARGET_HARNESS_HOME) state.tcl]
dump_target_inventory $::env(TARGET_INVENTORY)
native_fixture_state $::env(TARGET_STATE)
puts "TARGET_NATIVE_READBACK_COMPLETE"
exit
