# Actual OpenRCX extraction over the selected candidate's own iter=1 wires.
proc require_env {name} { if {![info exists ::env($name)] || $::env($name) eq ""} { error "missing $name" } }
foreach name {INPUT_DB SPEF_OUTPUT RCX_RULES SDC_FILE SET_RC LIB_FILES NUM_CORES} { require_env $name }
foreach lib $::env(LIB_FILES) { read_liberty $lib }
read_db $::env(INPUT_DB)
read_sdc $::env(SDC_FILE)
source $::env(SET_RC)
set_thread_count $::env(NUM_CORES)
unset_propagated_clock [all_clocks]
if {![file isfile $::env(RCX_RULES)]} { error "RCX rules are required" }
set signal_wire_count 0
foreach net [[ord::get_db_block] getNets] {
  if {[$net getSigType] ni {POWER GROUND} && [$net getWire] ne "NULL"} { incr signal_wire_count }
}
if {$signal_wire_count == 0} { error "RCX input has no detailed signal wires" }
define_process_corner -ext_model_index 0 X
extract_parasitics -ext_model_file $::env(RCX_RULES)
write_spef $::env(SPEF_OUTPUT)
puts "GENERAL_REASSIGN_RCX_COMPLETE signal_wires=$signal_wire_count"
