# Common numerical/report policy for independent GRT screening and final extracted STA.
set reset_exceptions [fresh_timing_policy]
set clock_report [open "$::env(FRESH_ARTIFACT_DIR)/clock_nets.hex" {WRONLY CREAT EXCL}]
foreach net [sta::find_all_clk_nets] {
  puts $clock_report [binary encode hex [$net getName]]
}
close $clock_report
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
set unconstrained_ok [check_setup -verbose -unconstrained_endpoints \
  > "$::env(FRESH_ARTIFACT_DIR)/unconstrained_endpoints.rpt"]
check_setup -verbose > "$::env(FRESH_ARTIFACT_DIR)/check_setup.rpt"
set constants [open "$::env(FRESH_ARTIFACT_DIR)/port_constants.tsv" {WRONLY CREAT EXCL}]
set exact_ports {}
foreach port [get_ports *] { dict set exact_ports [get_full_name $port] $port }
foreach terminal [[ord::get_db_block] getBTerms] {
  if {[$terminal getIoType] ni {OUTPUT INOUT}} { continue }
  if {![dict exists $exact_ports [$terminal getName]]} { error "Output port missing from STA exact namespace" }
  set port [dict get $exact_ports [$terminal getName]]
  set pin [sta::get_port_pin $port]
  puts $constants "[binary encode hex [$terminal getName]]\t[sta::pin_sim_logic_value $pin]\t[sta::pin_case_logic_value $pin]\t[sta::pin_logic_value $pin]"
}
close $constants
report_parasitic_annotation -report_unannotated \
  > "$::env(FRESH_ARTIFACT_DIR)/parasitic_annotation.rpt"
report_check_types -max_slew -max_capacitance -max_fanout -violators \
  > "$::env(FRESH_ARTIFACT_DIR)/electrical_checks.rpt"
report_power -digits 10 > "$::env(FRESH_ARTIFACT_DIR)/power.rpt"
report_design_area

set fh [open "$::env(FRESH_ARTIFACT_DIR)/metrics.tsv" {WRONLY CREAT EXCL}]
puts $fh "unconstrained_endpoints_clean\t$unconstrained_ok"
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
puts $fh "additional_false_path_ports\t$reset_exceptions"
puts $fh "constraint_policy\texact input SDC; no additional exceptions"
puts $fh "clock_count\t[llength [all_clocks]]"
set propagated_count 0
foreach clock [all_clocks] { if {[$clock is_propagated]} { incr propagated_count } }
puts $fh "propagated_clock_count\t$propagated_count"
puts $fh "power_activity\tvectorless: input activity 0.1, duty 0.5; no VCD/SAIF"
close $fh
puts "FRESH_STA_COMPLETE"
