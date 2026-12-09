# Native TaiWei recipe; migrated RTL/model identity is explicit.
export DESIGN_HOME = $(STAR3D_WORKSPACE)/TaiWei/TaiWei-pin-3d/designs
include $(STAR3D_WORKSPACE)/TaiWei/open3dbench_lol_budget4_R0001/inputs_native_20261102/dynamic_node/native.config.mk
export DESIGN_NAME = dynamic_node_top_wrap
export DESIGN_NICKNAME = dynamic_node
export VERILOG_FILES = $(STAR3D_DATA_ROOT)/taiwei/dynamic_node/inputs/rtl/external/dynamic_node/dynamic_node.pickle.v
export VERILOG_INCLUDE_DIRS = 
export VERILOG_DEFINES = 
export ADDITIONAL_LEFS = 
export ADDITIONAL_LIBS = 
export SC_LEF_UPPER_COVER = $(PLATFORM_DIR)/lef_bottom/NangateOpenCellLibrary.macro.mod.bottom.lef $(PLATFORM_DIR)/lef_upper/NangateOpenCellLibrary.macro.mod.upper.cover.lef
export SC_LEF_BOTTOM_COVER = $(PLATFORM_DIR)/lef_bottom/NangateOpenCellLibrary.macro.mod.bottom.cover.lef $(PLATFORM_DIR)/lef_upper/NangateOpenCellLibrary.macro.mod.upper.lef
export ADDITIONAL_LEFS_UPPER_COVER = 
export ADDITIONAL_LEFS_BOTTOM_COVER = 
export SDC_FILE = $(STAR3D_DATA_ROOT)/taiwei/dynamic_node/inputs/models/61b48f97cbe2c32c_original.sdc
# run_flow.py and the native fast_v5 rules select 8 threads and v180_B.
export CELL_REASSIGN_DRT_PROFILE = v180_B
