# Native TaiWei recipe; migrated RTL/model identity is explicit.
export DESIGN_HOME = $(STAR3D_WORKSPACE)/TaiWei/TaiWei-pin-3d/designs
include $(STAR3D_WORKSPACE)/TaiWei/open3dbench_lol_budget4_R0001/inputs_native_20261102/ariane133/native.config2d.mk
export DESIGN_NAME = ariane
export DESIGN_NICKNAME = ariane133
export VERILOG_FILES = $(STAR3D_DATA_ROOT)/taiwei/ariane133/inputs/rtl/external/ariane133/ariane.sv2v.v $(STAR3D_DATA_ROOT)/taiwei/ariane133/inputs/rtl/external/ariane133/macros.v
export VERILOG_INCLUDE_DIRS = 
export VERILOG_DEFINES = 
export ADDITIONAL_LEFS = $(STAR3D_WORKSPACE)/TaiWei/TaiWei-pin-3d/platforms/nangate45/lef/fakeram/fakeram45_256x16.lef
export ADDITIONAL_LIBS = $(STAR3D_WORKSPACE)/TaiWei/TaiWei-pin-3d/platforms/nangate45/lib/fakeram/fakeram45_256x16.lib
export SDC_FILE = $(STAR3D_DATA_ROOT)/taiwei/ariane133/inputs/models/6bc1f8a041970bcb_original.sdc
# run_flow.py and the native fast_v5 rules select 8 threads and v180_B.
export CELL_REASSIGN_DRT_PROFILE = v180_B
