# Same-checkpoint STA adapter only. The copied original fresh_sta.tcl is unchanged.
rename read_spef literal_names_original_read_spef
proc read_spef {args} {
  if {[llength $args] != 1
      || [file normalize [lindex $args 0]] ne [file normalize "$::env(FRESH_ARTIFACT_DIR)/fixed_iter5.spef"]} {
    error "Literal-name adapter requires the one recorded derived SPEF"
  }
  set b [ord::get_db_block]
  set top [$b getTopModule]
  if {$top eq "NULL"} { error "Literal-name adapter requires an explicit flat top module" }
  if {[llength [$top getModInsts]]} { error "Literal-name adapter rejects actual child module hierarchy" }
  set masters {}
  set top_count 0
  set unassigned_hbt_count 0
  set unassigned_hbt_names {}
  set unassigned_ordinary_count 0
  set unassigned_ordinary_names {}
  foreach inst [$b getInsts] {
    set module [$inst getModule]
    set master [$inst getMaster]
    if {$module eq $top} {
      incr top_count
    } elseif {$module eq "NULL"} {
      set name [$inst getName]
      set sta_inst [sta::find_instance $name]
      if {[$b findInst $name] ne $inst || $sta_inst eq "NULL"} {
        error "Unassigned flat instance did not resolve by exact full instance name"
      }
      set model [$sta_inst liberty_cell]
      if {$model eq "NULL" || [$model name] ne [$master getName]} {
        error "Unassigned flat instance does not have the exact bound Liberty model"
      }
      if {[$master getName] in {HBT_BOTIN HBT_TOPIN}} {
        incr unassigned_hbt_count
        lappend unassigned_hbt_names [binary encode hex $name]
      } else {
        incr unassigned_ordinary_count
        lappend unassigned_ordinary_names [binary encode hex $name]
      }
    } else {
      error "Literal-name adapter rejects non-top ordinary cells and actual child hierarchy"
    }
    dict set masters $master 1
  }
  if {$top_count <= 0 || $top_count + $unassigned_hbt_count + $unassigned_ordinary_count != [llength [$b getInsts]]} {
    error "Top and unassigned flat instance count does not match the live block"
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
  puts $fh "adapter_policy\tflat_db_names_exact_model_link_v3"
  puts $fh "divider_before\t$saved_separator"
  puts $fh "divider_during\t|"
  puts $fh "divider_restored\t$::hierarchy_separator"
  puts $fh "flat_instance_count\t[llength [$b getInsts]]"
  puts $fh "top_module_instance_count\t$top_count"
  puts $fh "unassigned_hbt_count\t$unassigned_hbt_count"
  puts $fh "unassigned_hbt_exact_name_checks_passed\t1"
  puts $fh "unassigned_hbt_names_hex\t[join $unassigned_hbt_names ,]"
  puts $fh "unassigned_ordinary_count\t$unassigned_ordinary_count"
  puts $fh "unassigned_ordinary_names_hex\t[join $unassigned_ordinary_names ,]"
  puts $fh "all_unassigned_exact_name_and_liberty_checks_passed\t1"
  puts $fh "top_module_hex\t[binary encode hex [$top getName]]"
  puts $fh "name_collision_checks_passed\t1"
  close $fh
  puts "FRESH_SPEF_LITERAL_NAMES_COMPLETE flat=[llength [$b getInsts]] separator=$saved_separator restored=$::hierarchy_separator"
}
source $::env(SCRIPTS_DIR)/fresh_sta.tcl
