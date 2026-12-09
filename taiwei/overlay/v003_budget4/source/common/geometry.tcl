source $::env(OPENROAD_SCRIPTS_DIR)/load.tcl
source $::env(OPENROAD_SCRIPTS_DIR)/placement_utils.tcl
load_design $::env(TARGET_DB) $::env(TARGET_SDC) "V180 legal geometry commit"
source [file join [file dirname [info script]] inventory.tcl]
source [file join [file dirname [info script]] protection.tcl]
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
# Bind electrical references; report the native split strategy separately.
source [file join [file dirname [info script]] split_audit.tcl]
set observed_split [target_split_snapshot $::env(TARGET_SPLIT_MANIFEST)]
target_split_write $::env(TARGET_SPLIT_AUDIT) $observed_split
set approved_moves [dict create]
if {[info exists ::env(TARGET_APPROVED_CHANGES)]} {
  set approved_moves [target_split_approved_moves $::env(TARGET_APPROVED_CHANGES)]
}
if {[info exists ::env(TARGET_BASELINE_SPLIT_AUDIT)]} {
  set fh [open $::env(TARGET_BASELINE_SPLIT_AUDIT) r]
  set baseline_split [read $fh]
  close $fh
  set split_comparison [target_split_compare $baseline_split $observed_split $approved_moves]
} else {
  if {[dict size [dict get $observed_split records]]} {
    error "V180_taiwei_V003 requires a bound baseline split snapshot"
  }
  set split_comparison [target_split_compare $observed_split $observed_split $approved_moves]
}
puts "TARGET_SPLIT_PHYSICAL_ADMISSION $split_comparison"
if {[info exists ::env(TARGET_SPLIT_COMPARISON)]} {
  set output [open $::env(TARGET_SPLIT_COMPARISON) {WRONLY CREAT EXCL}]
  dict for {key value} $split_comparison { puts $output "$key\t$value" }
  close $output
}
dump_target_inventory $::env(TARGET_INVENTORY)
write_db $::env(TARGET_OUTPUT_DB)
write_def $::env(TARGET_OUTPUT_DEF)
write_verilog $::env(TARGET_OUTPUT_VERILOG)
puts "TARGET_GEOMETRY_TRANSACTION_COMPLETE"
exit
