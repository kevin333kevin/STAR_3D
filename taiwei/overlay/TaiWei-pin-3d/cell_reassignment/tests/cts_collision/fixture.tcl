# Native homogeneous TaiWei owner-view CTS fixture. No GRT or DRT is called.
set dir $::env(FIXTURE_HOME)
set platform $::env(TARGET_PLATFORM)
source [file join $dir fixture_config.tcl]

foreach lef [list \
    [file join $platform lef NangateOpenCellLibrary.tech21.lef] \
    [file join $platform lef_bottom NangateOpenCellLibrary.macro.mod.bottom.lef] \
    [file join $platform lef_upper NangateOpenCellLibrary.macro.mod.upper.cover.lef]] {
  read_lef $lef
}
foreach lib [list \
    [file join $platform lib_bottom NangateOpenCellLibrary_typical.bottom.lib] \
    [file join $platform lib_upper NangateOpenCellLibrary_typical.upper.lib]] {
  read_liberty $lib
}
read_verilog [file join $dir fixture.v]
link_design cts_collision
read_sdc [file join $dir fixture.sdc]
initialize_floorplan \
    -die_area [list 0 0 $fixture_width $fixture_height] \
    -core_area [list 0 0 $fixture_width $fixture_height] \
    -site FreePDK45_38x28_10R_NP_162NW_34O
source [file join $platform setRC.tech21.tcl]
set block [ord::get_db_block]
set dbu [$block getDbUnitsPerMicron]
dict for {name pose} $fixture_poses {
  lassign $pose x_um y_um orient tier
  set inst [$block findInst $name]
  if {$inst eq "NULL"} { error "missing original fixture inst $name" }
  $inst setOrient $orient
  $inst setLocation [expr {int(round($x_um*$dbu))}] [expr {int(round($y_um*$dbu))}]
  $inst setPlacementStatus [expr {$tier eq "upper" ? "FIRM" : "PLACED"}]
}

# Give the real clock port a physical pin. Non-clock outputs do not need IO
# placement for this isolated clock-tree identity test.
set clk_port [$block findBTerm clk]
set clk_pin [odb::dbBPin_create $clk_port]
$clk_pin setPlacementStatus PLACED
set layer [[[ord::get_db] getTech] findLayer M5]
odb::dbBox_create $clk_pin $layer 0 0 [expr {int(0.4*$dbu)}] [expr {int(0.4*$dbu)}]

proc pin_net_name {inst pin_name} {
  set term [$inst findITerm $pin_name]
  if {$term eq "NULL"} { error "missing actual pin [$inst getName]/$pin_name" }
  set net [$term getNet]
  if {$net eq "NULL"} { return "" }
  return [$net getName]
}

proc ck_xy {inst} {
  set term [$inst findITerm CK]
  set result [$term getAvgXY]
  if {[llength $result] == 3} {
    if {![lindex $result 0]} { error "CK physical coordinate missing" }
    return [lrange $result 1 2]
  }
  if {[llength $result] == 2} { return $result }
  error "unexpected native getAvgXY result: $result"
}

proc write_inventory {path poses slacks} {
  set block [ord::get_db_block]
  set f [open $path {WRONLY CREAT EXCL}]
  puts $f "instance\tmaster\tmaster_class\tx_dbu\ty_dbu\torient\tstatus\tck_x_dbu\tck_y_dbu\tck_net\td_net\trn_net\tsetup_slack_ns"
  dict for {name pose} $poses {
    set inst [$block findInst $name]
    if {$inst eq "NULL"} { error "original instance identity lost: $name" }
    lassign [$inst getLocation] x y
    lassign [ck_xy $inst] ck_x ck_y
    set master [$inst getMaster]
    set slack ""
    if {[dict exists $slacks $name/D]} { set slack [dict get $slacks $name/D] }
    puts $f [join [list $name [$master getName] [$master getType] $x $y \
        [$inst getOrient] [$inst getPlacementStatus] $ck_x $ck_y \
        [pin_net_name $inst CK] [pin_net_name $inst D] [pin_net_name $inst RN] $slack] "\t"]
  }
  close $f
}

write_inventory [file join $dir before.tsv] $fixture_poses [dict create]
write_db [file join $dir before.odb]
puts "CTS_COLLISION_FIXTURE count=$fixture_count args=$fixture_cts_args"
if {[info exists fixture_debug_clustering] && $fixture_debug_clustering} {
  set_debug_level CTS clustering 2
}
clock_tree_synthesis {*}$fixture_cts_args
write_inventory [file join $dir after_cts.tsv] $fixture_poses [dict create]
write_db [file join $dir after_cts.odb]
puts "CTS_COLLISION_CTS_COMPLETE sinks=$fixture_count"
set_propagated_clock [all_clocks]
estimate_parasitics -placement
check_setup -verbose > [file join $dir check_setup.rpt]

set slacks [dict create]
set paths [find_timing_paths -path_delay max -group_count [expr {4*$fixture_count}] -endpoint_count 1]
foreach path $paths {
  set endpoint [get_full_name [[$path vertex] pin]]
  dict set slacks $endpoint [sta::time_sta_ui [$path slack]]
}
write_inventory [file join $dir after.tsv] $fixture_poses $slacks
set facts [open [file join $dir facts.tsv] {WRONLY CREAT EXCL}]
set leaf1 0
set leaf2 0
foreach inst [$block getInsts] {
  if {[string match "clkbuf_leaf_*" [$inst getName]]} { incr leaf1 }
  if {[string match "clkbuf_leaf2_*" [$inst getName]]} { incr leaf2 }
}
puts $facts "leaf1_buffer_count\t$leaf1"
puts $facts "leaf2_buffer_count\t$leaf2"
puts $facts "constrained_path_ends\t[llength $paths]"
close $facts
write_db [file join $dir after.odb]
write_def [file join $dir after.def]
write_sdc -no_timestamp [file join $dir after.sdc]
report_units
puts "CTS_COLLISION_NATIVE_COMPLETE sinks=$fixture_count leaf1=$leaf1 leaf2=$leaf2"
