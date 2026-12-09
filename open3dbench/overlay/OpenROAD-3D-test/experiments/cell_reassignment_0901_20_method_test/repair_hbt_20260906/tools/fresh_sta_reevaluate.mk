# Only this target is used: there is no extraction or routing dependency.
.PHONY: fresh-sta-reevaluation
fresh-sta-reevaluation:
	$(OPENROAD_CMD) $(SCRIPTS_DIR)/fresh_sta_literal_names.tcl
