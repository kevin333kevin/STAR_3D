# LS20 v2 portable input. Original RTL and native operations.
BENCHMARK_CASE_DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))

# Portable design input; flow algorithms/settings remain native.

export DESIGN_NICKNAME = ls_opencores_wb_conmax
export DESIGN_NAME = wb_conmax_top
export PLATFORM = nangate45

export VERILOG_FILES = $(BENCHMARK_CASE_DIR)/rtl/wb_conmax_arb.v $(BENCHMARK_CASE_DIR)/rtl/wb_conmax_defines.v $(BENCHMARK_CASE_DIR)/rtl/wb_conmax_master_if.v $(BENCHMARK_CASE_DIR)/rtl/wb_conmax_msel.v $(BENCHMARK_CASE_DIR)/rtl/wb_conmax_pri_dec.v $(BENCHMARK_CASE_DIR)/rtl/wb_conmax_pri_enc.v $(BENCHMARK_CASE_DIR)/rtl/wb_conmax_rf.v $(BENCHMARK_CASE_DIR)/rtl/wb_conmax_slave_if.v $(BENCHMARK_CASE_DIR)/rtl/wb_conmax_top.v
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
export SYNTH_MEMORY_MAX_BITS = 4096

# Frozen initial input geometry; measured utilization is reported separately.
override CORE_UTILIZATION := 60
export CORE_UTILIZATION
override CORE_MARGIN := 92
export CORE_MARGIN
override IO_PLACER_H := M3
override IO_PLACER_V := M2
export IO_PLACER_H IO_PLACER_V
