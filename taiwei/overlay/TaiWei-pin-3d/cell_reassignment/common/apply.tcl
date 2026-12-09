# Isolated homogeneous transaction. The input checkpoint is never modified.
source $::env(OPENROAD_SCRIPTS_DIR)/load.tcl
source $::env(OPENROAD_SCRIPTS_DIR)/placement_utils.tcl
load_design $::env(TARGET_DB) $::env(TARGET_SDC) "V180 isolated verified master transaction"
source [file join $::env(FLOW_HOME) cell_reassignment common inventory.tcl]
source [file join $::env(FLOW_HOME) cell_reassignment common protection.tcl]
set sta_instances [target_native_instance_map]
set explicit_protected [target_explicit_protected]
set changes [open $::env(TARGET_CHANGES) r]
while {[gets $changes line]>=0} {
  if {$line eq ""} { continue }
  lassign [split $line "\t"] name_hex source_hex target_hex
  set name [encoding convertfrom utf-8 [binary decode hex $name_hex]]
  set source_name [encoding convertfrom utf-8 [binary decode hex $source_hex]]
  set target_name [encoding convertfrom utf-8 [binary decode hex $target_hex]]
  set inst [[ord::get_db_block] findInst $name]
  set target [[ord::get_db] findMaster $target_name]
  if {$inst eq "NULL" || $target eq "NULL" || [[$inst getMaster] getName] ne $source_name} { error "master transaction identity mismatch: $name" }
  target_guard $inst $sta_instances $explicit_protected
  set id [$inst getId]
  set properties [odb::dbProperty_writeProperties $inst]
  set pose [list [$inst getLocation] [$inst getOrient] [$inst getPlacementStatus]]
  set connections [dict create]
  foreach pin [$inst getITerms] {
    set net ""
    if {[$pin getNet] ne "NULL"} { set net [[$pin getNet] getName] }
    dict set connections [[$pin getMTerm] getName] [list [$pin getIoType] [$pin getSigType] $net]
  }
  if {![$inst swapMaster $target]} { error "native swapMaster failed: $name" }
  set observed [dict create]
  foreach pin [$inst getITerms] {
    set net ""
    if {[$pin getNet] ne "NULL"} { set net [[$pin getNet] getName] }
    dict set observed [[$pin getMTerm] getName] [list [$pin getIoType] [$pin getSigType] $net]
  }
  if {$connections ne $observed || $id!=[$inst getId] || $pose ne [list [$inst getLocation] [$inst getOrient] [$inst getPlacementStatus]] || $properties ne [odb::dbProperty_writeProperties $inst]} { error "native swap did not preserve pins/properties/pose: $name" }
  set model [[dict get $sta_instances $name] liberty_cell]
  if {$model eq "NULL" || [$model name] ne $target_name} { error "native target Liberty identity missing: $name" }
}
close $changes
dump_target_inventory $::env(TARGET_INVENTORY)
write_db $::env(TARGET_OUTPUT_DB)
puts "TARGET_ISOLATED_MASTER_TRANSACTION_COMPLETE"
exit
