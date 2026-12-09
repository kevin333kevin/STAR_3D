source $::env(OPENROAD_SCRIPTS_DIR)/load.tcl
source $::env(OPENROAD_SCRIPTS_DIR)/placement_utils.tcl
load_design $::env(TARGET_POSTCTS_DEF) $::env(TARGET_POSTCTS_SDC) "V180 read-only postCTS feature export"
set_propagated_clock [all_clocks]
source [file join [file dirname [info script]] inventory.tcl]
dump_target_inventory $::env(TARGET_INVENTORY)
if {[info exists ::env(TARGET_SPLIT_AUDIT)]} {
  source [file join [file dirname [info script]] split_audit.tcl]
  target_split_write $::env(TARGET_SPLIT_AUDIT) [target_split_snapshot $::env(TARGET_SPLIT_MANIFEST)]
}
source [file join [file dirname [info script]] pin_geometry.tcl]
write_db $::env(TARGET_POSTCTS_DB)
estimate_parasitics -placement
source [file join [file dirname [info script]] export_metrics.tcl]
exit
