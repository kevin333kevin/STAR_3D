source $::env(OPENROAD_SCRIPTS_DIR)/load.tcl
source $::env(OPENROAD_SCRIPTS_DIR)/placement_utils.tcl
load_design $::env(TARGET_DB) $::env(TARGET_SDC) "V180 legal geometry commit"
source [file join $::env(FLOW_HOME) cell_reassignment common inventory.tcl]
source [file join $::env(FLOW_HOME) cell_reassignment common protection.tcl]
set sta_instances [target_native_instance_map]
set explicit_protected [target_explicit_protected]
set poses [open $::env(TARGET_POSES) r]
while {[gets $poses line]>=0} {
  lassign [split $line "\t"] name_hex x y orient
  set name [encoding convertfrom utf-8 [binary decode hex $name_hex]]
  set inst [[ord::get_db_block] findInst $name]
  if {$inst eq "NULL" || [$inst isDoNotTouch] || [$inst getPlacementStatus] in {FIRM LOCKED COVER} || [_or_is_split_buffer_name $name]} { error "protected/missing geometry target: $name" }
  target_guard $inst $sta_instances $explicit_protected
  $inst setOrient $orient
  $inst setLocation $x $y
  $inst setPlacementStatus PLACED
}
close $poses
# Use the same native validator before/after; expose inherited stale records.
source [file join $::env(FLOW_HOME) cell_reassignment common split_audit.tcl]
set observed_split [target_split_snapshot $::env(TARGET_SPLIT_MANIFEST)]
target_split_write $::env(TARGET_SPLIT_AUDIT) $observed_split
if {[info exists ::env(TARGET_BASELINE_SPLIT_AUDIT)]} {
  set fh [open $::env(TARGET_BASELINE_SPLIT_AUDIT) r]
  set baseline_split [read $fh]
  close $fh
  puts "TARGET_SPLIT_NONREGRESSION [target_split_compare $baseline_split $observed_split]"
} else {
  dict for {name record} [dict get $observed_split records] {
    if {[dict get $record validation status] eq "violated"} { error "split branch ownership violated: $name [dict get $record validation]" }
  }
}
dump_target_inventory $::env(TARGET_INVENTORY)
write_db $::env(TARGET_OUTPUT_DB)
write_def $::env(TARGET_OUTPUT_DEF)
write_verilog $::env(TARGET_OUTPUT_VERILOG)
puts "TARGET_GEOMETRY_TRANSACTION_COMPLETE"
exit
