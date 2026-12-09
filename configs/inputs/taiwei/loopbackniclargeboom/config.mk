# LS20 v2 portable input. Original RTL and native operations.
BENCHMARK_CASE_DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))

# Portable design input; flow algorithms/settings remain native.

export DESIGN_NICKNAME = ls_chipyard_bit_loopbackniclargeboom_rtlil
export DESIGN_NAME = LoopBranchPredictorBank
export PLATFORM = nangate45_3D

export PLACE_DENSITY_LB_ADDON = 0.10
export TNS_END_PERCENT        = 100
export SKIP_GATE_CLONING   = 0
export CORE_MARGIN = 1
export CORE_ASPECT_RATIO = 1.0
export CORE_UTILIZATION ?= 60
export PLACE_DENSITY_LB_ADDON = 0.10
export SKIP_INCREMENTAL_REPAIR = 1
export GLOBAL_ROUTE_ARGS = -verbose -congestion_iterations 30
export DETAILED_ROUTE_END_ITERATION = 20

export NUM_CORES   ?= 32

export SC_LEF_UPPER_COVER ?=  $(PLATFORM_DIR)/lef_bottom/NangateOpenCellLibrary.macro.mod.bottom.lef  $(PLATFORM_DIR)/lef_upper/NangateOpenCellLibrary.macro.mod.upper.cover.lef 
export SC_LEF_BOTTOM_COVER ?=  $(PLATFORM_DIR)/lef_bottom/NangateOpenCellLibrary.macro.mod.bottom.cover.lef  $(PLATFORM_DIR)/lef_upper/NangateOpenCellLibrary.macro.mod.upper.lef 
export MACRO_PLACE_HALO_UPPER ?= 5 5
export MACRO_PLACE_HALO_BOTTOM ?= 5 5
export SDC_FILE = $(BENCHMARK_CASE_DIR)/constraint.sdc

# Frozen initial input geometry; measured utilization is reported separately.
override CORE_UTILIZATION := 60
export CORE_UTILIZATION
override CORE_MARGIN := 20
export CORE_MARGIN
override IO_PLACER_H := M3
override IO_PLACER_V := M2
export IO_PLACER_H IO_PLACER_V
