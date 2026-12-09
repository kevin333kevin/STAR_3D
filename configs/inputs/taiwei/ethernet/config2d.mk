# Portable design input; flow algorithms/settings remain native.
BENCHMARK_CASE_DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))

export DESIGN_NICKNAME = ls_opencores_ethernet
export DESIGN_NAME = eth_top
export PLATFORM    = nangate45

export VERILOG_FILES = $(BENCHMARK_CASE_DIR)/rtl/eth_clockgen.v $(BENCHMARK_CASE_DIR)/rtl/eth_cop.v $(BENCHMARK_CASE_DIR)/rtl/eth_crc.v $(BENCHMARK_CASE_DIR)/rtl/eth_defines.v $(BENCHMARK_CASE_DIR)/rtl/eth_fifo.v $(BENCHMARK_CASE_DIR)/rtl/eth_maccontrol.v $(BENCHMARK_CASE_DIR)/rtl/eth_macstatus.v $(BENCHMARK_CASE_DIR)/rtl/eth_miim.v $(BENCHMARK_CASE_DIR)/rtl/eth_outputcontrol.v $(BENCHMARK_CASE_DIR)/rtl/eth_random.v $(BENCHMARK_CASE_DIR)/rtl/eth_receivecontrol.v $(BENCHMARK_CASE_DIR)/rtl/eth_register.v $(BENCHMARK_CASE_DIR)/rtl/eth_registers.v $(BENCHMARK_CASE_DIR)/rtl/eth_rxaddrcheck.v $(BENCHMARK_CASE_DIR)/rtl/eth_rxcounters.v $(BENCHMARK_CASE_DIR)/rtl/eth_rxethmac.v $(BENCHMARK_CASE_DIR)/rtl/eth_rxstatem.v $(BENCHMARK_CASE_DIR)/rtl/eth_shiftreg.v $(BENCHMARK_CASE_DIR)/rtl/eth_spram_256x32.v $(BENCHMARK_CASE_DIR)/rtl/eth_top.v $(BENCHMARK_CASE_DIR)/rtl/eth_transmitcontrol.v $(BENCHMARK_CASE_DIR)/rtl/eth_txcounters.v $(BENCHMARK_CASE_DIR)/rtl/eth_txethmac.v $(BENCHMARK_CASE_DIR)/rtl/eth_txstatem.v $(BENCHMARK_CASE_DIR)/rtl/eth_wishbone.v $(BENCHMARK_CASE_DIR)/rtl/timescale.v $(BENCHMARK_CASE_DIR)/rtl/xilinx_dist_ram_16x32.v
export SDC_FILE = $(BENCHMARK_CASE_DIR)/constraint.sdc

export ABC_AREA      = 1
export CORE_MARGIN = 1
export ASPECT_RATIO = 1.0
export CORE_UTILIZATION ?= 60
export PLACE_DENSITY_LB_ADDON = 0.10
export TNS_END_PERCENT        = 100
export REMOVE_CELLS_FOR_EQY   = TAPCELL*
export GEN_EFF medium
export MAP_EFF high


export NUM_CORES   ?= 32
export VERILOG_INCLUDE_DIRS = $(BENCHMARK_CASE_DIR)/rtl

# Baseline geometry: native operation order; design-specific parameters.
override CORE_UTILIZATION := 65.00
export CORE_UTILIZATION
override CORE_MARGIN := 5
export CORE_MARGIN
override IO_PLACER_H := M3
override IO_PLACER_V := M2
export IO_PLACER_H IO_PLACER_V
