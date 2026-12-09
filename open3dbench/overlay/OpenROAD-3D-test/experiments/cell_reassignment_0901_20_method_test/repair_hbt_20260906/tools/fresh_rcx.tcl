# OpenRCX internally calls orderWires. No finish-stage database/netlist edits.
source $::env(SCRIPTS_DIR)/fresh_route_contract.tcl
fresh_record_environment rcx
source $::env(SCRIPTS_DIR)/load.tcl
load_design fixed_iter1.odb 4_cts.sdc "Actual detailed-wire RC extraction"
source $::env(SCRIPTS_DIR)/fresh_liberty_coverage.tcl
fresh_check_liberty "$::env(FRESH_ARTIFACT_DIR)/rcx.liberty"
fresh_wire_inventory "$::env(FRESH_ARTIFACT_DIR)/wire_inventory.tsv"
if {![info exists ::env(RCX_RULES)] || ![file isfile $::env(RCX_RULES)]} {
  error "Detailed-wire RCX rules are required; no guide-RC fallback exists"
}
define_process_corner -ext_model_index 0 X
extract_parasitics -ext_model_file $::env(RCX_RULES)
write_spef "$::env(FRESH_ARTIFACT_DIR)/fixed_iter1.spef"
puts "FRESH_RCX_COMPLETE"
