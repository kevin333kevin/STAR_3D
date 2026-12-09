# LS20 v2 portable input. Original RTL and native operations.
BENCHMARK_CASE_DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))

# Portable design input; flow algorithms/settings remain native.

export DESIGN_NICKNAME = ls_nvdla_rubik
export DESIGN_NAME = NV_NVDLA_rubik
export PLATFORM = nangate45

export VERILOG_FILES = $(BENCHMARK_CASE_DIR)/rtl/CKLNQD12.v $(BENCHMARK_CASE_DIR)/rtl/NV_BLKBOX_SINK.v $(BENCHMARK_CASE_DIR)/rtl/NV_BLKBOX_SRC0.v $(BENCHMARK_CASE_DIR)/rtl/NV_CLK_gate_power.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_RUBIK_dma.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_RUBIK_dr2drc.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_RUBIK_dual_reg.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_RUBIK_fifo.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_RUBIK_intr.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_RUBIK_regfile.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_RUBIK_rf_core.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_RUBIK_rf_ctrl.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_RUBIK_rf_rcmd.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_RUBIK_rf_wcmd.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_RUBIK_seq_gen.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_RUBIK_single_reg.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_RUBIK_slcg.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_RUBIK_wr_req.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_RUBIK_wrdma_cmd.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_RUBIK_wrdma_data.v $(BENCHMARK_CASE_DIR)/rtl/NV_NVDLA_rubik.v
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
override CORE_MARGIN := 78
export CORE_MARGIN
override IO_PLACER_H := M3
override IO_PLACER_V := M2
export IO_PLACER_H IO_PLACER_V
