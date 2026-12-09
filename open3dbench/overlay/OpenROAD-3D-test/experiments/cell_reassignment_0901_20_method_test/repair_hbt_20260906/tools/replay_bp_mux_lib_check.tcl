# Read-only evidence for the INV_upper coverage gap found by the strict miter.
set platform $::env(BP_TREE)/flow/platforms/nangate45_3D
read_liberty $platform/lib_bottom/NangateOpenCellLibrary_typical.bottom.lib
if {$::env(BP_LIB_MODE) eq "complete"} {
  read_liberty "$platform/lib_upper/NangateOpenCellLibrary_typical.upper copy.lib"
} else {
  read_liberty $platform/lib_upper/NangateOpenCellLibrary_typical.upper.lib
}
read_db $::env(BP_INPUT)
foreach name {INV_X1_upper INV_X2_upper INV_X4_upper INV_X8_upper INV_X16_upper INV_X32_upper} {
  set cells [get_lib_cells -quiet */$name]
  puts "BP_LIB_COVERAGE $::env(BP_LIB_MODE) $name [llength $cells]"
}
set counts {}
set missing {}
foreach inst [[ord::get_db_block] getInsts] {
  set master [[$inst getMaster] getName]
  if {![string match INV_*_upper $master]} {continue}
  dict incr counts $master
  set cell [get_cells [$inst getName]]
  if {[$cell liberty_cell] eq "NULL"} {dict incr missing $master}
}
puts "BP_LIB_INSTANCES $counts"
puts "BP_LIB_MISSING_LINKS $missing"
