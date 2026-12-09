# The production transaction is unaltered. On an intentional error retain only
# this process's isolated partial state, never overwrite the immutable input B.
if {[catch {source [file join $::env(FLOW_HOME) cell_reassignment common apply.tcl]} message options]} {
  puts stderr "TARGET_NATIVE_EXPECTED_OR_UNEXPECTED_ERROR: $message"
  puts stderr [dict get $options -errorinfo]
  source [file join $::env(TARGET_HARNESS_HOME) state.tcl]
  dump_target_inventory $::env(TARGET_FAILURE_INVENTORY)
  native_fixture_state $::env(TARGET_FAILURE_STATE)
  write_db $::env(TARGET_FAILURE_DB)
  puts "TARGET_NATIVE_ISOLATED_FAILURE_STATE_SAVED"
  exit 1
}
