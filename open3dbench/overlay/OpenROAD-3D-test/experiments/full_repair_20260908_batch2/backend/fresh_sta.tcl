# A separate OpenROAD process, with no in-memory guide/placement parasitics.
source $::env(SCRIPTS_DIR)/fresh_route_contract.tcl
fresh_record_environment sta
source $::env(SCRIPTS_DIR)/load.tcl
load_design fixed_iter5.odb 4_cts.sdc "Fresh STA from extracted SPEF"
source $::env(SCRIPTS_DIR)/fresh_liberty_coverage.tcl
fresh_check_liberty "$::env(FRESH_ARTIFACT_DIR)/sta.liberty"
fresh_timing_policy
read_spef "$::env(FRESH_ARTIFACT_DIR)/fixed_iter5.spef"
source $::env(SCRIPTS_DIR)/fresh_reports.tcl
