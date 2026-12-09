# Open3DBench integration regression for the tier-aware Resizer.
# Run from src/rsz/test with the rebuilt OpenROAD:
#   openroad -exit tier_safe_repair.tcl
#   TIER_REPAIR_TEST=hbt_protection openroad -exit tier_safe_repair.tcl
#   TIER_REPAIR_TEST=bottom_hold openroad -exit tier_safe_repair.tcl
#   TIER_REPAIR_TEST=upper_hold openroad -exit tier_safe_repair.tcl
# Uses real merged LoL LEF/Liberty, not mock timing tables. Runtime fixtures
# are written only into a unique temporary directory and kept for diagnosis.

set test_dir [pwd]
if {[info exists ::env(TIER_REPAIR_TEST_DIR)]} {
  set test_dir $::env(TIER_REPAIR_TEST_DIR)
} elseif {![file exists [file join $test_dir tier_safe_repair.def]]} {
  set test_dir [file dirname [file normalize [info script]]]
}
if {![file exists [file join $test_dir tier_safe_repair.def]]} {
  error "run from src/rsz/test or set TIER_REPAIR_TEST_DIR to that directory"
}
set tree [file normalize [file join $test_dir ../../../..]]
set platform [file join $tree flow/platforms/nangate45_3D]
read_liberty $platform/lib_bottom/NangateOpenCellLibrary_typical.bottom.lib
read_liberty $platform/lib_upper/NangateOpenCellLibrary_typical.upper.lib
read_lef $platform/lef/NangateOpenCellLibrary.tech.lef
read_lef $platform/lef_bottom/NangateOpenCellLibrary.macro.mod.bottom.lef
read_lef $platform/lef_upper/NangateOpenCellLibrary.macro.mod.upper.lef

proc tier_test_assert {condition message} {
  if {![uplevel 1 [list expr $condition]]} { error $message }
}

proc tier_test_buffer_before {name master load_name load_port} {
  set block [ord::get_db_block]
  set pin [[$block findInst $load_name] findITerm $load_port]
  set old_net [$pin getNet]
  set new_net [odb::dbNet_create $block ${name}_net]
  set inst [odb::dbInst_create $block [[ord::get_db] findMaster $master] $name]
  $inst setLocation 50000 20000
  $inst setPlacementStatus PLACED
  $pin disconnect
  $pin connect $new_net
  [$inst findITerm A] connect $old_net
  [$inst findITerm Z] connect $new_net
  return $inst
}

proc tier_test_hbt_pins {} {
  set result {}
  foreach inst [[ord::get_db_block] getInsts] {
    if {![string match HBT_* [[$inst getMaster] getName]]} { continue }
    foreach pin [$inst getITerms] {
      dict set result [$inst getName] [[$pin getMTerm] getName] [[$pin getNet] getName]
    }
  }
  return $result
}

# Exercise the real flow guard procedures against actual ODB objects, without
# invoking load_design or repair commands a second time.
set fd [open $tree/flow/scripts_3D/lol_pre_route_opt.tcl r]
set flow_script [read $fd]
close $fd
set proc_start [string first {proc preopt_env_default} $flow_script]
set proc_end [string first {load_design 4_cts.odb} $flow_script]
eval [string range $flow_script $proc_start [expr {$proc_end - 1}]]
# Exercise the exact flow code that restores the old platform's forbidden
# upper buffers; ordinary unrelated dont-use cells stay outside this policy.
proc tier_test_upper_buffers {} {
  global flow_script
  set_dont_use {BUF_X1_upper BUF_X2_upper BUF_X4_upper BUF_X8_upper BUF_X16_upper BUF_X32_upper CLKBUF_X1_upper CLKBUF_X2_upper CLKBUF_X3_upper}
  set policy_start [string first {# The old platform list} $flow_script]
  set policy_end [string first {set tier_before [preopt_tier_snapshot]} $flow_script]
  eval [string range $flow_script $policy_start [expr {$policy_end - 1}]]
}

set mode structural
if {[info exists ::env(TIER_REPAIR_TEST)]} { set mode $::env(TIER_REPAIR_TEST) }
if {$mode in {structural hbt_protection boundary_removal boundary_buffering}} {
  read_def $test_dir/tier_safe_repair.def
  if {$mode in {boundary_removal boundary_buffering}} {
    # AES max_cap408 -> HBT_BOTIN/BOT is this exact graph shape. The
    # buffer's output net has no port: mergeNet really would move the HBT.
    tier_test_buffer_before before_b BUF_X1_bottom hbt_bi BOT
    tier_test_buffer_before before_u BUF_X1_upper hbt_ti TOP
    tier_test_buffer_before after_b BUF_X1_bottom sink_b A
    tier_test_buffer_before after_u BUF_X1_upper sink_u A
    foreach name {hbt_bi hbt_ti} {
      [[ord::get_db_block] findInst $name] setDoNotTouch true
    }
  }
  tier_test_upper_buffers
  create_clock -name clk -period 1
  set_input_delay -clock clk 0.1 [all_inputs]
  set_output_delay -clock clk 0.1 [all_outputs]
  source $platform/setRC.tcl
  set_load 100 [get_ports {out_b out_u}]
  estimate_parasitics -placement

  set block [ord::get_db_block]
  set tier_before [preopt_tier_snapshot]
  tier_test_assert {[dict size [dict get $tier_before mixed]] == 0} "fixture has mixed-tier physical nets"
  if {$mode eq "boundary_removal"} {
    set hbt_before [tier_test_hbt_pins]
    foreach name {before_b before_u} {
      set inst [$block findInst $name]
      $inst setDoNotTouch true
      $inst setPlacementStatus FIRM
      remove_buffers [get_cells $name]
      set inst [$block findInst $name]
      tier_test_assert {$inst ne "NULL"} "buffer driving protected HBT was removed"
      tier_test_assert {[$inst isDoNotTouch]} "rejected manual ECO cleared dont-touch"
      tier_test_assert {[$inst getPlacementStatus] eq "FIRM"} "rejected manual ECO changed placement status"
    }
    # A protected HBT on the SURVIVING net does not need reconnecting.
    # This safe ordinary-buffer deletion must still be allowed.
    foreach name {after_b after_u} {
      remove_buffers [get_cells $name]
      tier_test_assert {[$block findInst $name] eq "NULL"} "safe same-tier buffer removal was disabled"
    }
    tier_test_assert {[tier_test_hbt_pins] eq $hbt_before} "HBT pin membership changed during removal"
  } elseif {$mode eq "boundary_buffering"} {
    set hbt_before [tier_test_hbt_pins]
    [$block findInst before_b] setDoNotTouch true
    # The direct repair-net entry point exercises its endpoint preflight;
    # ordinary driver sizing is allowed, topology edits are not.
    foreach name {before_b before_u} {
      rsz::repair_net_cmd [get_nets ${name}_net] 0.000001 0 0
    }
    tier_test_assert {[tier_test_hbt_pins] eq $hbt_before} "repair_net reconnected protected HBT"
  }
  if {$mode eq "structural"} {
    foreach {name side} {resize_b bottom resize_u upper} {
      rsz::resize_to_target_slew [get_pins $name/Z]
      set master [[[$block findInst $name] getMaster] getName]
      tier_test_assert {[string match *_$side $master]} "resize crossed tier: $name $master"
      tier_test_assert {$master ne "BUF_X1_$side"} "normal same-tier sizing did not execute: $name"
    }
  }
  foreach {name port master} {hbt_bi TOP HBT_BOTIN hbt_ti BOT HBT_TOPIN} {
    rsz::resize_to_target_slew [get_pins $name/$port]
    # Even explicitly requested removal must not erase a physical HBT.
    remove_buffers [get_cells $name]
    set inst [$block findInst $name]
    tier_test_assert {$inst ne "NULL"} "physical HBT was removed: $name"
    tier_test_assert {[[$inst getMaster] getName] eq $master} "physical HBT was resized: $name"
    foreach side {BOT TOP} {
      tier_test_assert {[[$inst findITerm $side] getNet] ne "NULL"} "disconnected HBT: $name/$side"
    }
  }
  preopt_check_tier_invariants $tier_before [preopt_tier_snapshot]
  puts "TIER_SAFE_REPAIR_PASS $mode: both HBT directions preserved"
} elseif {$mode in {bottom_hold upper_hold boundary_hold}} {
  set side [lindex [split $mode _] 0]
  if {$mode eq "boundary_hold"} {set side bottom}
  set fd [open $test_dir/repair_hold1.def r]
  set fixture [read $fd]
  close $fd
  set fixture [string map [list BUF_X1 BUF_X1_$side DFF_X1 DFF_X1_$side AND2_X1 AND2_X1_$side] $fixture]
  set fd [file tempfile fixture_path tier_safe_hold_]
  puts $fd $fixture
  close $fd
  puts "tier repair runtime fixture: $fixture_path"
  read_def $fixture_path
  if {$mode eq "boundary_hold"} {
    set block [ord::get_db_block]
    set bot [odb::dbInst_create $block [[ord::get_db] findMaster HBT_BOTIN] hold_hbt_bi]
    set top [odb::dbInst_create $block [[ord::get_db] findMaster HBT_TOPIN] hold_hbt_ti]
    set upper [odb::dbNet_create $block hold_upper]
    set lower [odb::dbNet_create $block hold_lower]
    foreach inst [list $bot $top] {
      $inst setLocation 85000 95000
      $inst setPlacementStatus PLACED
    }
    [$bot findITerm BOT] connect [$block findNet u1z]
    [$bot findITerm TOP] connect $upper
    [$top findITerm TOP] connect $upper
    [$top findITerm BOT] connect $lower
    foreach port {A1 A2} {
      set pin [[$block findInst u2] findITerm $port]
      $pin disconnect
      $pin connect $lower
    }
    # A legal hold repair remains possible at u2/Z -> r3/D. The path's
    # upstream protected ordinary drivers/HBTs must not be disconnected.
    foreach name {r2 u1 hold_hbt_bi hold_hbt_ti} {
      [$block findInst $name] setDoNotTouch true
    }
    set hbt_before [tier_test_hbt_pins]
  }
  tier_test_upper_buffers
  create_clock -period 2 clk
  set_input_delay -clock clk 0 {in1 in2}
  set_propagated_clock clk
  source $platform/setRC.tcl
  set_wire_rc -layer metal1
  estimate_parasitics -placement
  set before [llength [[ord::get_db_block] getInsts]]
  if {$mode eq "boundary_hold"} {
    set end_path [lindex [find_timing_paths -path_delay min -to [get_pins r3/D]] 0]
    tier_test_assert {$end_path ne ""} "boundary fixture has no hold timing path"
    set hold_slack [$end_path slack]
    # Request exactly a small additional delay, not the earlier stress-test
    # margin that exceeded this tiny fixture's buffer-count budget.
    set hold_margin [expr {$hold_slack + [sta::time_ui_sta 0.010]}]
    puts "boundary_hold: initial_slack_seconds=$hold_slack requested_margin_seconds=$hold_margin"
    rsz::repair_hold_pin [get_pins r3/D] 0.0 $hold_margin 0 1.0 100
  } else {
    rsz::repair_hold_pin [get_pins r3/D] 0.0 0.0 0 1.0 100
  }
  set after [llength [[ord::get_db_block] getInsts]]
  tier_test_assert {$after > $before} "hold repair inserted no buffers; test did not exercise insertion"
  foreach inst [[ord::get_db_block] getInsts] {
    set master [[$inst getMaster] getName]
    if {[string match HBT_* $master]} {continue}
    tier_test_assert {[string match *_$side $master]} "hold buffer inserted on wrong tier: [$inst getName] $master"
  }
  if {$mode eq "boundary_hold"} {
    tier_test_assert {[tier_test_hbt_pins] eq $hbt_before} "hold repair reconnected protected HBT"
  }
  puts "TIER_SAFE_REPAIR_PASS $mode: [expr {$after - $before}] same-tier hold buffers inserted"
} else {
  error "unknown TIER_REPAIR_TEST=$mode"
}
