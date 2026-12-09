# Frozen, generic detailed routing stage.  Iteration is supplied by the
# caller; the release contract records the exact iter=1 command.
proc require_env {name} { if {![info exists ::env($name)] || $::env($name) eq ""} { error "missing $name" } }
foreach name {INPUT_DB OUTPUT_DB OUTPUT_DIR SDC_FILE SET_RC FASTROUTE MIN_ROUTING_LAYER MAX_ROUTING_LAYER LIB_FILES DRT_ARGS NUM_CORES} { require_env $name }
file mkdir $::env(OUTPUT_DIR)
foreach lib $::env(LIB_FILES) { read_liberty $lib }
read_db $::env(INPUT_DB)
read_sdc $::env(SDC_FILE)
source $::env(SET_RC)
set_thread_count $::env(NUM_CORES)
unset_propagated_clock [all_clocks]
foreach clock [all_clocks] { if {[$clock is_propagated]} { error "clock propagation violates ideal-clock contract" } }
set drt_args $::env(DRT_ARGS)
puts "GENERAL_REASSIGN_DETAILED_ROUTE_ARGUMENTS $drt_args"
detailed_route -output_drc "$::env(OUTPUT_DIR)/drc.rpt" -output_maze "$::env(OUTPUT_DIR)/maze.log" {*}$drt_args
write_db $::env(OUTPUT_DB)
puts "GENERAL_REASSIGN_DETAILED_ROUTE_COMPLETE"
