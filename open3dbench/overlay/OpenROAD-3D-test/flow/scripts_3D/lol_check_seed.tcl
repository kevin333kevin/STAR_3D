# Read-only structural checker for the common LoL legal seed.
source $::env(SCRIPTS_DIR)/load.tcl
load_design lol_legal_seed.odb 1_synth.sdc \
  "Loading the common LoL legal seed for structural checking."
check_placement_3d -report_file "$::env(REPORTS_DIR)/lol_legal_seed.check.json"
