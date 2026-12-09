# Fresh process placement-RC screening after physical legalization/rollback.
set legal_script_dir $::env(LEGAL_SCRIPT_DIR)
source $legal_script_dir/repair_common.tcl
source $legal_script_dir/backend/fresh_liberty_coverage.tcl
legal_load
fresh_check_liberty $::env(LEGAL_REPORT_DIR)/liberty
foreach inst [[ord::get_db_block] getInsts] {
  set master [$inst getMaster]
  if {[fresh_liberty_exemption $master] eq "" && ![legal_model_covers $master]} {
    error "Missing physical signal pin Liberty coverage: [$inst getName]"
  }
}
estimate_parasitics -placement
legal_metrics $::env(LEGAL_REPORT_DIR)/metrics
sta::write_units_json $::env(LEGAL_REPORT_DIR)/units.json
report_checks -path_delay max -group_count 5 -digits 8 \
  -fields {slew cap input nets fanout} -format full_clock_expanded > $::env(LEGAL_REPORT_DIR)/setup_paths.rpt
report_checks -path_delay min -group_count 5 -digits 8 \
  -fields {slew cap input nets fanout} -format full_clock_expanded > $::env(LEGAL_REPORT_DIR)/hold_paths.rpt
report_checks -unconstrained -group_count 5 -digits 8 > $::env(LEGAL_REPORT_DIR)/unconstrained_paths.rpt
report_parasitic_annotation -report_unannotated > $::env(LEGAL_REPORT_DIR)/parasitic_annotation.rpt
puts "LEGAL_PLACEMENT_STA_COMPLETE"
