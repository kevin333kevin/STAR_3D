# Independently constructed database using the actual captured TaiWei libraries.
set dir $::env(TARGET_FIXTURE_HOME)
source [file join $dir fixture_config.tcl]
foreach lef $::env(LEF_FILES) { read_lef $lef }
foreach library $::env(LIB_FILES) { read_liberty $library }
read_verilog [file join $dir fixture.v]
link_design target_native_fixture
read_sdc [file join $dir fixture.sdc]
initialize_floorplan -die_area [list 0 0 $fixture_width $fixture_height] \
    -core_area [list 0 0 $fixture_width $fixture_height] -site $::env(PLACE_SITE)
source $::env(SET_RC_TCL)
source $::env(OPENROAD_SCRIPTS_DIR)/placement_utils.tcl
source [file join $::env(FLOW_HOME) cell_reassignment common inventory.tcl]
source [file join $::env(TARGET_HARNESS_HOME) state.tcl]
set block [ord::get_db_block]
set dbu [$block getDbUnitsPerMicron]
set rows {}
foreach row [$block getRows] { lappend rows [list [[$row getBBox] yMin] $row] }
set rows [lsort -integer -index 0 $rows]
foreach record $fixture_poses {
  lassign $record name_hex x_um row_index status protected
  set name [encoding convertfrom utf-8 [binary decode hex $name_hex]]
  set inst [$block findInst $name]
  if {$inst eq "NULL"} { error "native fixture original instance missing: $name" }
  set row [lindex [lindex $rows $row_index] 1]
  if {$row eq ""} { error "native fixture row missing: $row_index" }
  $inst setOrient [$row getOrient]
  $inst setLocation [expr {int(round($x_um*$dbu))}] [[$row getBBox] yMin]
  $inst setPlacementStatus $status
  odb::dbStringProperty_create $inst fixture_string "native:bidirectional;$name"
  odb::dbIntProperty_create $inst fixture_integer 37
  odb::dbBoolProperty_create $inst fixture_boolean true
  odb::dbDoubleProperty_create $inst fixture_double 1.125
  foreach term [$inst getITerms] {
    odb::dbStringProperty_create $term fixture_pin "edge:[[$term getMTerm] getName]"
  }
}
set power [odb::dbNet_create $block VDD]
$power setSigType POWER
set ground [odb::dbNet_create $block VSS]
$ground setSigType GROUND
foreach inst [$block getInsts] {
  foreach term [$inst getITerms] {
    if {[$term getSigType] eq "POWER"} { $term connect $power }
    if {[$term getSigType] eq "GROUND"} { $term connect $ground }
  }
}
# Protection applies after constructing the input graph; OpenDB correctly
# rejects PG connections if dont_touch is set before fixture initialization.
foreach record $fixture_poses {
  lassign $record name_hex x_um row_index status protected
  if {$protected} {
    set name [encoding convertfrom utf-8 [binary decode hex $name_hex]]
    [$block findInst $name] setDoNotTouch true
  }
}
foreach net [$block getNets] { odb::dbStringProperty_create $net fixture_net "net:[$net getName]" }
set layer [[[ord::get_db] getTech] findLayer M5]
set pin_index 0
foreach term [$block getBTerms] {
  odb::dbStringProperty_create $term fixture_port "port:[$term getName]"
  set pin [odb::dbBPin_create $term]
  $pin setPlacementStatus PLACED
  set x [expr {int(round((0.19+0.19*$pin_index)*$dbu))}]
  odb::dbBox_create $pin $layer $x 0 [expr {$x+int(0.1*$dbu)}] [expr {int(0.1*$dbu)}]
  incr pin_index
}
set split_check [open [file join $dir fixture_split_audit.list] {WRONLY CREAT EXCL}]
foreach record [pin3d_read_split_manifest [file join $dir split_manifest.list]] {
  set status [_pin3d_validate_split_entry $record]
  puts $split_check [list [dict get $record split_inst] $status]
  if {[dict get $status status] ne "valid"} { error "Fixture's live split branch is not strictly valid: $status" }
}
close $split_check
dump_target_inventory [file join $dir inventory.log]
native_fixture_state [file join $dir state.tsv]
write_db [file join $dir B.odb]
write_def [file join $dir B.def]
write_verilog [file join $dir B.v]
write_sdc -no_timestamp [file join $dir approved.sdc]
puts "TARGET_NATIVE_FIXTURE_COMPLETE instances=[llength [$block getInsts]] rows=[llength $rows]"
exit
