# Test-only native linkage probe; does not write its input flow/ODB/SDC.
source $::env(SCRIPTS_DIR)/load.tcl
load_design fixed_iter1.odb 4_cts.sdc "Actual Liberty linkage regression"
source $::env(FRESH_LIBERTY_GATE_TCL)
fresh_check_liberty $::env(FRESH_COVERAGE_PREFIX)
