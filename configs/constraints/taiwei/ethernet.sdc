# Experiment baseline: physical period 1 ns; I/O delay 0.2 ns.
# Numeric time unit: ns.
current_design eth_top
create_clock -name wb_clk_i -period 1 [get_ports wb_clk_i]
create_clock -name mtx_clk_pad_i -period 1 [get_ports mtx_clk_pad_i]
create_clock -name mrx_clk_pad_i -period 1 [get_ports mrx_clk_pad_i]
set_clock_groups -asynchronous -group [get_clocks wb_clk_i] -group [get_clocks mtx_clk_pad_i] -group [get_clocks mrx_clk_pad_i]
set_input_delay 0.2 -clock wb_clk_i [all_inputs -no_clocks]
set_output_delay 0.2 -clock wb_clk_i [all_outputs]
set_input_delay 0.2 -clock mrx_clk_pad_i [get_ports {mrxd_pad_i* mrxdv_pad_i mrxerr_pad_i}]
set_output_delay 0.2 -clock mtx_clk_pad_i [get_ports {mtxd_pad_o* mtxen_pad_o mtxerr_pad_o}]
