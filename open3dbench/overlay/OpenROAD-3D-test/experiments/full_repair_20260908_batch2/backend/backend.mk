.PHONY: legal-rcx legal-sta
legal-rcx:
	$(OPENROAD_CMD) $(SCRIPTS_DIR)/fresh_rcx.tcl
legal-sta:
	$(OPENROAD_CMD) $(SCRIPTS_DIR)/fresh_sta_literal_names_v2.tcl

.PHONY: grt-screen
grt-screen:
	$(OPENROAD_CMD) $(SCRIPTS_DIR)/fresh_grt_screen.tcl
