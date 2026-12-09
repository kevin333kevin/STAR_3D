# Test-only: output is always a new fixture path chosen by the caller.
if {[file exists $::env(FIXTURE_OUTPUT)]} {error "Refusing to overwrite fixture"}
read_db $::env(FIXTURE_INPUT)
foreach inst [[ord::get_db_block] getInsts] {
  if {[[$inst getMaster] getName] in {HBT_BOTIN HBT_TOPIN}} {
    $inst setDoNotTouch true
    $inst setPlacementStatus LOCKED
  }
}
write_db $::env(FIXTURE_OUTPUT)
