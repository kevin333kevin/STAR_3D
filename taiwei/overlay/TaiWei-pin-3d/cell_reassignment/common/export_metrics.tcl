# Read-only measurements on the current target RC/STA state; no route/repair/clock changes.
source [file join [file dirname [info script]] endpoint_precision.tcl]
file mkdir $::env(OUTPUT_DIR)
proc required_env {name} {
  if {![info exists ::env($name)] || $::env($name) eq ""} { error "missing environment variable $name" }
}
foreach {key value} {PATH_REPORT_MIN_GROUP_COUNT 64 PATH_REPORT_MAX_GROUP_COUNT 1024 PATH_REPORT_DEBT_COVERAGE 0.9} {
  if {![info exists ::env($key)]} { set ::env($key) $value }
}
set_cmd_units -time ns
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
set classification [open "$::env(OUTPUT_DIR)/endpoint_classification.tsv" {WRONLY CREAT EXCL}]
puts $classification "mode\tendpoint_hex\tclass\tnative_slack_ns"
foreach mode {max min} {
  set slacks [dict create]
  set paths [find_timing_paths -path_delay $mode -group_path_count $count -endpoint_path_count 1]
  foreach path $paths {
    set endpoint [get_full_name [[$path vertex] pin]]
    set value [sta::time_sta_ui [$path slack]]
    if {![dict exists $slacks $endpoint] || $value < [dict get $slacks $endpoint]} { dict set slacks $endpoint $value }
  }
  # Search::endpoints includes graph leaves without timing constraints.
  # Query every native endpoint directly; a missing bounded report is never
  # the authority for unconstrained status or a zero slack value.
  set direct_count 0
  foreach pin $pins {
    set endpoint [get_full_name $pin]
    # The current API matches a literal group name; empty does not mean all.
    set value 1e30
    foreach group [sta::path_group_names] {
      if {$group eq "unconstrained"} { continue }
      set group_value [sta::endpoint_slack $pin $group $mode]
      if {$group_value < $value} { set value $group_value }
    }
    if {[string is double -strict $value] && abs($value) < 1e20} {
      incr direct_count
      if {![dict exists $slacks $endpoint]} {
        error "Incomplete native endpoint response for $mode $endpoint: reason=missing_path native=$value"
      }
      set path_value [dict get $slacks $endpoint]
      if {![target_endpoint_slack_matches $value $path_value]} {
        error "Incomplete native endpoint response for $mode $endpoint: reason=slack_disagreement native=$value path=$path_value"
      }
      dict set slacks $endpoint $value
      puts $classification "$mode\t[binary encode hex $endpoint]\tconstrained\t$value"
    } else {
      if {[dict exists $slacks $endpoint]} { error "Native/report endpoint constraint mismatch: $endpoint" }
      set category native_unconstrained
      set terminal [sta::sta_to_db_pin $pin]
      if {$terminal ne "NULL"} {
        set inst [$terminal getInst]
        if {$inst ne "NULL"} {
          if {$terminal ne "NULL" && [$terminal getIoType] eq "OUTPUT"} {
            set loads 0
            set net [$terminal getNet]
            if {$net ne "NULL"} {
              foreach load [$net getITerms] { if {$load ne $terminal && [$load getIoType] in {INPUT INOUT}} { incr loads } }
              foreach load [$net getBTerms] { if {[$load getIoType] in {OUTPUT INOUT}} { incr loads } }
            }
            if {$loads == 0} { set category no_fanout_output }
          }
        }
      }
      puts $classification "$mode\t[binary encode hex $endpoint]\t$category\t$value"
    }
  }
  puts $meta "${mode}_direct_constrained_endpoints\t$direct_count"
  puts $meta "${mode}_direct_queried_endpoints\t$count"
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
close $classification
close $meta
report_checks -path_delay max -group_path_count $report_count -endpoint_path_count 1 -digits 10 -no_line_splits -fields {slew cap input nets fanout} -format full_clock_expanded > "$::env(OUTPUT_DIR)/setup_paths.rpt"
report_checks -path_delay min -group_path_count $report_min -endpoint_path_count 1 -digits 10 -no_line_splits -fields {slew cap input nets fanout} -format full_clock_expanded > "$::env(OUTPUT_DIR)/hold_paths.rpt"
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
set power_ok [catch { lassign [sta::design_power [sta::cmd_scene]] internal switching leakage total }]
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
source [file join $::env(FLOW_HOME) cell_reassignment common diagnostics.tcl]
target_write_diagnostics $metrics
close $metrics
set clocks [open "$::env(OUTPUT_DIR)/clock_nets.hex" {WRONLY CREAT EXCL}]
foreach net [sta::find_all_clk_nets] { puts $clocks [binary encode hex [$net getName]] }
close $clocks
puts "TAIWEI_CELL_REASSIGN_MEASUREMENT_COMPLETE endpoints=$count"
