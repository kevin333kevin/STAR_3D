.PHONY: legal-repair legal-placement-sta

# This validation's repair workers are CPU-capped at 16 cores. The controller
# may have been started before its requested thread override was applied, so
# enforce the task cap when its saved legal-repair input is launched.
ifneq ($(findstring v180_lol14_20260928,$(LEGAL_INPUT_DB)),)
override OR_ARGS = -threads 16
override NPROC = 16
override NUM_CORES = 16
endif

legal-repair:
	$(OPENROAD_CMD) $(LEGAL_SCRIPT_DIR)/repair.tcl
legal-placement-sta:
	$(OPENROAD_CMD) $(LEGAL_SCRIPT_DIR)/placement_sta.tcl
