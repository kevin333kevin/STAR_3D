# LS20 v2 portable input. Original RTL and native operations.
BENCHMARK_CASE_DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))

# Portable design input; flow algorithms/settings remain native.

export DESIGN_NICKNAME = ls_opencores_mem_ctrl
export DESIGN_NAME = mc_top
export PLATFORM = nangate45

export VERILOG_FILES = $(BENCHMARK_CASE_DIR)/rtl/mc_adr_sel.v $(BENCHMARK_CASE_DIR)/rtl/mc_cs_rf.v $(BENCHMARK_CASE_DIR)/rtl/mc_defines.v $(BENCHMARK_CASE_DIR)/rtl/mc_dp.v $(BENCHMARK_CASE_DIR)/rtl/mc_incn_r.v $(BENCHMARK_CASE_DIR)/rtl/mc_mem_if.v $(BENCHMARK_CASE_DIR)/rtl/mc_obct.v $(BENCHMARK_CASE_DIR)/rtl/mc_obct_top.v $(BENCHMARK_CASE_DIR)/rtl/mc_rd_fifo.v $(BENCHMARK_CASE_DIR)/rtl/mc_refresh.v $(BENCHMARK_CASE_DIR)/rtl/mc_rf.v $(BENCHMARK_CASE_DIR)/rtl/mc_timing.v $(BENCHMARK_CASE_DIR)/rtl/mc_top.v $(BENCHMARK_CASE_DIR)/rtl/mc_wb_if.v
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
override CORE_MARGIN := 5
export CORE_MARGIN
override IO_PLACER_H := M3
override IO_PLACER_V := M2
export IO_PLACER_H IO_PLACER_V
