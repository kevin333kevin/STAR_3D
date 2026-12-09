# Same-checkpoint STA adapter only. The copied original fresh_sta.tcl is unchanged.
rename read_spef literal_names_original_read_spef
proc read_spef {args} {
  if {[llength $args] != 1
      || [file normalize [lindex $args 0]] ne [file normalize "$::env(FRESH_ARTIFACT_DIR)/fixed_iter1.spef"]} {
    error "Literal-name adapter requires the one recorded derived SPEF"
  }
  set b [ord::get_db_block]
  set top [$b getTopModule]
  if {$top eq "NULL"} { error "Literal-name adapter requires an explicit flat top module" }
  set masters {}
  foreach inst [$b getInsts] {
    if {[$inst getModule] ne $top} {
      error "Literal-name adapter is not valid for non-flat instance [$inst getName]"
    }
    dict set masters [$inst getMaster] 1
  }
  foreach collection [list [$b getInsts] [$b getNets] [$b getBTerms] [dict keys $masters]] {
    foreach object $collection {
      if {[string first "|" [$object getName]] >= 0} {
        error "Literal-name separator occurs in an actual OpenDB name"
      }
    }
  }
  foreach master [dict keys $masters] {
    foreach pin [$master getMTerms] {
      if {[string first "|" [$pin getName]] >= 0} {
        error "Literal-name separator occurs in a master pin"
      }
    }
  }
  set saved_separator $::hierarchy_separator
  if {$saved_separator ne "/"} { error "Unexpected original hierarchy separator" }
  set_hierarchy_separator {|}
  try {
    uplevel 1 [linsert $args 0 literal_names_original_read_spef]
  } finally {
    set_hierarchy_separator $saved_separator
  }
  if {$::hierarchy_separator ne "/"} { error "Hierarchy separator restoration failed" }
  set fh [open "$::env(FRESH_ARTIFACT_DIR)/spef_namespace_adapter.tsv" {WRONLY CREAT EXCL}]
  puts $fh "adapter_policy\tflat_db_names_header_only_v1"
  puts $fh "divider_before\t$saved_separator"
  puts $fh "divider_during\t|"
  puts $fh "divider_restored\t$::hierarchy_separator"
  puts $fh "flat_instance_count\t[llength [$b getInsts]]"
  puts $fh "top_module_hex\t[binary encode hex [$top getName]]"
  puts $fh "name_collision_checks_passed\t1"
  close $fh
  puts "FRESH_SPEF_LITERAL_NAMES_COMPLETE flat=[llength [$b getInsts]] separator=$saved_separator restored=$::hierarchy_separator"
}
source $::env(SCRIPTS_DIR)/fresh_sta.tcl
