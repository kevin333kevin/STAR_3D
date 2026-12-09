# Provide the diff_file alias used by the 2D fixtures.
source helpers.tcl
if {![llength [info commands diff_file]]} {
  proc diff_file {args} {
    if {[diff_files {*}$args]} { error "DEF golden mismatch" }
  }
}
source $::env(TIER_2D_TEST).tcl
