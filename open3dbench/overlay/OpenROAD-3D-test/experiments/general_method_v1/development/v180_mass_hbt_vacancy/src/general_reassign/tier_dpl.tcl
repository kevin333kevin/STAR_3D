# Legalize one die in isolation.  The other die and all HBTs are removed only
# from this disposable process, so projected cross-tier overlap is invisible
# to ordinary OpenDP.  The merged topology database remains immutable.
proc hx {s} { return [binary encode hex [encoding convertto utf-8 $s]] }
proc box_values {box} {
  if {[llength $box] == 4 && [string is integer -strict [lindex $box 0]]} {
    return $box
  }
  return [list [$box xMin] [$box yMin] [$box xMax] [$box yMax]]
}

foreach required {TIER_DPL_INPUT TIER_DPL_SUFFIX TIER_DPL_PROTECTED
                  TIER_DPL_POSES TIER_DPL_REPORT TIER_DPL_MAX_DISPLACEMENT_UM} {
  if {![info exists ::env($required)]} { error "$required is required" }
}
read_db $::env(TIER_DPL_INPUT)
set protected [dict create]
set pf [open $::env(TIER_DPL_PROTECTED) r]
while {[gets $pf line] >= 0} {
  if {$line ne ""} {
    dict set protected [encoding convertfrom utf-8 [binary decode hex $line]] 1
  }
}
close $pf

set block [ord::get_db_block]
foreach inst [$block getInsts] {
  set master [$inst getMaster]
  set master_name [$master getName]
  if {[string match -nocase "*hbt*" $master_name]
      || ![string match "*$::env(TIER_DPL_SUFFIX)" $master_name]} {
    odb::dbInst_destroy $inst
    continue
  }
  set seq 0
  set block_master 0
  catch { set seq [$master isSequential] }
  catch { set block_master [$master isBlock] }
  if {!$seq && [regexp -nocase {(dff|sdff|dffrs|latch|lat|dlh|dll)} $master_name]} {
    set seq 1
  }
  set status [$inst getPlacementStatus]
  if {[dict exists $protected [$inst getName]] || [$inst isDoNotTouch]
      || $seq || $block_master || $status in {LOCKED FIRM COVER}} {
    $inst setPlacementStatus FIRM
  }
}

set detailed_report "$::env(TIER_DPL_REPORT).detailed.json"
set check_report "$::env(TIER_DPL_REPORT).check.json"
detailed_placement -max_displacement $::env(TIER_DPL_MAX_DISPLACEMENT_UM) \
  -report_file_name $detailed_report
check_placement -verbose -report_file_name $check_report

# OpenDP creates its JSON report only when it has violations to record.  A
# successful run therefore gets this durable positive attestation as well as
# the process log and complete pose table.
set report_fh [open $::env(TIER_DPL_REPORT) {WRONLY CREAT TRUNC}]
puts $report_fh "schema\tgeneral_reassign_tier_dpl_report_v1"
puts $report_fh "status\tcomplete_no_placement_violations"
puts $report_fh "suffix\t$::env(TIER_DPL_SUFFIX)"
puts $report_fh "instance_count\t[llength [$block getInsts]]"
puts $report_fh "max_displacement_um\t$::env(TIER_DPL_MAX_DISPLACEMENT_UM)"
puts $report_fh "detailed_violation_report_exists\t[file exists $detailed_report]"
puts $report_fh "check_violation_report_exists\t[file exists $check_report]"
close $report_fh

set fh [open $::env(TIER_DPL_POSES) {WRONLY CREAT TRUNC}]
puts $fh "# general_reassign_tier_dpl_poses_v1"
set names {}
foreach inst [$block getInsts] { lappend names [$inst getName] }
foreach name [lsort $names] {
  set inst [$block findInst $name]
  set master [$inst getMaster]
  lassign [$inst getLocation] x y
  lassign [box_values [$inst getBBox]] bx0 by0 bx1 by1
  puts $fh [join [list P [hx [$inst getName]] [hx [$master getName]] \
    $x $y [$inst getOrient] $bx0 $by0 $bx1 $by1] "\t"]
}
close $fh
puts "GENERAL_REASSIGN_TIER_DPL_COMPLETE"
