# Explicit inputs; never append clock/reset exceptions to the supplied SDC.
proc legal_load {} {
  foreach key {LEGAL_INPUT_DB LEGAL_INPUT_SDC LEGAL_REPORT_DIR SCRIPTS_DIR PLATFORM_DIR} {
    if {![info exists ::env($key)] || $::env($key) eq ""} { error "Missing $key" }
  }
  file mkdir $::env(LEGAL_REPORT_DIR)
  source $::env(SCRIPTS_DIR)/load.tcl
  source $::env(SCRIPTS_DIR)/read_liberty.tcl
  read_db $::env(LEGAL_INPUT_DB)
  read_sdc $::env(LEGAL_INPUT_SDC)
  if {[file exists $::env(PLATFORM_DIR)/derate.tcl]} { source $::env(PLATFORM_DIR)/derate.tcl }
  source $::env(PLATFORM_DIR)/setRC.tcl
  # Use the ideal-clock setting from the native flow.
  if {![llength [all_clocks]]} { error "No clocks loaded from supplied SDC" }
  foreach clock [all_clocks] {
    if {[$clock is_propagated]} { error "Expected original ideal clock: [$clock name]" }
  }
  set_cmd_units -time ns
}

proc legal_tier {name} {
  if {[string match *_bottom $name]} { return bottom }
  if {[string match *_upper $name]} { return upper }
  if {$name in {HBT_BOTIN HBT_TOPIN}} { return hbt }
  return unknown
}

proc legal_pin_signature {master} {
  set pins {}
  foreach pin [$master getMTerms] {
    lappend pins [list [$pin getName] [$pin getIoType] [$pin getSigType]]
  }
  return [lsort $pins]
}

proc legal_model_covers {master} {
  set model [sta::find_liberty_cell [$master getName]]
  if {$model eq "NULL"} { return 0 }
  foreach pin [$master getMTerms] {
    if {[$pin getSigType] in {POWER GROUND}} { continue }
    if {[$model find_liberty_port [$pin getName]] eq "NULL"} { return 0 }
  }
  return 1
}

proc legal_snapshot {} {
  set result [dict create instances {} nets {} ports {}]
  foreach inst [[ord::get_db_block] getInsts] {
    set pins {}
    foreach pin [$inst getITerms] {
      set net [$pin getNet]
      dict set pins [[$pin getMTerm] getName] [expr {$net eq "NULL" ? "" : [$net getName]}]
    }
    dict set result instances [$inst getName] [dict create master [[$inst getMaster] getName] \
      location [$inst getLocation] orient [$inst getOrient] status [$inst getPlacementStatus] \
      dont_touch [$inst isDoNotTouch] pins $pins]
  }
  foreach net [[ord::get_db_block] getNets] {
    set pins {}
    foreach pin [$net getITerms] { lappend pins [list I [[$pin getInst] getName] [[$pin getMTerm] getName]] }
    foreach pin [$net getBTerms] { lappend pins [list B [$pin getName]] }
    dict set result nets [$net getName] [dict create pins [lsort $pins] type [$net getSigType] dont_touch [$net isDoNotTouch]]
  }
  foreach port [[ord::get_db_block] getBTerms] {
    dict set result ports [$port getName] [list [$port getIoType] [$port getSigType]]
  }
  return $result
}

proc legal_metrics {prefix} {
  set_power_activity -input -activity 0.1 -duty 0.5
  set fp [open ${prefix}.tsv w]
  foreach mode {max min} {
    puts $fp "${mode}_tns_ns\t[sta::total_negative_slack -$mode]"
    puts $fp "${mode}_worst_slack_ns\t[sta::worst_slack -$mode]"
    puts $fp "${mode}_wns_ns\t[expr {min(0.0, [sta::worst_slack -$mode])}]"
    puts $fp "${mode}_violating_endpoints\t[sta::endpoint_violation_count $mode]"
  }
  lassign [sta::design_power [sta::cmd_corner]] internal switching leakage total
  foreach {key value} [list power_internal_w $internal power_switching_w $switching \
      power_leakage_w $leakage power_total_w $total] { puts $fp "$key\t$value" }
  puts $fp "design_area_um2\t[expr {[rsz::design_area] * 1.0e12}]"
  set block [ord::get_db_block]
  set dbu [$block getDbUnitsPerMicron]
  set areas [dict create bottom 0.0 upper 0.0 hbt 0.0 unknown 0.0]
  set counts [dict create bottom 0 upper 0 hbt 0 unknown 0]
  foreach inst [$block getInsts] {
    set master [$inst getMaster]
    set tier [legal_tier [$master getName]]
    dict set areas $tier [expr {[dict get $areas $tier] + double([$master getWidth])*[$master getHeight]/($dbu*$dbu)}]
    dict incr counts $tier
  }
  dict for {tier area} $areas { puts $fp "physical_area_${tier}_um2\t$area" }
  dict for {tier count} $counts { puts $fp "instance_count_${tier}\t$count" }
  close $fp
}
