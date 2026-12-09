# Pure Tcl argument-plumbing regression.  The production parser is sourced;
# C++ entry points are stubbed so no design, RC, or routing is required.
set script_dir [file dirname [file normalize [info script]]]
source [file join $script_dir ../../sta/tcl/Util.tcl]
namespace eval utl {
  proc error {module id message} { return -code error "$module $id: $message" }
}
namespace eval dpl {
  proc check_placement_3d_cmd {args} { set ::captured_check $args }
  proc detailed_placement_3d_cmd {args} { set ::captured_refine $args }
}
source [file join $script_dir ../src/Opendp.tcl]

check_placement_3d -report_file dummy.json
if {$captured_check ne {dummy.json 1.0}} { error "checker default spacing lost" }
check_placement_3d -report_file dummy.json -hbt_spacing 0.75
if {$captured_check ne {dummy.json 0.75}} { error "checker explicit spacing lost" }
check_placement_3d -report_file dummy.json -hbt_spacing 0
if {$captured_check ne {dummy.json 0}} { error "checker zero-spacing mode lost" }

set common {-bottom_suffix _bottom -upper_suffix _upper
            -hbt_masters {HBT_BOTIN HBT_TOPIN} -critical_paths 5
            -max_cluster_size 2 -batch_migration_percent 0.25
            -max_total_migration_percent 1.0 -max_displacement 50
            -thermal_grid {10 10} -weights {hbt 1} -report_file dummy.json}
detailed_placement_3d {*}$common
if {[lindex $captured_refine end] ne "1.0"} { error "refiner default spacing lost" }
detailed_placement_3d {*}$common -hbt_spacing 1.25
if {[lindex $captured_refine end] ne "1.25"} { error "refiner explicit spacing lost" }
foreach invalid {-1 Inf -Inf NaN bogus} {
  if {![catch {check_placement_3d -report_file dummy.json -hbt_spacing $invalid}]} {
    error "checker accepted invalid spacing $invalid"
  }
  if {![catch {detailed_placement_3d {*}$common -hbt_spacing $invalid}]} {
    error "refiner accepted invalid spacing $invalid"
  }
}
puts "PASS: HBT spacing option defaults, explicit values, zero, and invalid-value rejection"
