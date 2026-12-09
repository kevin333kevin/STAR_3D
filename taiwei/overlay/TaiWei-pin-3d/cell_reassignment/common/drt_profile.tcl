# One common baseline/final route contract. Output filenames stay run-local.
if {[_get CELL_REASSIGN_DRT_PROFILE "legacy"] eq "v180_B"} {
  foreach {key value} {
    ROUTING_ROUNDS 1 ROUTING_CONTINUOUS 0 ROUTING_ROUND_RESET_ROUTES 0
    SKIP_ANTENNA_REPAIR_POST_DRT 1 OR_K 0 DETAILED_ROUTE_END_ITERATION 1
  } {
    if {[info exists ::env($key)] && $::env($key) ne "$value"} {
      puts "CELL_REASSIGN_DRT_PROFILE=v180_B overrides $key=$::env($key) with $value"
    }
    set ::env($key) $value
  }
  set profile {-droute_end_iter 1 -or_seed 0 -or_k 0 -save_guide_updates -verbose 1 -drc_report_iter_step 1}
  if {[env_var_exists_and_non_empty DB_PROCESS_NODE]} {
    lappend profile -db_process_node $::env(DB_PROCESS_NODE)
  }
  if {[env_var_exists_and_non_empty DETAILED_ROUTE_ARGS] && $::env(DETAILED_ROUTE_ARGS) ne $profile} {
    puts "CELL_REASSIGN_DRT_PROFILE=v180_B takes precedence over DETAILED_ROUTE_ARGS=$::env(DETAILED_ROUTE_ARGS)"
  }
  set ::env(DETAILED_ROUTE_ARGS) $profile
  puts "CELL_REASSIGN_DRT_PROFILE v180_B: $profile; no continuation, no post-DRT repair"
}
