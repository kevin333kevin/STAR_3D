# Experiment baseline: physical period 1 ns; I/O delay 0.2 ns.
# Numeric time unit: ns.
current_design NV_NVDLA_cacc
create_clock -name nvdla_core_clk -period 1 [get_ports nvdla_core_clk]
set_input_delay 0.2 -clock nvdla_core_clk [all_inputs -no_clocks]
set_output_delay 0.2 -clock nvdla_core_clk [all_outputs]
