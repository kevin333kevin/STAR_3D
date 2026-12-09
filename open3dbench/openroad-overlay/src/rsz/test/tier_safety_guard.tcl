# Fast, database-free positive/negative tests of the actual LoL flow gate.
# Usage: tclsh openroad-src/src/rsz/test/tier_safety_guard.tcl
set test_dir [file dirname [file normalize [info script]]]
set tree [file normalize [file join $test_dir ../../../..]]
set fd [open $tree/flow/scripts_3D/lol_pre_route_opt.tcl r]
set flow_script [read $fd]
close $fd
if {![info complete $flow_script]} { error "incomplete preopt Tcl syntax" }
set start [string first {proc preopt_master_tier} $flow_script]
set end [string first {load_design 4_cts.odb} $flow_script]
eval [string range $flow_script $start [expr {$end - 1}]]

proc expect_rejected {before after reason} {
  if {![catch {preopt_check_tier_invariants $before $after} message]} {
    error "gate missed: $reason"
  }
  if {[string first $reason $message] < 0} {
    error "gate failed for unexpected reason: $message"
  }
}

set baseline [dict create tiers [dict create a 1 b 2] \
  hbts [dict create h [list HBT_BOTIN {1 2} R0]] mixed {}]
preopt_check_tier_invariants $baseline $baseline

set bad $baseline
dict set bad tiers a 2
expect_rejected $baseline $bad {unmanaged tier change}

set bad $baseline
dict unset bad hbts h
expect_rejected $baseline $bad {HBT removed, resized, or moved}

set bad $baseline
dict set bad hbts h [list HBT_TOPIN {1 2} R0]
expect_rejected $baseline $bad {HBT removed, resized, or moved}

set bad $baseline
dict set bad hbts h [list HBT_BOTIN {2 2} R0]
expect_rejected $baseline $bad {HBT removed, resized, or moved}

set bad $baseline
dict set bad hbts h [list HBT_BOTIN {1 2} MY]
expect_rejected $baseline $bad {HBT removed, resized, or moved}

set bad $baseline
dict set bad hbts h2 [list HBT_TOPIN {5 6} R0]
expect_rejected $baseline $bad {repair changed the number of HBTs}

set bad $baseline
dict set bad mixed n [dict create 1 {a/Z} 2 {b/A}]
expect_rejected $baseline $bad {new mixed-tier physical net}

set legacy $bad
preopt_check_tier_invariants $legacy $legacy

dict set bad mixed n 2 {b/A c/A}
expect_rejected $legacy $bad {new endpoint on mixed-tier physical net}

set improved $legacy
dict unset improved mixed n
preopt_check_tier_invariants $legacy $improved

set same_tier_new_buffer $baseline
dict set same_tier_new_buffer tiers hold1 2
preopt_check_tier_invariants $baseline $same_tier_new_buffer
puts "tier-safety flow gate: 12 positive/negative cases passed"
