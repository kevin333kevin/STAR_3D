# LS20 v2 experimental baseline; time unit ns.
# Independent external clock domains; reset/mode are not false-pathed.
current_design NV_NVDLA_rubik
if {[llength [get_ports -quiet {nvdla_core_clk}]] != 1} {error "Missing clock port nvdla_core_clk"}
create_clock -name nvdla_core_clk -period 1 [get_ports {nvdla_core_clk}]
set ls20_primary {nvdla_core_clk}
set ls20_secondary {nvdla_core_clk}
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
