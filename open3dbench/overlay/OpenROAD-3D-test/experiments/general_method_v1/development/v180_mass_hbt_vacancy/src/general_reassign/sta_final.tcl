# Independent evaluator STA over the selected route ODB and its own SPEF.
proc require_env {name} { if {![info exists ::env($name)] || $::env($name) eq ""} { error "missing $name" } }
foreach name {INPUT_DB SPEF_INPUT SDC_FILE SET_RC LIB_FILES OUTPUT_DIR NUM_CORES} { require_env $name }
file mkdir $::env(OUTPUT_DIR)
foreach lib $::env(LIB_FILES) { read_liberty $lib }
read_db $::env(INPUT_DB)
read_sdc $::env(SDC_FILE)
source $::env(SET_RC)
set_thread_count $::env(NUM_CORES)
unset_propagated_clock [all_clocks]
foreach clock [all_clocks] { if {[$clock is_propagated]} { error "clock propagation violates ideal-clock contract" } }
source /program/spef_guard.tcl
spef_guard::read_checked $::env(SPEF_INPUT) $::env(OUTPUT_DIR)
spef_guard::check_annotation $::env(OUTPUT_DIR)
set_cmd_units -time ns
set_power_activity -input -activity 0.1 -duty 0.5
report_checks -path_delay max -group_count 64 -endpoint_count 1 -digits 10 -no_line_splits -fields {slew cap input nets fanout} -format full_clock_expanded > "$::env(OUTPUT_DIR)/setup_paths.rpt"
report_checks -path_delay min -group_count 64 -endpoint_count 1 -digits 10 -no_line_splits -fields {slew cap input nets fanout} -format full_clock_expanded > "$::env(OUTPUT_DIR)/hold_paths.rpt"
set pins [sta::endpoints]
set count [llength $pins]
set meta [open "$::env(OUTPUT_DIR)/endpoint_meta.tsv" {WRONLY CREAT EXCL}]
puts $meta "native_endpoint_count\t[sta::endpoint_count]"
puts $meta "enumerated_endpoint_count\t$count"
set endpoint_file [open "$::env(OUTPUT_DIR)/endpoints.tsv" {WRONLY CREAT EXCL}]
puts $endpoint_file "mode\tendpoint_hex\tslack_ns\tconstrained"
foreach mode {max min} {
  set slacks [dict create]
  set paths [find_timing_paths -path_delay $mode -group_count $count -endpoint_count 1]
  foreach path $paths {
    set endpoint [get_full_name [[$path vertex] pin]]
    set value [sta::time_sta_ui [$path slack]]
    if {![dict exists $slacks $endpoint] || $value < [dict get $slacks $endpoint]} { dict set slacks $endpoint $value }
  }
  puts $meta "${mode}_constrained_unique_endpoints\t[dict size $slacks]"
  puts $meta "${mode}_path_ends\t[llength $paths]"
  foreach pin $pins {
    set endpoint [get_full_name $pin]
    if {[dict exists $slacks $endpoint]} {
      puts $endpoint_file "$mode\t[binary encode hex $endpoint]\t[dict get $slacks $endpoint]\t1"
    } else {
      puts $endpoint_file "$mode\t[binary encode hex $endpoint]\t\t0"
    }
  }
}
close $endpoint_file
close $meta
set metrics [open "$::env(OUTPUT_DIR)/metrics.tsv" {WRONLY CREAT EXCL}]
puts $metrics "setup_tns_ns\t[sta::total_negative_slack -max]"
puts $metrics "setup_wns_ns\t[sta::worst_negative_slack -max]"
puts $metrics "setup_worst_slack_ns\t[sta::worst_slack -max]"
puts $metrics "setup_violating_endpoints\t[sta::endpoint_violation_count max]"
puts $metrics "hold_tns_ns\t[sta::total_negative_slack -min]"
puts $metrics "hold_wns_ns\t[sta::worst_negative_slack -min]"
puts $metrics "hold_worst_slack_ns\t[sta::worst_slack -min]"
puts $metrics "hold_violating_endpoints\t[sta::endpoint_violation_count min]"
set power_ok [catch { lassign [sta::design_power [sta::cmd_corner]] internal switching leakage total }]
if {$power_ok == 0} {
  puts $metrics "power_internal_w\t$internal"
  puts $metrics "power_switching_w\t$switching"
  puts $metrics "power_leakage_w\t$leakage"
  puts $metrics "power_total_w\t$total"
} else { foreach key {power_internal_w power_switching_w power_leakage_w power_total_w} { puts $metrics "$key\t" } }
# Avoid rsz::design_area here: with a routed 3D database and imported SPEF,
# this OpenROAD build can dereference a stale resizer instance list.  The
# physical area is available from the actual placed instance bboxes, so derive
# it directly from the DB for PPA measurement.
set dbu [[ord::get_db_block] getDbUnitsPerMicron]
set area_dbu2 0
foreach inst [[ord::get_db_block] getInsts] {
  set ibox [$inst getBBox]
  set iw [expr {[$ibox xMax] - [$ibox xMin]}]
  set ih [expr {[$ibox yMax] - [$ibox yMin]}]
  if {$iw > 0 && $ih > 0} { set area_dbu2 [expr {$area_dbu2 + $iw * $ih}] }
}
set area [expr {double($area_dbu2) / ($dbu * $dbu)}]
puts $metrics "design_area_um2\t$area"
puts $metrics "instance_count\t[llength [[ord::get_db_block] getInsts]]"
close $metrics
puts "GENERAL_REASSIGN_FINAL_STA_COMPLETE endpoints=$count"
