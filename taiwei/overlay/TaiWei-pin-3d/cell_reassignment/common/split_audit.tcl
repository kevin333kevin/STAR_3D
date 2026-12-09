# Read the maintained flow's split validator without repairing the design.
# CTS can remove a split buffer and its branch. Update these records to
# be visible, and must not be mistaken for a change introduced by a candidate.
proc target_split_reference {record} {
  set names [list [dict get $record split_inst]]
  foreach key {driver_pin moved_sinks retained_sinks} {
    if {![dict exists $record $key]} { continue }
    foreach pin [dict get $record $key] {
      set slash [string last / $pin]
      if {$slash >= 0} { lappend names [string range $pin 0 [expr {$slash-1}]] }
    }
  }
  set refs [dict create]
  foreach name [lsort -unique $names] {
    set inst [_pin3d_find_inst_by_name $name]
    if {$inst eq "" || $inst eq "NULL"} { dict set refs $name missing; continue }
    set pins [dict create]
    foreach iterm [$inst getITerms] {
      dict set pins [[$iterm getMTerm] getName] [_pin3d_iterm_net_name $iterm]
    }
    dict set refs $name [list [[$inst getMaster] getName] [_or_inst_tier $inst] $pins]
  }
  return $refs
}

proc target_split_snapshot {manifest} {
  _pin3d_rebuild_name_caches
  set clocks [_clock_net_name_set]
  set result [dict create schema taiwei_native_split_state_v1 records [dict create]]
  foreach record [pin3d_read_split_manifest $manifest] {
    set name [dict get $record split_inst]
    if {[dict exists $result records $name]} { error "duplicate split record: $name" }
    if {[lsearch -exact $clocks [dict get $record original_net]] >= 0} {
      set status [dict create status ignored reason clock_net_record]
    } else {
      set status [_pin3d_validate_split_entry $record]
    }
    dict set result records $name [dict create record $record validation $status reference [target_split_reference $record]]
  }
  return $result
}

proc target_split_write {path snapshot} {
  set output [open $path {WRONLY CREAT EXCL}]
  puts $output $snapshot
  close $output
}

proc target_split_compare {baseline observed} {
  if {[lsort [dict keys [dict get $baseline records]]] ne [lsort [dict keys [dict get $observed records]]]} {
    error "split manifest identity changed"
  }
  set inherited 0
  dict for {name current} [dict get $observed records] {
    set original [dict get $baseline records $name]
    if {[dict get $original record] ne [dict get $current record]} { error "split record changed: $name" }
    set old_status [dict get $original validation status]
    set new_status [dict get $current validation status]
    if {$old_status eq "violated"} {
      if {[dict get $original validation] ne [dict get $current validation] ||
          [dict get $original reference] ne [dict get $current reference]} {
        error "candidate changed an unresolved baseline split record: $name"
      }
      incr inherited
    } elseif {$new_status eq "violated" || ($old_status eq "ignored" && $new_status ne "ignored")} {
      error "candidate split branch ownership violated: $name [dict get $current validation]"
    }
  }
  return [dict create candidate_introduced_violations 0 inherited_baseline_violations $inherited]
}
