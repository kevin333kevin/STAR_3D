# Portable design input; flow algorithms/settings remain native.
BENCHMARK_CASE_DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))

export DESIGN_NICKNAME = ls_nvdla_cacc
export DESIGN_NAME = NV_NVDLA_cacc
export PLATFORM    = nangate45

export VERILOG_FILES = $(BENCHMARK_CASE_DIR)/rtl/CKLNQD12.v $(BENCHMARK_CASE_DIR)/rtl/NV_CLK_gate_power.v $(BENCHMARK_CASE_DIR)/rtl/NV_DW_lsd.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_CACC_CALC_fp_48b.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_CACC_CALC_int16.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_CACC_CALC_int8.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_CACC_assembly_buffer.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_CACC_assembly_ctrl.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_CACC_calculator.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_CACC_delivery_buffer.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_CACC_delivery_ctrl.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_CACC_dual_reg.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_CACC_regfile.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_CACC_single_reg.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_CACC_slcg.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_cacc.v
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
override CORE_MARGIN := 35
export CORE_MARGIN
override IO_PLACER_H := M3
override IO_PLACER_V := M2
export IO_PLACER_H IO_PLACER_V
