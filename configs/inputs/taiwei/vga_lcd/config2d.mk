# LS20 v2 portable input. Original RTL and native operations.
BENCHMARK_CASE_DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))

# Portable design input; flow algorithms/settings remain native.

export DESIGN_NICKNAME = ls_opencores_vga_lcd
export DESIGN_NAME = vga_enh_top
export PLATFORM = nangate45

export VERILOG_FILES = $(BENCHMARK_CASE_DIR)/rtl/generic_dpram.v $(BENCHMARK_CASE_DIR)/rtl/generic_spram.v $(BENCHMARK_CASE_DIR)/rtl/timescale.v $(BENCHMARK_CASE_DIR)/rtl/vga_clkgen.v $(BENCHMARK_CASE_DIR)/rtl/vga_colproc.v $(BENCHMARK_CASE_DIR)/rtl/vga_csm_pb.v $(BENCHMARK_CASE_DIR)/rtl/vga_cur_cregs.v $(BENCHMARK_CASE_DIR)/rtl/vga_curproc.v $(BENCHMARK_CASE_DIR)/rtl/vga_defines.v $(BENCHMARK_CASE_DIR)/rtl/vga_enh_top.v $(BENCHMARK_CASE_DIR)/rtl/vga_fifo.v $(BENCHMARK_CASE_DIR)/rtl/vga_fifo_dc.v $(BENCHMARK_CASE_DIR)/rtl/vga_pgen.v $(BENCHMARK_CASE_DIR)/rtl/vga_tgen.v $(BENCHMARK_CASE_DIR)/rtl/vga_vtim.v $(BENCHMARK_CASE_DIR)/rtl/vga_wb_master.v $(BENCHMARK_CASE_DIR)/rtl/vga_wb_slave.v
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
export SYNTH_MEMORY_MAX_BITS = 16384

# Frozen initial input geometry; measured utilization is reported separately.
override CORE_UTILIZATION := 60
export CORE_UTILIZATION
override CORE_MARGIN := 5
export CORE_MARGIN
override IO_PLACER_H := M3
override IO_PLACER_V := M2
export IO_PLACER_H IO_PLACER_V
