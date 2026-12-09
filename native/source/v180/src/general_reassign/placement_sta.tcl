# Fresh early RC/STA from a legal pre-route B or current candidate.
# Optional GRT is generated here from scratch, without final evaluator inputs.
proc required_env {name} { if {![info exists ::env($name)] || $::env($name) eq ""} { error "missing environment variable $name" } }
foreach name {INPUT_DB SDC_FILE LIB_FILES SET_RC OUTPUT_DIR} { required_env $name }
file mkdir $::env(OUTPUT_DIR)
foreach lib $::env(LIB_FILES) { read_liberty $lib }
read_db $::env(INPUT_DB)
read_sdc $::env(SDC_FILE)
source $::env(SET_RC)
if {[info exists ::env(NUM_CORES)]} { set_thread_count $::env(NUM_CORES) }
set reset_exceptions {}
catch { unset_propagated_clock [all_clocks] }
foreach clock [all_clocks] { if {[$clock is_propagated]} { error "ideal clock policy was not applied" } }
required_env EARLY_RC_STAGE
if {$::env(EARLY_RC_STAGE) eq "global_route"} {
  foreach name {FASTROUTE MIN_ROUTING_LAYER MAX_ROUTING_LAYER GRT_ARGS} { required_env $name }
  foreach net [[ord::get_db_block] getNets] {
    if {[$net getSigType] ni {POWER GROUND} && [$net getWire] ne "NULL"} { error "early GRT input has stale signal wires" }
  }
  source $::env(FASTROUTE)
  global_route -guide_file "$::env(OUTPUT_DIR)/fresh.guide" -congestion_report_file "$::env(OUTPUT_DIR)/congestion.rpt" {*}$::env(GRT_ARGS)
  estimate_parasitics -global_routing
} elseif {$::env(EARLY_RC_STAGE) eq "placement"} {
  estimate_parasitics -placement
} else { error "unsupported early RC stage" }
set stage_file [open "$::env(OUTPUT_DIR)/rc_stage.txt" {WRONLY CREAT EXCL}]
puts $stage_file $::env(EARLY_RC_STAGE)
close $stage_file
set_cmd_units -time ns
set_power_activity -input -activity 0.1 -duty 0.5
report_units
foreach name {PATH_REPORT_MIN_GROUP_COUNT PATH_REPORT_MAX_GROUP_COUNT PATH_REPORT_DEBT_COVERAGE} { required_env $name }
set report_min $::env(PATH_REPORT_MIN_GROUP_COUNT)
set report_max $::env(PATH_REPORT_MAX_GROUP_COUNT)
set report_coverage $::env(PATH_REPORT_DEBT_COVERAGE)
if {![string is integer -strict $report_min] || ![string is integer -strict $report_max] || $report_min < 1 || $report_max < $report_min || ![string is double -strict $report_coverage] || $report_coverage <= 0 || $report_coverage > 1} { error "invalid shared path-report budget" }
set report_count $report_min
check_setup -verbose > "$::env(OUTPUT_DIR)/check_setup.rpt"
report_parasitic_annotation -report_unannotated > "$::env(OUTPUT_DIR)/parasitic_annotation.rpt"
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
  if {$mode eq "max"} {
    set negative_slacks {}
    set total_debt 0.0
    dict for {endpoint value} $slacks {
      if {$value < 0} { lappend negative_slacks $value; set total_debt [expr {$total_debt - $value}] }
    }
    set covered_debt 0.0
    set prefix_count 0
    foreach value [lsort -real $negative_slacks] {
      if {$covered_debt >= $report_coverage * $total_debt} { break }
      incr prefix_count
      set covered_debt [expr {$covered_debt - $value}]
    }
    set report_count [expr {min($report_max, max($report_min, $prefix_count))}]
    set report_meta [open "$::env(OUTPUT_DIR)/path_report_meta.tsv" {WRONLY CREAT EXCL}]
    puts $report_meta "negative_endpoint_count\t[llength $negative_slacks]"
    puts $report_meta "negative_endpoint_debt_ns\t$total_debt"
    puts $report_meta "target_coverage_fraction\t$report_coverage"
    puts $report_meta "requested_negative_prefix_count\t$prefix_count"
    puts $report_meta "requested_group_count\t$report_count"
    puts $report_meta "budget_truncated\t[expr {$prefix_count > $report_max}]"
    close $report_meta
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
report_checks -path_delay max -group_count $report_count -endpoint_count 1 -digits 10 -no_line_splits -fields {slew cap input nets fanout} -format full_clock_expanded > "$::env(OUTPUT_DIR)/setup_paths.rpt"
report_checks -path_delay min -group_count $report_min -endpoint_count 1 -digits 10 -no_line_splits -fields {slew cap input nets fanout} -format full_clock_expanded > "$::env(OUTPUT_DIR)/hold_paths.rpt"
set instance_file [open "$::env(OUTPUT_DIR)/instances.tsv" {WRONLY CREAT EXCL}]
puts $instance_file "instance_hex\tmaster_hex\tx_dbu\ty_dbu\twidth_dbu\theight_dbu\torient\tsequential\tblock"
foreach inst [[ord::get_db_block] getInsts] {
  set master [$inst getMaster]
  set master_name [$master getName]
  lassign [$inst getLocation] x y
  set seq 0
  catch { set seq [$master isSequential] }
  if {!$seq && [regexp -nocase {(dff|sdff|dffrs|latch|lat|dlh|dll)} $master_name]} { set seq 1 }
  set block 0
  catch { set block [$master isBlock] }
  puts $instance_file "[binary encode hex [$inst getName]]\t[binary encode hex [$master getName]]\t$x\t$y\t[$master getWidth]\t[$master getHeight]\t[$inst getOrient]\t$seq\t$block"
}
close $instance_file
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
# Derive physical area from the actual placed DB instances.  Calling the
# resizer area helper is unsafe for some 3D OpenDB snapshots, especially after
# parasitic import, and can turn a valid STA run into a native crash.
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
set clocks [open "$::env(OUTPUT_DIR)/clock_nets.hex" {WRONLY CREAT EXCL}]
foreach net [sta::find_all_clk_nets] { puts $clocks [binary encode hex [$net getName]] }
close $clocks
puts "GENERAL_REASSIGN_FRESH_EARLY_STA_COMPLETE stage=$::env(EARLY_RC_STAGE) endpoints=$count"
