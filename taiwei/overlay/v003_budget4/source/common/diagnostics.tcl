# Read-only projected HPWL and actual detailed-wire path length. The latter
# excludes vertical via length, as does OpenDB dbWire::getLength().
proc target_write_diagnostics {metrics} {
  set block [ord::get_db_block]
  set units [$block getDbUnitsPerMicron]
  set hpwl 0
  set missing_pins 0
  set detailed_nets 0
  set cross_tier 0
  foreach net [$block getNets] {
    if {[$net getSigType] in {POWER GROUND}} { continue }
    set coordinates {}
    set sides [dict create]
    foreach pin [$net getITerms] {
      lassign [$pin getAvgXY] valid x y
      if {$valid} { lappend coordinates [list $x $y] } else { incr missing_pins }
      if {[regexp {_(bottom|upper)$} [[[$pin getInst] getMaster] getName] -> side]} { dict set sides $side 1 }
    }
    foreach term [$net getBTerms] {
      lassign [$term getFirstPinLocation] valid x y
      if {$valid} { lappend coordinates [list $x $y] } else { incr missing_pins }
    }
    if {[dict size $sides]>1} { incr cross_tier }
    if {[llength $coordinates]} {
      lassign [lindex $coordinates 0] xmin ymin
      set xmax $xmin
      set ymax $ymin
      foreach point $coordinates {
        lassign $point x y
        set xmin [expr {min($xmin,$x)}]
        set xmax [expr {max($xmax,$x)}]
        set ymin [expr {min($ymin,$y)}]
        set ymax [expr {max($ymax,$y)}]
      }
      set hpwl [expr {$hpwl+$xmax-$xmin+$ymax-$ymin}]
    }
    set wire [$net getWire]
    if {$wire ne "NULL"} {
      incr detailed_nets
    }
  }
  # This build's Tcl SWIG binding returns an opaque uint64_t pointer for
  # dbWire::getLength(). Use the maintained native report instead.
  set detailed_length ""
  if {$detailed_nets>0} {
    set report [file join $::env(OUTPUT_DIR) detailed_wire_length.native.rpt]
    report_wire_length -net {*} -detailed_route -file $report
    set input [open $report r]
    set sum 0.0
    set reported 0
    while {[gets $input line]>=0} {
      if {[regexp {^drt: .+ ([0-9.eE+-]+) ([0-9]+)$} $line -> length vias]} {
        set sum [expr {$sum+double($length)}]
        incr reported
      }
    }
    close $input
    if {$reported>0} { set detailed_length $sum }
    puts $metrics "detailed_wire_reported_net_count\t$reported"
  } else { puts $metrics "detailed_wire_reported_net_count\t0" }
  puts $metrics "hpwl_missing_pin_locations\t$missing_pins"
  puts $metrics "projected_hpwl_um\t[expr {$missing_pins==0 ? double($hpwl)/$units : ""}]"
  puts $metrics "detailed_wire_net_count\t$detailed_nets"
  puts $metrics "detailed_wire_length_xy_um\t$detailed_length"
  puts $metrics "cross_tier_native_net_count\t$cross_tier"
}
