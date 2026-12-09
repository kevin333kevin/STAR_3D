# LS20 v2 portable input. Original RTL and native operations.
BENCHMARK_CASE_DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))

# Portable design input; flow algorithms/settings remain native.

export DESIGN_NICKNAME = ls_opencores_pci
export DESIGN_NAME = pci_bridge32
export PLATFORM = nangate45

export VERILOG_FILES = $(BENCHMARK_CASE_DIR)/rtl/bus_commands.v $(BENCHMARK_CASE_DIR)/rtl/pci_async_reset_flop.v $(BENCHMARK_CASE_DIR)/rtl/pci_bridge32.v $(BENCHMARK_CASE_DIR)/rtl/pci_cbe_en_crit.v $(BENCHMARK_CASE_DIR)/rtl/pci_conf_cyc_addr_dec.v $(BENCHMARK_CASE_DIR)/rtl/pci_conf_space.v $(BENCHMARK_CASE_DIR)/rtl/pci_constants.v $(BENCHMARK_CASE_DIR)/rtl/pci_cur_out_reg.v $(BENCHMARK_CASE_DIR)/rtl/pci_delayed_sync.v $(BENCHMARK_CASE_DIR)/rtl/pci_delayed_write_reg.v $(BENCHMARK_CASE_DIR)/rtl/pci_frame_crit.v $(BENCHMARK_CASE_DIR)/rtl/pci_frame_en_crit.v $(BENCHMARK_CASE_DIR)/rtl/pci_frame_load_crit.v $(BENCHMARK_CASE_DIR)/rtl/pci_in_reg.v $(BENCHMARK_CASE_DIR)/rtl/pci_io_mux.v $(BENCHMARK_CASE_DIR)/rtl/pci_io_mux_ad_en_crit.v $(BENCHMARK_CASE_DIR)/rtl/pci_io_mux_ad_load_crit.v $(BENCHMARK_CASE_DIR)/rtl/pci_irdy_out_crit.v $(BENCHMARK_CASE_DIR)/rtl/pci_mas_ad_en_crit.v $(BENCHMARK_CASE_DIR)/rtl/pci_mas_ad_load_crit.v $(BENCHMARK_CASE_DIR)/rtl/pci_mas_ch_state_crit.v $(BENCHMARK_CASE_DIR)/rtl/pci_master32_sm.v $(BENCHMARK_CASE_DIR)/rtl/pci_master32_sm_if.v $(BENCHMARK_CASE_DIR)/rtl/pci_out_reg.v $(BENCHMARK_CASE_DIR)/rtl/pci_par_crit.v $(BENCHMARK_CASE_DIR)/rtl/pci_parity_check.v $(BENCHMARK_CASE_DIR)/rtl/pci_pci_decoder.v $(BENCHMARK_CASE_DIR)/rtl/pci_pci_tpram.v $(BENCHMARK_CASE_DIR)/rtl/pci_pcir_fifo_control.v $(BENCHMARK_CASE_DIR)/rtl/pci_pciw_fifo_control.v $(BENCHMARK_CASE_DIR)/rtl/pci_pciw_pcir_fifos.v $(BENCHMARK_CASE_DIR)/rtl/pci_perr_crit.v $(BENCHMARK_CASE_DIR)/rtl/pci_perr_en_crit.v $(BENCHMARK_CASE_DIR)/rtl/pci_ram_16x40d.v $(BENCHMARK_CASE_DIR)/rtl/pci_rst_int.v $(BENCHMARK_CASE_DIR)/rtl/pci_serr_crit.v $(BENCHMARK_CASE_DIR)/rtl/pci_serr_en_crit.v $(BENCHMARK_CASE_DIR)/rtl/pci_spoci_ctrl.v $(BENCHMARK_CASE_DIR)/rtl/pci_sync_module.v $(BENCHMARK_CASE_DIR)/rtl/pci_synchronizer_flop.v $(BENCHMARK_CASE_DIR)/rtl/pci_target32_clk_en.v $(BENCHMARK_CASE_DIR)/rtl/pci_target32_devs_crit.v $(BENCHMARK_CASE_DIR)/rtl/pci_target32_interface.v $(BENCHMARK_CASE_DIR)/rtl/pci_target32_sm.v $(BENCHMARK_CASE_DIR)/rtl/pci_target32_stop_crit.v $(BENCHMARK_CASE_DIR)/rtl/pci_target32_trdy_crit.v $(BENCHMARK_CASE_DIR)/rtl/pci_target_unit.v $(BENCHMARK_CASE_DIR)/rtl/pci_user_constants.v $(BENCHMARK_CASE_DIR)/rtl/pci_wb_addr_mux.v $(BENCHMARK_CASE_DIR)/rtl/pci_wb_decoder.v $(BENCHMARK_CASE_DIR)/rtl/pci_wb_master.v $(BENCHMARK_CASE_DIR)/rtl/pci_wb_slave.v $(BENCHMARK_CASE_DIR)/rtl/pci_wb_slave_unit.v $(BENCHMARK_CASE_DIR)/rtl/pci_wb_tpram.v $(BENCHMARK_CASE_DIR)/rtl/pci_wbr_fifo_control.v $(BENCHMARK_CASE_DIR)/rtl/pci_wbs_wbb3_2_wbb2.v $(BENCHMARK_CASE_DIR)/rtl/pci_wbw_fifo_control.v $(BENCHMARK_CASE_DIR)/rtl/pci_wbw_wbr_fifos.v $(BENCHMARK_CASE_DIR)/rtl/timescale.v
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
