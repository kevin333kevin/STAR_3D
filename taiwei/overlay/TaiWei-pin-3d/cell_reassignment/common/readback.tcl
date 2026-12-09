source $::env(OPENROAD_SCRIPTS_DIR)/load.tcl
source $::env(OPENROAD_SCRIPTS_DIR)/placement_utils.tcl
load_design $::env(TARGET_DB) $::env(TARGET_SDC) "V180 candidate readback"
source [file join $::env(FLOW_HOME) cell_reassignment common inventory.tcl]
dump_target_inventory $::env(TARGET_INVENTORY)
exit
