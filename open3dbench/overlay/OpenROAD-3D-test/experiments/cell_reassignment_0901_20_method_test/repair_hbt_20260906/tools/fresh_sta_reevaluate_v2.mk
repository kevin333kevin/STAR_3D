# Only this target is used: there is no extraction or routing dependency.
.PHONY: fresh-sta-reevaluation-v2
fresh-sta-reevaluation-v2:
	$(OPENROAD_CMD) $(SCRIPTS_DIR)/fresh_sta_literal_names_v2.tcl
