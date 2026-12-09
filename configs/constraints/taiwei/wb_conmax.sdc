# LS20 v2 experimental baseline; time unit ns.
# Independent external clock domains; reset/mode are not false-pathed.
current_design wb_conmax_top
if {[llength [get_ports -quiet {clk_i}]] != 1} {error "Missing clock port clk_i"}
create_clock -name clk_i -period 1 [get_ports {clk_i}]
set ls20_primary {clk_i}
set ls20_secondary {clk_i}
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
