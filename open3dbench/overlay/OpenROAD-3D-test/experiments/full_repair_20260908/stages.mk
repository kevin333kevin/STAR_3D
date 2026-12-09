.PHONY: legal-repair legal-placement-sta
legal-repair:
	$(OPENROAD_CMD) $(LEGAL_SCRIPT_DIR)/repair.tcl
legal-placement-sta:
	$(OPENROAD_CMD) $(LEGAL_SCRIPT_DIR)/placement_sta.tcl
