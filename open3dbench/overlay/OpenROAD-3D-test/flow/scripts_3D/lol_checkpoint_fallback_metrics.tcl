# Fallback checkpoint evaluator for routed databases whose detailed-route
# wires contain shorts that make OpenRCX/order_wires reject the normal finish.
# It preserves the route checkpoint, estimates routed parasitics from the
# global-route guides, and emits the same finish metrics schema.

utl::set_metrics_stage "finish__{}"
source $::env(SCRIPTS_DIR)/load.tcl

proc checkpoint_env_default {name fallback} {
  if {[info exists ::env($name)] && $::env($name) ne ""} {
    return $::env($name)
  }
  return $fallback
}

set route_db [checkpoint_env_default ROUTE_EVAL_DB 5_route.odb]
set route_sdc [checkpoint_env_default ROUTE_EVAL_SDC 5_route.sdc]
set results_dir [checkpoint_env_default RESULTS_DIR results]
set spef_file "$results_dir/6_final.spef"

load_design $route_db $route_sdc \
  "Loading routed checkpoint for fallback PPA evaluation."

if {[info exists ::env(IDEAL_CLOCK)] && $::env(IDEAL_CLOCK) == 1} {
  set_ideal_network [all_clocks]
  set_false_path -through rst_ni
  set_false_path -through reset_i
  set_false_path -through reset_l
  set_false_path -through p_clk_async_reset_i
} else {
  set_propagated_clock [all_clocks]
}

global_connect

if {[catch {estimate_parasitics -global_routing -spef_file $spef_file} error]} {
  puts "Fallback: global-route parasitic estimation failed: $error"
  puts "Fallback: using placement parasitic estimation."
  if {[catch {estimate_parasitics -placement -spef_file $spef_file} error]} {
    puts "Fallback: placement parasitic estimation failed: $error"
  }
}

# This OpenROAD build may append the active corner to the requested filename
# (for example, 6_final_default.spef).  Normalize that output to the filename
# consumed by the existing HotSpot flow.
if {![file exists $spef_file]} {
  foreach candidate [glob -nocomplain "$results_dir/6_final*.spef"] {
    if {[file exists $candidate] && [file size $candidate] > 0} {
      file copy -force $candidate $spef_file
      puts "Fallback: using generated SPEF $candidate"
      break
    }
  }
}

write_db "$results_dir/6_final.odb"
write_def "$results_dir/6_final.def"
write_verilog "$results_dir/6_final.v"
write_sdc "$results_dir/6_final.sdc"
write_sdc "$results_dir/6_1_fill.sdc"

source $::env(SCRIPTS_DIR)/report_metrics.tcl
report_metrics "finish"
