# LS20 v2 experimental baseline; time unit ns.
# Independent external clock domains; reset/mode are not false-pathed.
current_design vga_enh_top
if {[llength [get_ports -quiet {wb_clk_i}]] != 1} {error "Missing clock port wb_clk_i"}
create_clock -name wb_clk_i -period 1 [get_ports {wb_clk_i}]
if {[llength [get_ports -quiet {clk_p_i}]] != 1} {error "Missing clock port clk_p_i"}
create_clock -name clk_p_i -period 1 [get_ports {clk_p_i}]
set_clock_groups -asynchronous -group [get_clocks {wb_clk_i}] -group [get_clocks {clk_p_i}]
set ls20_primary {wb_clk_i}
set ls20_secondary {clk_p_i}
set ls20_secondary_patterns {*_pad_o* dvi_* clk_p_o}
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
