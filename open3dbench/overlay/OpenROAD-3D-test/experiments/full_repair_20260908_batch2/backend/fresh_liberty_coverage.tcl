# Standalone, read-only actual OpenDB-instance -> OpenSTA Liberty-link gate.
# May be sourced by repair/refine/routing/STA without fresh_route_contract.tcl.
# Usage after Liberty + ODB loading: fresh_check_liberty /new/report/prefix

proc fresh_liberty_exemption {master} {
  # Do not exempt a cell just because its name looks like a filler, it is a
  # macro, or it has no timing arcs. Tie cells, HBTs, and all functional macros
  # require actual Liberty models. Only explicit physical classes with no
  # non-PG LEF terminals are exempt.
  set type [$master getType]
  set physical_class [expr {$type in {CORE_SPACER CORE_WELLTAP PAD_SPACER PAD_POWER COVER COVER_BUMP RING}
                            || [string match ENDCAP* $type]}]
  if {!$physical_class} { return "" }
  foreach terminal [$master getMTerms] {
    if {[$terminal getSigType] ni {POWER GROUND}} { return "" }
  }
  return "physical_class_without_non_pg_terminals"
}

proc fresh_check_liberty {prefix} {
  file mkdir [file dirname $prefix]
  set detail [open "${prefix}.instances.tsv" {WRONLY CREAT EXCL}]
  set counts [dict create total_instances 0 modeled_instances 0 physical_only_instances 0 \
    missing_sta_instances 0 missing_liberty_instances 0 mismatched_model_instances 0]
  set masters [dict create]
  set exemptions [dict create]
  foreach inst [[ord::get_db_block] getInsts] {
    set name [$inst getName]
    set master [$inst getMaster]
    set master_name [$master getName]
    dict incr counts total_instances
    if {![dict exists $exemptions $master_name]} {
      dict set exemptions $master_name [fresh_liberty_exemption $master]
    }
    set reason [dict get $exemptions $master_name]
    set model_name ""
    set library_name ""
    if {$reason ne ""} {
      set status physical_only
      dict incr counts physical_only_instances
    } else {
      # find_instance takes an exact name, not a glob/regexp; inspecting the
      # bound object catches broken linkage even when some library elsewhere
      # happens to contain a cell with the requested master name.
      set sta_inst [sta::find_instance $name]
      if {$sta_inst eq "NULL"} {
        set status missing_sta_instance
        dict incr counts missing_sta_instances
      } else {
        set model [$sta_inst liberty_cell]
        if {$model eq "NULL"} {
          set status missing_liberty
          dict incr counts missing_liberty_instances
        } else {
          set model_name [$model name]
          set library_name [[$model liberty_library] name]
          if {$model_name ne $master_name} {
            set status mismatched_model
            dict incr counts mismatched_model_instances
          } else {
            set status linked
            dict incr counts modeled_instances
          }
        }
      }
    }
    dict incr masters [list $master_name $status]
    puts $detail "[binary encode hex $name]\t[binary encode hex $master_name]\t$status\t[binary encode hex $model_name]\t[binary encode hex $library_name]\t[binary encode hex $reason]"
  }
  close $detail
  set master_report [open "${prefix}.masters.tsv" {WRONLY CREAT EXCL}]
  foreach key [lsort [dict keys $masters]] {
    lassign $key name state
    puts $master_report "[binary encode hex $name]\t$state\t[dict get $masters $key]"
  }
  close $master_report
  set failed [expr {[dict get $counts missing_sta_instances]
                    + [dict get $counts missing_liberty_instances]
                    + [dict get $counts mismatched_model_instances]}]
  dict set counts missing_or_mismatched_instances $failed
  dict set counts passed [expr {$failed == 0}]
  set summary [open "${prefix}.summary.tsv" {WRONLY CREAT EXCL}]
  dict for {key value} $counts { puts $summary "$key\t$value" }
  close $summary
  puts "FRESH_LIBERTY_COVERAGE [dict get $counts modeled_instances] modeled, [dict get $counts physical_only_instances] explicit physical-only, $failed missing/mismatched"
  if {$failed} {
    error "Actual instance/Liberty coverage failed for $failed instances; see ${prefix}.instances.tsv"
  }
  return $counts
}
