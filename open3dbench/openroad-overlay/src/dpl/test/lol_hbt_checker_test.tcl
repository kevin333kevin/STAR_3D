# End-to-end ODB checker regression.  Invoke with the newly built OpenROAD and
# LOL_HBT_TEST_OUTPUT_DIR; original databases/benchmarks are never opened.
set script_dir [file dirname [file normalize [info script]]]
if {![info exists ::env(LOL_HBT_TEST_OUTPUT_DIR)]} {
  error "set LOL_HBT_TEST_OUTPUT_DIR to a disposable test-output directory"
}
set out_dir [file normalize $::env(LOL_HBT_TEST_OUTPUT_DIR)]
file mkdir $out_dir
read_lef [file join $script_dir lol_hbt_geometry.lef]
read_def [file join $script_dir lol_hbt_geometry.def]

proc check_fields {label expected {spacing 1.0}} {
  set report [file join $::out_dir ${label}.json]
  check_placement_3d -report_file $report -hbt_spacing $spacing
  set stream [open $report r]
  set data [read $stream]
  close $stream
  foreach {field value} $expected {
    if {![regexp [format {"%s":\s*([0-9]+)} $field] $data -> actual]} {
      error "$label: missing JSON field $field"
    }
    if {$actual != $value} { error "$label: $field expected $value, got $actual" }
  }
}

set block [ord::get_db_block]
set moving [$block findInst HBT_B]
set original_status [$moving getPlacementStatus]
check_fields exact_spacing {
  hbt_coordinate_quantization_violations 0 hbt_overlap_violations 0
  hbt_terminal_spacing_violations 0 hbt_die_bounds_violations 0
  terminal_spacing_dbu 1000 coordinate_quantum_dbu 10
}
# The fixture starts with FIXED HBTs.  This test intentionally injects invalid
# geometry; explicitly open its one test mover, never the other fixed HBT.
$moving setPlacementStatus PLACED
$moving setLocation 1500 1500
check_fields diagonal_keepout {
  hbt_coordinate_quantization_violations 0 hbt_overlap_violations 0
  hbt_terminal_spacing_violations 1 hbt_grid_spacing_violations 1
}
check_fields explicit_half_micron {hbt_terminal_spacing_violations 0} 0.5
$moving setLocation 500 500
check_fields overlapping {
  hbt_overlap_violations 1 hbt_terminal_spacing_violations 1
  hbt_grid_spacing_violations 1
}
$moving setLocation 2001 0
check_fields quantization {
  hbt_coordinate_quantization_violations 1 hbt_terminal_spacing_violations 0
}
$moving setLocation 9500 0
check_fields die_bounds {
  hbt_die_bounds_violations 1 hbt_terminal_spacing_violations 0
}
$moving setLocation 2000 0
$moving setPlacementStatus $original_status
check_fields restored {
  hbt_grid_spacing_violations 0 hbt_die_bounds_violations 0
}
puts "PASS: ODB checker detects real edge spacing separately from overlap, quantization, and die bounds"
