# anonymous_fix: standalone academic benchmark constraints, authored by us.
# NOT an original Open3DBench/vendor specification. Time unit: ns.
# Core: original 2 ns / 0.4 ns I/O delays preserved.
# JTAG: synthetic 100 ns, 50% duty cycle, phase aligned with core.
# Both clocks are intentionally timing-related in this benchmark (ratio 50).
# No asynchronous clock groups, false paths, multicycles or case analysis.
# This is NOT an asynchronous JTAG/CDC signoff model.

current_design swerv_wrapper

foreach port_name {clk jtag_tck jtag_tms jtag_tdi jtag_trst_n jtag_tdo} {
  if {[llength [get_ports -quiet [list $port_name]]] != 1} {
    error "anonymous_fix: required port $port_name missing or ambiguous"
  }
}
create_clock -name core_clock -period 2.0 -waveform {0.0 1.0} [get_ports clk]
create_clock -name jtag_clock -period 100.0 -waveform {0.0 50.0} [get_ports jtag_tck]

# Classify exact JTAG interface inputs, including the 31-bit JTAG ID.
set anonymous_core_inputs {}
set anonymous_jtag_inputs {}
set anonymous_jtag_id_count 0
foreach port [all_inputs -no_clocks] {
  set port_name [get_full_name $port]
  if {$port_name in {jtag_tms jtag_tdi jtag_trst_n} ||
      [regexp {^jtag_id\[[0-9]+\]$} $port_name]} {
    lappend anonymous_jtag_inputs $port
    if {[regexp {^jtag_id\[[0-9]+\]$} $port_name]} { incr anonymous_jtag_id_count }
  } else {
    lappend anonymous_core_inputs $port
  }
}
if {$anonymous_jtag_id_count != 31} {
  error "anonymous_fix: expected 31 jtag_id inputs, got $anonymous_jtag_id_count"
}
set anonymous_core_outputs {}
foreach port [all_outputs] {
  if {[get_full_name $port] ne "jtag_tdo"} { lappend anonymous_core_outputs $port }
}
# Original core I/O policy: 20% of 2 ns for both min and max.
set_input_delay -clock core_clock -min 0.4 $anonymous_core_inputs
set_input_delay -clock core_clock -max 0.4 $anonymous_core_inputs
set_output_delay -clock core_clock -min 0.4 $anonymous_core_outputs
set_output_delay -clock core_clock -max 0.4 $anonymous_core_outputs
# Authored external JTAG budget: earliest 0, latest 20% of 100 ns.
# No case-analysis exemption for JTAG ID or resets.
set_input_delay -clock jtag_clock -min 0.0 $anonymous_jtag_inputs
set_input_delay -clock jtag_clock -max 20.0 $anonymous_jtag_inputs
set_output_delay -clock jtag_clock -min 0.0 [get_ports jtag_tdo]
set_output_delay -clock jtag_clock -max 20.0 [get_ports jtag_tdo]
