# Read-only command tracing. Child clocks are supplied by a persistent Python
# process using time.monotonic; parent wall is measured by stage_process.py.
namespace eval tw_observe {
  variable channel ""
  variable stack {}
  variable busy 0
}
proc tw_observe::event {args} {
  variable channel
  if {$channel eq ""} { return "" }
  puts $channel [join $args "\t"]
  flush $channel
  if {[gets $channel response] < 0} { error "monotonic observer terminated" }
  return $response
}
proc tw_observe::command {command args} {
  variable busy
  variable stack
  if {$busy} { return }
  set busy 1
  set operation [lindex $args end]
  if {$operation eq "enter"} {
    set name [namespace tail [lindex $command 0]]
    if {$name in {detailed_route detailed_route_step_iteration step_dr}} {
      tw_observe::event router $name entered [binary encode hex $command] [pid]
    }
    set parent $::env(CELL_REASSIGN_PARENT_ID)
    if {[llength $stack]} { set parent [lindex [lindex $stack end] 0] }
    set token [tw_observe::event begin $name $parent [binary encode hex [encoding convertto utf-8 $command]]]
    if {[llength $stack]} {
      # This traced command has a traced child; its time is inclusive.
      set entry [lindex $stack end]
      lset entry 1 parent
      lset stack end $entry
    }
    lappend stack [list $token leaf]
  } else {
    set code [lindex $args 0]
    tw_observe::event end {*}[list [lindex [lindex $stack end] 0] $code [lindex [lindex $stack end] 1]]
    set stack [lrange $stack 0 end-1]
  }
  set busy 0
}
if {[info exists ::env(CELL_REASSIGN_STAGE_RECORDS)] && $::env(CELL_REASSIGN_STAGE_RECORDS) ne ""} {
  set observer [file join $::env(FLOW_HOME) cell_reassignment common observe.py]
  set python [expr {[info exists ::env(PYTHON_EXE)] ? $::env(PYTHON_EXE) : "python3"}]
  set tw_observe::channel [open [list | $python -B $observer] r+]
  fconfigure $tw_observe::channel -buffering line -encoding utf-8
  foreach name {read_def read_db read_sdc estimate_parasitics initialize_floorplan place_pins
    global_placement detailed_placement check_placement clock_tree_synthesis
    repair_timing repair_design repair_clock_nets global_route pin_access
    detailed_route extract_parasitics write_spef read_spef report_checks report_tns report_wns
    write_db write_def write_verilog write_sdc pdngen macro_placement
    grt::global_route drt::detailed_route_step_iteration drt::step_dr} {
    if {[llength [info commands $name]]} {
      trace add execution $name {enter leave} tw_observe::command
    }
  }
}
