# Experiment baseline: physical period 1 ns; I/O delay 0.2 ns.
# Numeric time unit: ns.
current_design des3
create_clock -name clk -period 1 [get_ports clk]
set_input_delay 0.2 -clock clk [all_inputs -no_clocks]
set_output_delay 0.2 -clock clk [all_outputs]
