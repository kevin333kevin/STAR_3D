# LS20 v2 experimental baseline; time unit ns.
# Independent external clock domains; reset/mode are not false-pathed.
current_design mc_top
if {[llength [get_ports -quiet {clk_i}]] != 1} {error "Missing clock port clk_i"}
create_clock -name clk_i -period 1 [get_ports {clk_i}]
if {[llength [get_ports -quiet {mc_clk_i}]] != 1} {error "Missing clock port mc_clk_i"}
create_clock -name mc_clk_i -period 1 [get_ports {mc_clk_i}]
set_clock_groups -asynchronous -group [get_clocks {clk_i}] -group [get_clocks {mc_clk_i}]
set ls20_primary {clk_i}
set ls20_secondary {mc_clk_i}
set ls20_secondary_patterns {mc_*}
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
