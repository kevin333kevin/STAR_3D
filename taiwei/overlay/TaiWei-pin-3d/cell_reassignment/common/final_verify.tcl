# Read-only verification over the exact routed DB/SPEF. No route/repair.
source $::env(OPENROAD_SCRIPTS_DIR)/load.tcl
source $::env(OPENROAD_SCRIPTS_DIR)/final_util.tcl
source $::env(OPENROAD_SCRIPTS_DIR)/placement_utils.tcl
load_design $::env(TARGET_DB) $::env(TARGET_SDC) "V180 same routed artifact verification"
set_propagated_clock [all_clocks]
read_spef $::env(TARGET_SPEF)
_configure_openroad_power_activity_for_eval
file mkdir $::env(OUTPUT_DIR)
source [file join $::env(FLOW_HOME) cell_reassignment common target_spef_guard.tcl]
set annotation_code [catch {spef_guard::check_annotation $::env(OUTPUT_DIR)} annotation_error]
if {$annotation_code} { puts "TARGET_RC_ANNOTATION_FAILED: $annotation_error" }
source [file join $::env(FLOW_HOME) cell_reassignment common inventory.tcl]
dump_target_inventory $::env(TARGET_INVENTORY)
source [file join $::env(FLOW_HOME) cell_reassignment common export_metrics.tcl]
if {$annotation_code} { error $annotation_error }
puts "GENERAL_REASSIGN_FINAL_STA_COMPLETE"
exit
