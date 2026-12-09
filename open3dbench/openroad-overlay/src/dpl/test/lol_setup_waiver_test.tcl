# End-to-end setup-only-waiver regression. Each case runs in a fresh process.
# The test uses synthetic cells; no archived benchmark or PPA is modified.
set script_dir [file dirname [file normalize [info script]]]
foreach key {LOL_WAIVER_TEST_OUTPUT_DIR LOL_WAIVER_TEST_CASE} {
  if {![info exists ::env($key)]} { error "missing $key" }
}
set out_dir [file normalize $::env(LOL_WAIVER_TEST_OUTPUT_DIR)]
set test_case $::env(LOL_WAIVER_TEST_CASE)
if {$test_case ni {strict_setup waived_setup waived_hold waived_topk_zero waived_row waived_topology}} {
  error "unsupported test case: $test_case"
}
file mkdir $out_dir
read_liberty [file join $script_dir lol_setup_waiver.lib]
read_lef [file join $script_dir lol_setup_waiver.lef]
read_def [file join $script_dir lol_setup_waiver.def]
create_clock -name virtual -period 10
set_input_delay -clock virtual -max 0.2 [get_ports input]
set_input_delay -clock virtual -min 0.1 [get_ports input]
set_output_delay -clock virtual -max 1 [get_ports output]
set_output_delay -clock virtual -min 0 [get_ports output]
set_input_transition 0.02 [get_ports input]
set_load 0.001 [get_ports output]
set_wire_rc -signal -resistance 0.1 -capacitance 0.001

set block [ord::get_db_block]
if {$test_case eq "waived_row"} {
  [$block findInst source] setLocation 1001 1000
}
if {$test_case eq "waived_topology"} {
  set h [odb::dbInst_create $block [[ord::get_db] findMaster HBT_BOTIN] orphan]
  $h setLocation 9000 3000
  $h setPlacementStatus PLACED
  set b [odb::dbNet_create $block orphan_BOT]
  set t [odb::dbNet_create $block orphan_TOP]
  [$h findITerm BOT] connect $b
  [$h findITerm TOP] connect $t
  $h setDoNotTouch true
}
proc physical_state {} {
  set records {}
  foreach inst [[ord::get_db_block] getInsts] {
    set pins {}
    foreach pin [$inst getITerms] {
      set net [$pin getNet]
      lappend pins [list [[$pin getMTerm] getName] [expr {$net eq "NULL" ? "" : [$net getName]}]]
    }
    lappend records [list [$inst getName] [[$inst getMaster] getName] \
        [$inst getLocation] [$inst getOrient] [$inst getPlacementStatus] \
        [$inst isDoNotTouch] [lsort $pins]]
  }
  return [lsort $records]
}
set original_state [physical_state]
estimate_parasitics -placement

# Interpose the actual production Tcl refresh callback. The fixture creates
# a deliberately adverse setup surrogate; the hold case also creates a min
# regression. Constraints are a pure function of the mover's physical tier,
# so a correct undo+refresh reconstructs precisely the baseline timing.
rename estimate_parasitics waiver_original_estimate_parasitics
set refresh_count 0
proc estimate_parasitics {args} {
  incr ::refresh_count
  waiver_original_estimate_parasitics {*}$args
  set upper [string match *_upper [[[[ord::get_db_block] findInst mover] getMaster] getName]]
  set setup_delay [expr {$upper ? 1000 : 1}]
  set hold_delay [expr {$upper && $::test_case eq "waived_hold" ? -1000 : 0}]
  set_output_delay -clock virtual -max $setup_delay [get_ports output]
  set_output_delay -clock virtual -min $hold_delay [get_ports output]
}
set waiver_args {}
if {$test_case ne "strict_setup"} { lappend waiver_args -allow_route_feedback_sta_waiver }
set topk [expr {$test_case eq "waived_topk_zero" ? 0 : 1}]
set report [file join $out_dir ${test_case}.json]
set code [catch {
  if {$test_case eq "waived_topk_zero"} {
    # The public Tcl parser already rejects zero. Exercise the production
    # C++ boundary directly to cover non-Tcl callers as well, with the exact
    # same arguments and only topk=0 intentionally invalid.
    dpl::detailed_placement_3d_cmd star3d _bottom _upper \
        {HBT_BOTIN HBT_TOPIN} 4 1 100 100 10 2 2 \
        {timing=1 hpwl=0 hbt=0 density=0 thermal=0 displacement=0} \
        0.95 4 0.05 1 0 0 {mover} {} none 8 0 wns_then_tns \
        $report {} 0 0 1 1
  } else {
    detailed_placement_3d -mode star3d -forced_cells {mover} \
        -bottom_suffix _bottom -upper_suffix _upper \
        -hbt_masters {HBT_BOTIN HBT_TOPIN} -thermal_grid {2 2} \
        -critical_paths 4 -path_cap 4 -max_cluster_size 1 -max_segment_size 1 \
        -batch_migration_percent 100 -max_total_migration_percent 100 \
        -max_displacement 10 -sta_verify_topk $topk -hbt_spacing 1 \
        -weights {timing=1 hpwl=0 hbt=0 density=0 thermal=0 displacement=0} \
        -report_file $report {*}$waiver_args
  }
} error_text]
if {$test_case eq "waived_topk_zero"} {
  if {!$code || ![string match {*require fresh-RC counterfactual STA*} $error_text]} {
    error "waiver incorrectly permitted topk=0: $code $error_text"
  }
  if {$refresh_count != 0 || [physical_state] ne $original_state} {
    error "invalid verification configuration changed physical state"
  }
  puts "PASS: $test_case rejects skipping fresh setup/hold timing"
  exit
}
if {$code} { error $error_text }
set fh [open $report r]
set text [read $fh]
close $fh
proc require_match {pattern message} {
  if {![regexp -- $pattern $::text]} { error "$::test_case: $message" }
}
if {$test_case eq "waived_setup"} {
  require_match {"status": "qualified_batch"} {setup-only waiver did not qualify candidate}
  require_match {"setup_sta_waived":true} {actual setup waiver was not recorded}
  require_match {"verified":true} {waived trial did not execute timing verification}
  require_match {"fresh_placement_rc":true} {waived trial did not refresh placement RC}
  if {$refresh_count < 4} { error "missing baseline/trial/undo/replay RC refreshes: $refresh_count" }
  if {[[[$block findInst mover] getMaster] getName] ne "BUF_X1_upper"} {
    error "qualified report did not correspond to actual tier migration"
  }
  foreach inst [$block getInsts] {
    if {[string match HBT_* [[$inst getMaster] getName]] && ![$inst isDoNotTouch]} {
      error "accepted new HBT is not protected"
    }
  }
} else {
  require_match {"status": "no_qualified_migration"} {unsafe or nonimproving trial was accepted}
  if {[physical_state] ne $original_state} { error "rejected trial failed exact physical/pin/protection rollback" }
  if {$test_case eq "strict_setup"} {
    require_match {COUNTERFACTUAL_SETUP_NOT_IMPROVED} {strict setup guard missing}
  } elseif {$test_case eq "waived_hold"} {
    require_match {COUNTERFACTUAL_HOLD_GUARD} {setup waiver incorrectly skipped hold guard}
    require_match {"verified":true} {hold rejection has no measured trial evidence}
  } elseif {$test_case eq "waived_row"} {
    require_match {CHECK_PLACEMENT_3D_GUARD} {waiver skipped full standard-cell geometry guard}
    require_match {"row_site":1} {row violation not reported}
  } elseif {$test_case eq "waived_topology"} {
    require_match {CHECK_PLACEMENT_3D_GUARD:ORPHAN_HBT:orphan} {waiver skipped full logical topology guard}
  }
}
puts "PASS: $test_case, actual placement-RC refreshes=$refresh_count"
