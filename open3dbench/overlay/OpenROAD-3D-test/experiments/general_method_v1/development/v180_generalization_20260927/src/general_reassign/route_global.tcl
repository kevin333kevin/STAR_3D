# Frozen, generic global routing stage.  Only the evaluator bundle is mounted.
proc require_env {name} { if {![info exists ::env($name)] || $::env($name) eq ""} { error "missing $name" } }
foreach name {INPUT_DB OUTPUT_DB OUTPUT_DIR SDC_FILE SET_RC FASTROUTE MIN_ROUTING_LAYER MAX_ROUTING_LAYER LIB_FILES GRT_ARGS NUM_CORES} { require_env $name }
file mkdir $::env(OUTPUT_DIR)
foreach lib $::env(LIB_FILES) { read_liberty $lib }
read_db $::env(INPUT_DB)
read_sdc $::env(SDC_FILE)
source $::env(SET_RC)
set_thread_count $::env(NUM_CORES)
unset_propagated_clock [all_clocks]
foreach clock [all_clocks] { if {[$clock is_propagated]} { error "clock propagation violates ideal-clock contract" } }
foreach net [[ord::get_db_block] getNets] {
  if {[$net getSigType] ni {POWER GROUND} && [$net getWire] ne "NULL"} { error "global-route input contains stale signal wires" }
}
source $::env(FASTROUTE)
set grt_args $::env(GRT_ARGS)
global_route -guide_file "$::env(OUTPUT_DIR)/route.guide" -congestion_report_file "$::env(OUTPUT_DIR)/congestion.rpt" {*}$grt_args
write_db $::env(OUTPUT_DB)
puts "GENERAL_REASSIGN_GLOBAL_ROUTE_COMPLETE"
