# Included after the isolated flow's Makefile; failures are not piped away.
.PHONY: fresh-rcx fresh-sta
fresh-rcx:
	$(OPENROAD_CMD) $(SCRIPTS_DIR)/fresh_rcx.tcl
fresh-sta:
	$(OPENROAD_CMD) $(SCRIPTS_DIR)/fresh_sta.tcl
