# Independent from repair: fresh global route and native global-route RC only.
source $::env(SCRIPTS_DIR)/global_route.tcl
fresh_record_environment grt_screen
fresh_check_liberty "$::env(FRESH_ARTIFACT_DIR)/grt_screen.liberty"
fresh_timing_policy
estimate_parasitics -global_routing
source $::env(SCRIPTS_DIR)/fresh_reports.tcl
puts "FRESH_GRT_SCREEN_COMPLETE"
