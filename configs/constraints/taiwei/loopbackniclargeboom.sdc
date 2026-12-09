# LS20 v2 experimental baseline; time unit ns.
# Independent external clock domains; reset/mode are not false-pathed.
current_design LoopBranchPredictorBank
if {[llength [get_ports -quiet {clock}]] != 1} {error "Missing clock port clock"}
create_clock -name clock -period 1 [get_ports {clock}]
set ls20_primary {clock}
set ls20_secondary {clock}
set ls20_secondary_patterns {}
foreach ls20_port [all_inputs -no_clocks] {
  set ls20_clock $ls20_primary
  foreach ls20_pattern $ls20_secondary_patterns {
    if {[string match $ls20_pattern [get_full_name $ls20_port]]} {set ls20_clock $ls20_secondary}
  }
  set_input_delay 0.2 -clock $ls20_clock $ls20_port
}
foreach ls20_port [all_outputs] {
  set ls20_clock $ls20_primary
  foreach ls20_pattern $ls20_secondary_patterns {
    if {[string match $ls20_pattern [get_full_name $ls20_port]]} {set ls20_clock $ls20_secondary}
  }
  set_output_delay 0.2 -clock $ls20_clock $ls20_port
}
