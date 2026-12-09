# Native TaiWei recipe; migrated RTL/model identity is explicit.
export DESIGN_HOME = $(STAR3D_WORKSPACE)/TaiWei/TaiWei-pin-3d/designs
include $(STAR3D_WORKSPACE)/TaiWei/open3dbench_lol_budget4_R0001/inputs_native_20261102/ariane133/native.config.mk
export DESIGN_NAME = ariane
export DESIGN_NICKNAME = ariane133
export VERILOG_FILES = $(STAR3D_DATA_ROOT)/taiwei/ariane133/inputs/rtl/external/ariane133/ariane.sv2v.v $(STAR3D_DATA_ROOT)/taiwei/ariane133/inputs/rtl/external/ariane133/macros.v
export VERILOG_INCLUDE_DIRS = 
export VERILOG_DEFINES = 
export ADDITIONAL_LEFS = $(STAR3D_DATA_ROOT)/taiwei/ariane133/inputs/models/e6ab921f155406a1_fakeram45_256x16.bottom.lef $(STAR3D_DATA_ROOT)/taiwei/ariane133/inputs/models/42a67b28b5c18dd3_fakeram45_256x16.upper.lef
export ADDITIONAL_LIBS = $(STAR3D_DATA_ROOT)/taiwei/ariane133/inputs/models/893a91f14c72026a_fakeram45_256x16.bottom.lib $(STAR3D_DATA_ROOT)/taiwei/ariane133/inputs/models/6720ce4513445dfa_fakeram45_256x16.upper.lib
export SC_LEF_UPPER_COVER = $(PLATFORM_DIR)/lef_bottom/NangateOpenCellLibrary.macro.mod.bottom.lef $(PLATFORM_DIR)/lef_upper/NangateOpenCellLibrary.macro.mod.upper.cover.lef
export SC_LEF_BOTTOM_COVER = $(PLATFORM_DIR)/lef_bottom/NangateOpenCellLibrary.macro.mod.bottom.cover.lef $(PLATFORM_DIR)/lef_upper/NangateOpenCellLibrary.macro.mod.upper.lef
export ADDITIONAL_LEFS_UPPER_COVER = $(STAR3D_DATA_ROOT)/taiwei/ariane133/inputs/models/e6ab921f155406a1_fakeram45_256x16.bottom.lef $(STAR3D_WORKSPACE)/TaiWei/TaiWei-pin-3d/platforms/nangate45_3D/lef_upper/fakeram_cover/fakeram45_256x16.upper.cover.lef
export ADDITIONAL_LEFS_BOTTOM_COVER = $(STAR3D_WORKSPACE)/TaiWei/TaiWei-pin-3d/platforms/nangate45_3D/lef_bottom/fakeram_cover/fakeram45_256x16.bottom.cover.lef $(STAR3D_DATA_ROOT)/taiwei/ariane133/inputs/models/42a67b28b5c18dd3_fakeram45_256x16.upper.lef
export SDC_FILE = $(STAR3D_DATA_ROOT)/taiwei/ariane133/inputs/models/6bc1f8a041970bcb_original.sdc
# run_flow.py and the native fast_v5 rules select 8 threads and v180_B.
export CELL_REASSIGN_DRT_PROFILE = v180_B
