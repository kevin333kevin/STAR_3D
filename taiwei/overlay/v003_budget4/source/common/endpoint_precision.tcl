# Search.i endpoint_slack returns float UI units; Util.i time_sta_ui returns
# double UI units. Compare the representations at the native API precision.
proc target_endpoint_slack_matches {native_ui path_ui} {
  foreach value [list $native_ui $path_ui] {
    if {![string is double -strict $value] || abs($value) >= 1e20} {
      return 0
    }
  }
  if {abs($native_ui - $path_ui) <= 1e-6} { return 1 }
  binary scan [binary format f $path_ui] f path_at_native_precision
  return [expr {$native_ui == $path_at_native_precision}]
}
