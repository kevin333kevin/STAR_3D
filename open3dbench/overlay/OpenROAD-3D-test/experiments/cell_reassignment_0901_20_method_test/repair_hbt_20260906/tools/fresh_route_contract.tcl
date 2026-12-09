# Shared by the isolated routing/extraction/STA scripts. No source-flow edits.
proc fresh_record_environment {stage} {
  set fh [open "$::env(FRESH_ARTIFACT_DIR)/${stage}.environment.tsv" {WRONLY CREAT EXCL}]
  foreach key {DESIGN_NAME DESIGN_NICKNAME PLATFORM FLOW_HOME PLATFORM_DIR
      SCRIPTS_DIR RESULTS_DIR NUM_CORES FRESH_NUM_THREADS OR_ARGS IDEAL_CLOCK GLOBAL_ROUTE_ARGS
      DETAILED_ROUTE_ARGS RCX_RULES RCX_RC_CORNER FASTROUTE_TCL MIN_ROUTING_LAYER
      MAX_ROUTING_LAYER VIA_IN_PIN_MIN_LAYER VIA_IN_PIN_MAX_LAYER
      DRT_CHECKPOINT_DIR DRT_CHECKPOINT_GATE} {
    if {[info exists ::env($key)]} { puts $fh "env\t$key\t$::env($key)" }
  }
  if {[info exists ::env(CORNERS)]} {
    foreach corner $::env(CORNERS) {
      set key "LIB_FILES_[string toupper $corner]"
      foreach lib $::env($key) { puts $fh "lib\t$corner\t[file normalize $lib]" }
    }
  } else {
    foreach lib $::env(LIB_FILES) { puts $fh "lib\tdefault\t[file normalize $lib]" }
  }
  foreach name {derate.tcl setRC.tcl fastroute.tcl make_tracks.tcl} {
    set path "$::env(PLATFORM_DIR)/$name"
    if {[file exists $path]} { puts $fh "source\t$name\t[file normalize $path]" }
  }
  puts $fh "actual\topenroad_threads\t[thread_count]"
  close $fh
  set expected_threads $::env(FRESH_NUM_THREADS)
  if {![string is integer -strict $expected_threads] || $expected_threads < 1
      || $::env(NUM_CORES) != $expected_threads || [thread_count] != $expected_threads} {
    error "Actual NUM_CORES/OpenROAD thread count differs from the requested $expected_threads"
  }
  foreach {key expected} {DRT_CHECKPOINT_GATE 0 MIN_ROUTING_LAYER metal2 MAX_ROUTING_LAYER metal20} {
    if {$::env($key) ne $expected} { error "Actual $key differs from the required $expected" }
  }
  foreach {option expected} {-droute_end_iter 1 -bottom_routing_layer metal2 -top_routing_layer metal20} {
    set index [lsearch -exact $::env(DETAILED_ROUTE_ARGS) $option]
    if {$index < 0 || [lindex $::env(DETAILED_ROUTE_ARGS) [expr {$index + 1}]] ne $expected} {
      error "Actual detailed-route option $option does not equal required $expected"
    }
  }
}

proc fresh_timing_policy {} {
  # All nine converted-input benchmark configs specify IDEAL_CLOCK=1.
  if {![info exists ::env(IDEAL_CLOCK)] || $::env(IDEAL_CLOCK) ne "1"} {
    error "This experiment requires the declared ideal-clock benchmark policy"
  }
  # In this OpenSTA version set_ideal_network is an ignored SDC placeholder.
  # Explicitly clear the clock propagation flag and verify the actual state.
  unset_propagated_clock [all_clocks]
  foreach clock [all_clocks] {
    if {[$clock is_propagated]} { error "Clock remains propagated under ideal-clock contract" }
  }
  set applied {}
  foreach name {rst_ni reset_i reset_l p_clk_async_reset_i} {
    set ports [get_ports -quiet $name]
    if {[llength $ports]} {
      set_false_path -through $ports
      lappend applied $name
    }
  }
  return $applied
}

proc fresh_wire_inventory {path} {
  set fh [open $path {WRONLY CREAT EXCL}]
  set block [ord::get_db_block]
  foreach net [$block getNets] {
    if {[$net getSigType] in {POWER GROUND}} { continue }
    set wire [$net getWire]
    set wired [expr {$wire ne "NULL"}]
    set terminals [expr {[llength [$net getITerms]] + [llength [$net getBTerms]]}]
    puts $fh "[binary encode hex [$net getName]]\t[$net getSigType]\t$terminals\t$wired"
  }
  close $fh
}
