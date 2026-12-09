# A separate OpenROAD process, with no in-memory guide/placement parasitics.
source $::env(SCRIPTS_DIR)/fresh_route_contract.tcl
fresh_record_environment sta
source $::env(SCRIPTS_DIR)/load.tcl
load_design fixed_iter1.odb 4_cts.sdc "Fresh STA from extracted SPEF"
source $::env(SCRIPTS_DIR)/fresh_liberty_coverage.tcl
fresh_check_liberty "$::env(FRESH_ARTIFACT_DIR)/sta.liberty"
set reset_exceptions [fresh_timing_policy]
read_spef "$::env(FRESH_ARTIFACT_DIR)/fixed_iter1.spef"
# Numerical timing fields below are explicitly ns; OpenSTA design_power is W,
# independent of Liberty's leakage-power or command display units.
set_cmd_units -time ns
set_power_activity -input -activity 0.1 -duty 0.5
report_units
sta::write_units_json "$::env(FRESH_ARTIFACT_DIR)/units.json"
report_checks -path_delay max -group_count 5 -digits 8 \
  -fields {slew cap input nets fanout} -format full_clock_expanded \
  > "$::env(FRESH_ARTIFACT_DIR)/setup_paths.rpt"
report_checks -path_delay min -group_count 5 -digits 8 \
  -fields {slew cap input nets fanout} -format full_clock_expanded \
  > "$::env(FRESH_ARTIFACT_DIR)/hold_paths.rpt"
report_checks -unconstrained -group_count 5 -digits 8 \
  > "$::env(FRESH_ARTIFACT_DIR)/unconstrained_paths.rpt"
report_parasitic_annotation -report_unannotated \
  > "$::env(FRESH_ARTIFACT_DIR)/parasitic_annotation.rpt"
report_check_types -max_slew -max_capacitance -max_fanout -violators \
  > "$::env(FRESH_ARTIFACT_DIR)/electrical_checks.rpt"
report_power -digits 10 > "$::env(FRESH_ARTIFACT_DIR)/power.rpt"
report_design_area

set fh [open "$::env(FRESH_ARTIFACT_DIR)/metrics.tsv" {WRONLY CREAT EXCL}]
foreach mode {max min} {
  puts $fh "${mode}_tns_ns\t[sta::total_negative_slack -$mode]"
  puts $fh "${mode}_worst_slack_ns\t[sta::worst_slack -$mode]"
  puts $fh "${mode}_wns_ns\t[sta::worst_negative_slack -$mode]"
  puts $fh "${mode}_violating_endpoints\t[sta::endpoint_violation_count $mode]"
}
lassign [sta::design_power [sta::cmd_corner]] internal switching leakage total
foreach {key value} [list power_internal_w $internal power_switching_w $switching \
    power_leakage_w $leakage power_total_w $total] { puts $fh "$key\t$value" }
puts $fh "design_area_um2\t[expr {[rsz::design_area] * 1.0e12}]"
set block [ord::get_db_block]
set dbu [$block getDbUnitsPerMicron]
set physical_area 0.0
set hbt_area 0.0
set hbt_count 0
foreach inst [$block getInsts] {
  set master [$inst getMaster]
  set area [expr {double([$master getWidth]) * [$master getHeight] / ($dbu * $dbu)}]
  set physical_area [expr {$physical_area + $area}]
  if {[string match -nocase *hbt* [$master getName]]} {
    incr hbt_count
    set hbt_area [expr {$hbt_area + $area}]
  }
}
puts $fh "instance_count\t[llength [$block getInsts]]"
puts $fh "hbt_count\t$hbt_count"
puts $fh "physical_master_area_including_fillers_um2\t$physical_area"
puts $fh "hbt_master_area_um2\t$hbt_area"
close $fh
set fh [open "$::env(FRESH_ARTIFACT_DIR)/timing_policy.tsv" {WRONLY CREAT EXCL}]
puts $fh "clock_policy\tideal"
puts $fh "reset_false_path_ports\t$reset_exceptions"
puts $fh "clock_count\t[llength [all_clocks]]"
set propagated_count 0
foreach clock [all_clocks] { if {[$clock is_propagated]} { incr propagated_count } }
puts $fh "propagated_clock_count\t$propagated_count"
puts $fh "power_activity\tvectorless: input activity 0.1, duty 0.5; no VCD/SAIF"
close $fh
puts "FRESH_STA_COMPLETE"
