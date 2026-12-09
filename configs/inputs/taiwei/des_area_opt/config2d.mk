# LS20 v2 portable input. Original RTL and native operations.
BENCHMARK_CASE_DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))

# Portable design input; flow algorithms/settings remain native.

export DESIGN_NICKNAME = ls_opencores_des_area_opt
export DESIGN_NAME = des3
export PLATFORM = nangate45

export VERILOG_FILES = $(BENCHMARK_CASE_DIR)/rtl/crp.v $(BENCHMARK_CASE_DIR)/rtl/des.v $(BENCHMARK_CASE_DIR)/rtl/des3.v $(BENCHMARK_CASE_DIR)/rtl/key_sel.v $(BENCHMARK_CASE_DIR)/rtl/key_sel3.v $(BENCHMARK_CASE_DIR)/rtl/sbox1.v $(BENCHMARK_CASE_DIR)/rtl/sbox2.v $(BENCHMARK_CASE_DIR)/rtl/sbox3.v $(BENCHMARK_CASE_DIR)/rtl/sbox4.v $(BENCHMARK_CASE_DIR)/rtl/sbox5.v $(BENCHMARK_CASE_DIR)/rtl/sbox6.v $(BENCHMARK_CASE_DIR)/rtl/sbox7.v $(BENCHMARK_CASE_DIR)/rtl/sbox8.v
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
