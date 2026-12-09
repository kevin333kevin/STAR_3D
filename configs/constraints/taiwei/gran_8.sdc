# Experiment baseline: physical period 1 ns; I/O delay 0.2 ns.
# Numeric time unit: ns.
current_design Graph2Fir
create_clock -name clock -period 1 [get_ports clock]
set_input_delay 0.2 -clock clock [all_inputs -no_clocks]
set_output_delay 0.2 -clock clock [all_outputs]
