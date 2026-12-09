# Check the ODB selected by the refine target after its explicit checkpoint
# rollback/copy step.  This runs in a fresh OpenROAD process because the 2021
# OpenROAD database cannot replace an already populated in-memory database.
source $::env(SCRIPTS_DIR)/load.tcl
set check_db 4_cts.odb
set check_sdc 4_cts.sdc
if {[info exists ::env(LOL_CHECK_DB)]} {
  set check_db $::env(LOL_CHECK_DB)
}
if {[info exists ::env(LOL_CHECK_SDC)]} {
  set check_sdc $::env(LOL_CHECK_SDC)
}
set report_file "$::env(REPORTS_DIR)/lol_3d_refine.check.json"
if {[info exists ::env(LOL_CHECK_REPORT)]} {
  set report_file $::env(LOL_CHECK_REPORT)
}
load_design $check_db $check_sdc \
  "Checking the selected post-refinement ODB."
check_placement_3d -report_file $report_file
write_def "$::env(RESULTS_DIR)/4_cts.def"
