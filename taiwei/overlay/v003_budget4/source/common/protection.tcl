# Native Liberty clock pins supplement the complete host control scope.
proc target_native_instance_map {} {
  set result [dict create]
  foreach cell [get_cells -hierarchical *] {
    set native [sta::sta_to_db_inst $cell]
    if {$native ne "NULL"} { dict set result [$native getName] $cell }
  }
  return $result
}

proc target_explicit_protected {} {
  set result [dict create]
  if {[info exists ::env(TARGET_PROTECTED)]} {
    set input [open $::env(TARGET_PROTECTED) r]
    while {[gets $input line]>=0} {
      if {$line ne ""} { dict set result [encoding convertfrom utf-8 [binary decode hex $line]] 1 }
    }
    close $input
  }
  return $result
}

proc target_guard {inst sta_instances explicit} {
  set name [$inst getName]
  if {[$inst isDoNotTouch] || [$inst getPlacementStatus] in {FIRM LOCKED COVER} ||
      [[$inst getMaster] isBlock] || [_or_is_split_buffer_name $name] || [dict exists $explicit $name]} {
    error "protected transaction target: $name"
  }
  if {![dict exists $sta_instances $name]} { error "target native Liberty instance missing: $name" }
  set cell [dict get $sta_instances $name]
  if {[get_property $cell is_clock_gate] || [get_property $cell is_macro] || [get_property $cell is_memory]} {
    error "protected clock/macro transaction target: $name"
  }
  foreach pin [get_pins -of_objects $cell] {
    if {[get_property $pin is_register_clock]} { error "protected sequential transaction target: $name" }
    set native [sta::sta_to_db_pin $pin]
    if {$native ne "NULL" && [$native getNet] ne "NULL" && [[$native getNet] getSigType] eq "CLOCK"} {
      error "protected native clock transaction target: $name"
    }
  }
}
