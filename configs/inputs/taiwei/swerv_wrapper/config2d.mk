# Portable design input; flow algorithms/settings remain native.
BENCHMARK_CASE_DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))

export DESIGN_NAME = swerv_wrapper
export PLATFORM    = nangate45

export VERILOG_FILES = $(BENCHMARK_CASE_DIR)/rtl/swerv/swerv_wrapper.sv2v.v $(BENCHMARK_CASE_DIR)/macros.v
export SDC_FILE = $(BENCHMARK_CASE_DIR)/constraint.sdc
# This design already defines OPENROAD_CLKGATE in macros.v.
# Skip the platform clock-gate stub to avoid Yosys redefinition.
override export CLKGATE_MAP_FILE :=

export ADDITIONAL_LEFS = $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_1024x32.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_128x116.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_128x256.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_128x32.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_2048x39.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_256x16.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_256x32.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_256x34.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_256x48.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_256x95.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_256x96.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_32x32.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_32x64.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_512x64.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_64x124.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_64x15.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_64x21.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_64x32.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_64x62.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_64x64.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_64x7.lef $(BENCHMARK_CASE_DIR)/macros/bootstrap/lef/fakeram/fakeram45_64x96.lef
export ADDITIONAL_LIBS = $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_1024x32.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_128x116.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_128x256.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_128x32.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_2048x39.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_256x16.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_256x32.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_256x34.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_256x48.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_256x95.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_256x96.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_32x32.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_32x64.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_512x64.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_64x124.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_64x15.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_64x21.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_64x32.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_64x62.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_64x64.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_64x7.lib $(BENCHMARK_CASE_DIR)/macros/bootstrap/lib/fakeram/fakeram45_64x96.lib

export CORE_MARGIN = 2
export ASPECT_RATIO = 1.0
export CORE_UTILIZATION ?= 60

export PLACE_DENSITY_LB_ADDON = 0.08
export TNS_END_PERCENT        = 100

export GEN_EFF medium
export MAP_EFF high
export SWAP_ARITH_OPERATORS = 1

export NUM_CORES   ?= 32

# Baseline geometry: native operation order; design-specific parameters.
override CORE_UTILIZATION := 65.00
export CORE_UTILIZATION
override CORE_MARGIN := 70
export CORE_MARGIN
override IO_PLACER_H := M3
override IO_PLACER_V := M2
export IO_PLACER_H IO_PLACER_V
