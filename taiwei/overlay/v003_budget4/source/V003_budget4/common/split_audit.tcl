# V180_taiwei_V003: retain electrical split boundaries and report split-policy
# quality separately. A same-tier branch is an optimization strategy; TaiWei
# realizes a newly cross-tier signal edge with routing vias, not HBT cells.
# The complete transaction additionally checks all native ITerms before and
# after geometry, exact paired Liberty functions, protected cells and placement.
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

proc target_split_dict_equal {left right} {
  if {[lsort [dict keys $left]] ne [lsort [dict keys $right]]} { return 0 }
  dict for {key value} $left {
    if {$value ne [dict get $right $key]} { return 0 }
  }
  return 1
}

proc target_split_validation_equal {left right} {
  if {[lsort [dict keys $left]] ne [lsort [dict keys $right]]} { return 0 }
  dict for {key value} $left {
    set other [dict get $right $key]
    if {$key in {missing_moved leaked_retained moved_on_driver branch_cross_tier_nets branch_buffers}} {
      if {[lsort -unique $value] ne [lsort -unique $other]} { return 0 }
    } elseif {$value ne $other} { return 0 }
  }
  return 1
}

proc target_split_approved_moves {path} {
  set moves [dict create]
  set fh [open $path r]
  try {
    while {[gets $fh line] >= 0} {
      if {$line eq ""} { continue }
      set fields [split $line "\t"]
      if {[llength $fields] != 3} { error "invalid approved split-reference move" }
      set decoded {}
      foreach field $fields {
        if {![regexp {^(?:[0-9a-fA-F]{2})+$} $field]} { error "invalid approved move hex" }
        lappend decoded [encoding convertfrom utf-8 [binary decode hex $field]]
      }
      lassign $decoded name source destination
      if {[dict exists $moves $name]} { error "duplicate approved move: $name" }
      if {![regexp {^(.*)_(upper|bottom)$} $source -> base side]} { error "invalid source tier: $source" }
      set other [expr {$side eq "upper" ? "bottom" : "upper"}]
      if {$destination ne "${base}_${other}"} { error "not a paired master move: $name" }
      if {[_or_is_split_buffer_name $name]} { error "protected real split buffer move: $name" }
      dict set moves $name [list $source $destination]
    }
  } finally { close $fh }
  return $moves
}

proc target_split_reference_compare {name before after approved_moves} {
  if {$before eq "missing" || $after eq "missing"} {
    if {$before ne $after} { error "split reference presence changed: $name" }
    return 0
  }
  if {[llength $before] != 3 || [llength $after] != 3} { error "malformed native split reference: $name" }
  lassign $before old_master old_tier old_pins
  lassign $after new_master new_tier new_pins
  if {![target_split_dict_equal $old_pins $new_pins]} {
    error "split reference pin/net connectivity changed: $name"
  }
  if {$old_master eq $new_master} {
    if {$old_tier ne $new_tier} { error "split reference tier changed without a master move: $name" }
    return 0
  }
  if {[_or_is_split_buffer_name $name]} { error "protected real split buffer changed: $name" }
  if {![dict exists $approved_moves $name] ||
      [dict get $approved_moves $name] ne [list $old_master $new_master]} {
    error "unapproved split reference master change: $name"
  }
  if {$old_tier ni {bottom upper} || $new_tier ni {bottom upper} || $old_tier eq $new_tier} {
    error "invalid paired split reference tier move: $name"
  }
  if {![regexp {^(.*)_(upper|bottom)$} $old_master -> base side] ||
      $side ne $old_tier || $new_master ne "${base}_${new_tier}"} {
    error "incompatible split reference master move: $name"
  }
  return 1
}

proc target_split_compare {baseline observed {approved_moves {}}} {
  foreach snapshot [list $baseline $observed] {
    if {[dict get $snapshot schema] ne "taiwei_native_split_state_v1"} { error "unsupported split snapshot schema" }
  }
  if {[lsort [dict keys [dict get $baseline records]]] ne [lsort [dict keys [dict get $observed records]]]} {
    error "split manifest identity changed"
  }
  set inherited 0
  set changed_validation 0
  set newly_violated 0
  set observed_violated 0
  set approved_references 0
  set changed_instances [dict create]
  dict for {name current} [dict get $observed records] {
    set original [dict get $baseline records $name]
    if {![target_split_dict_equal [dict get $original record] [dict get $current record]]} {
      error "split record changed: $name"
    }
    set old_refs [dict get $original reference]
    set new_refs [dict get $current reference]
    if {[lsort [dict keys $old_refs]] ne [lsort [dict keys $new_refs]]} {
      error "split reference set changed: $name"
    }
    dict for {inst old_ref} $old_refs {
      if {[target_split_reference_compare $inst $old_ref [dict get $new_refs $inst] $approved_moves]} {
        incr approved_references
        dict set changed_instances $inst 1
      }
    }
    set old_status [dict get $original validation status]
    set new_status [dict get $current validation status]
    foreach status [list $old_status $new_status] {
      if {$status ni {valid equivalent violated ignored}} { error "unknown native split classification: $name" }
    }
    if {($old_status eq "ignored") != ($new_status eq "ignored")} { error "split clock classification changed: $name" }
    if {$old_status eq "violated"} { incr inherited }
    if {$new_status eq "violated"} { incr observed_violated }
    if {$old_status ne "violated" && $new_status eq "violated"} { incr newly_violated }
    if {![target_split_validation_equal [dict get $original validation] [dict get $current validation]]} { incr changed_validation }
  }
  return [dict create policy taiwei_physical_connectivity_v1 \
    manifest_records [dict size [dict get $observed records]] \
    hard_reference_failures 0 inherited_baseline_strategy_violations $inherited \
    observed_strategy_violations $observed_violated new_strategy_violations $newly_violated \
    changed_strategy_records $changed_validation approved_reference_moves $approved_references \
    approved_reference_instances [dict size $changed_instances] \
    cross_tier_routing_delegated_to_native_router 1]
}
