# Backward-compatible entry point for the old HPWL target.
#
# The former script stopped after loading the DEF and never emitted a metric.
# Keep the Make target stable while delegating to the complete logical-net
# report used by the LoL baseline/refined flow.
source [file join [file dirname [info script]] report_lol_metrics.tcl]
