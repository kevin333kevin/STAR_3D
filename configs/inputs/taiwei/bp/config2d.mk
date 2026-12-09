# Native TaiWei recipe; migrated RTL/model identity is explicit.
export DESIGN_HOME = $(STAR3D_WORKSPACE)/TaiWei/TaiWei-pin-3d/designs
include $(STAR3D_WORKSPACE)/TaiWei/open3dbench_lol_budget4_R0001/inputs_native_20261102/bp/native.config2d.mk
export DESIGN_NAME = black_parrot
export DESIGN_NICKNAME = bp
export VERILOG_FILES = $(STAR3D_DATA_ROOT)/taiwei/bp/inputs/rtl/external/black_parrot/pickled.v $(STAR3D_DATA_ROOT)/taiwei/bp/inputs/rtl/external/black_parrot/macros.v
export VERILOG_INCLUDE_DIRS = 
export VERILOG_DEFINES = 
export ADDITIONAL_LEFS = $(STAR3D_WORKSPACE)/TaiWei/TaiWei-pin-3d/platforms/nangate45/lef/fakeram/fakeram45_256x95.lef $(STAR3D_WORKSPACE)/TaiWei/TaiWei-pin-3d/platforms/nangate45/lef/fakeram/fakeram45_512x64.lef $(STAR3D_WORKSPACE)/TaiWei/TaiWei-pin-3d/platforms/nangate45/lef/fakeram/fakeram45_64x15.lef $(STAR3D_WORKSPACE)/TaiWei/TaiWei-pin-3d/platforms/nangate45/lef/fakeram/fakeram45_64x7.lef $(STAR3D_WORKSPACE)/TaiWei/TaiWei-pin-3d/platforms/nangate45/lef/fakeram/fakeram45_64x96.lef
export ADDITIONAL_LIBS = $(STAR3D_WORKSPACE)/TaiWei/TaiWei-pin-3d/platforms/nangate45/lib/fakeram/fakeram45_256x95.lib $(STAR3D_WORKSPACE)/TaiWei/TaiWei-pin-3d/platforms/nangate45/lib/fakeram/fakeram45_512x64.lib $(STAR3D_WORKSPACE)/TaiWei/TaiWei-pin-3d/platforms/nangate45/lib/fakeram/fakeram45_64x15.lib $(STAR3D_WORKSPACE)/TaiWei/TaiWei-pin-3d/platforms/nangate45/lib/fakeram/fakeram45_64x7.lib $(STAR3D_WORKSPACE)/TaiWei/TaiWei-pin-3d/platforms/nangate45/lib/fakeram/fakeram45_64x96.lib
export SDC_FILE = $(STAR3D_DATA_ROOT)/taiwei/bp/inputs/models/7fa67f03c1ecc01f_original.sdc
# run_flow.py and the native fast_v5 rules select 8 threads and v180_B.
export CELL_REASSIGN_DRT_PROFILE = v180_B
