# One setup repair invocation on one tier; analyze the complete 3D timing graph.
# Physical legalization and acceptance are performed by the caller in fresh processes.
set legal_script_dir $::env(LEGAL_SCRIPT_DIR)
source $legal_script_dir/repair_common.tcl
source $legal_script_dir/backend/fresh_liberty_coverage.tcl
legal_load
foreach key {LEGAL_TIER LEGAL_OUTPUT_DB LEGAL_CLOCK_NETS LEGAL_BOTTOM_MAX_AREA_UM2 LEGAL_UPPER_MAX_AREA_UM2} {
  if {![info exists ::env($key)]} { error "Missing $key" }
}
set tier $::env(LEGAL_TIER)
if {$tier ni {bottom upper}} { error "Invalid LEGAL_TIER=$tier" }
fresh_check_liberty $::env(LEGAL_REPORT_DIR)/input_liberty
foreach inst [[ord::get_db_block] getInsts] {
  set master [$inst getMaster]
  if {[fresh_liberty_exemption $master] eq "" && ![legal_model_covers $master]} {
    error "Missing physical signal pin Liberty coverage: [$inst getName]"
  }
}
set before [legal_snapshot]
set snapshot_file [open $::env(LEGAL_REPORT_DIR)/before.snapshot.tcl w]
puts $snapshot_file [list set snapshot $before]
close $snapshot_file
set block [ord::get_db_block]

# Only masters with complete Liberty/LEF signal pins and a matching source
# pin signature + physical tier are candidates. Resizer additionally checks
# Boolean equivalence and its compiled tier::swappable guard at replacement.
set signatures {}
foreach inst [$block getInsts] {
  set master [$inst getMaster]
  if {[legal_tier [$master getName]] eq $tier} {
    dict set signatures [legal_pin_signature $master] 1
  }
}
if {[info exists ::env(DONT_USE_CELLS)] && $::env(DONT_USE_CELLS) ne ""} { set_dont_use $::env(DONT_USE_CELLS) }
set denied {}
set allowed {}
foreach cell [get_lib_cells *] {
  set name [$cell name]
  set master [[ord::get_db] findMaster $name]
  if {[legal_tier $name] ne $tier || $master eq "NULL" \
      || ![legal_model_covers $master] || (![dict exists $signatures [legal_pin_signature $master]] && ![$cell is_buffer])} {
    lappend denied $cell
  } else { lappend allowed $name }
}
if {[llength $denied]} { set_dont_use $denied }
if {![llength $allowed]} { error "No compatible Liberty/physical masters for $tier" }

# Preserve HBT and I/O physical-net boundaries, allowing ordinary driver sizing.
set protected {};set boundary_nets {};set protected_nets {}
foreach net [$block getNets] {
  set name [$net getName]
  set clock [expr {[$net getSigType] eq "CLOCK" || $name in $::env(LEGAL_CLOCK_NETS)}]
  if {[$net isDoNotTouch] || [llength [$net getBTerms]] || $clock || [$net getSigType] in {POWER GROUND}} {
    dict set protected_nets $name original_io_clock_or_constraint
  }
  foreach pin [$net getITerms] {
    set inst [$pin getInst]
    if {$clock} { dict set protected [$inst getName] clock_endpoint }
    if {[legal_tier [[$inst getMaster] getName]] eq "hbt"} {
      dict set boundary_nets $name 1
      dict set protected_nets $name hbt_boundary
    }
  }
  if {[dict exists $protected_nets $name]} { $net setDoNotTouch true }
}
foreach inst [$block getInsts] {
  set name [$inst getName]
  if {[legal_tier [[$inst getMaster] getName]] ne $tier} { dict set protected $name opposite_tier_or_hbt }
  if {[$inst isDoNotTouch] || [$inst isFixed]} { dict set protected $name original_dont_touch_or_fixed }
  if {[dict exists $protected $name]} { $inst setDoNotTouch true }
}
set audit [open $::env(LEGAL_REPORT_DIR)/repair_policy.tsv w]
puts $audit "tier\t$tier"
puts $audit "timing_graph\tcomplete_3d"
puts $audit "bottom_max_area_um2\t$::env(LEGAL_BOTTOM_MAX_AREA_UM2)"
puts $audit "upper_max_area_um2\t$::env(LEGAL_UPPER_MAX_AREA_UM2)"
puts $audit "protected_instances\t[dict size $protected]"
puts $audit "protected_hbt_boundary_nets\t[dict size $boundary_nets]"
puts $audit "compatible_candidate_masters\t[llength $allowed]"
puts $audit "repair_timing_invocations\t0"
puts $audit "hold_repair_invocations\t0"
puts $audit "command\trepair_timing -setup -repair_tns 100 -max_passes 10000 -verbose"
close $audit
estimate_parasitics -placement
legal_metrics $::env(LEGAL_REPORT_DIR)/before
puts "LEGAL_REPAIR_INVOKE tier=$tier count=1"
set audit [open $::env(LEGAL_REPORT_DIR)/repair_policy.tsv a]
puts $audit "repair_timing_invocations\t1"
puts $audit "enabled_operations\tsizing buffering buffer_removal pin_swap gate_cloning last_gasp"
close $audit
repair_timing -setup -repair_tns 100 -max_passes 10000 -verbose

# Restore original flags, permitting normal new/deleted same-tier objects.
foreach inst [$block getInsts] {
  set name [$inst getName]
  $inst setDoNotTouch [expr {[dict exists $before instances $name] ? [dict get $before instances $name dont_touch] : false}]
}
foreach net [$block getNets] {
  set name [$net getName]
  $net setDoNotTouch [expr {[dict exists $before nets $name] ? [dict get $before nets $name dont_touch] : false}]
}
set after [legal_snapshot]
set snapshot_file [open $::env(LEGAL_REPORT_DIR)/after.snapshot.tcl w]
puts $snapshot_file [list set snapshot $after]
close $snapshot_file
if {[dict get $before ports] ne [dict get $after ports]} { error "Repair changed port attributes" }
dict for {name why} $protected_nets {
  if {![dict exists $after nets $name] || [dict get $before nets $name] ne [dict get $after nets $name]} {
    error "Repair rewired protected net $name ($why)"
  }
}
dict for {name why} $protected {
  if {![dict exists $after instances $name] || [dict get $before instances $name] ne [dict get $after instances $name]} {
    error "Repair changed protected instance $name ($why)"
  }
}
set changes [open $::env(LEGAL_REPORT_DIR)/resizes.tsv w]
puts $changes "instance_hex\told_master\tnew_master"
set edits [open $::env(LEGAL_REPORT_DIR)/instance_changes.tsv w]
puts $edits "action\tinstance_hex\told_master\tnew_master"
set resize_count 0;set inserted_count 0;set removed_count 0;set rewired_count 0
dict for {name old} [dict get $before instances] {
  set old_master [dict get $old master]
  if {![dict exists $after instances $name]} {
    set lib [sta::find_liberty_cell $old_master]
    if {[legal_tier $old_master] ne $tier || $lib eq "NULL" || ![$lib is_buffer]} { error "Unexpected non-buffer or wrong-tier deletion: $name" }
    incr removed_count
    puts $edits "removed_buffer\t[binary encode hex $name]\t$old_master\t"
    continue
  }
  set new [dict get $after instances $name];set new_master [dict get $new master]
  if {[dict get $old pins] ne [dict get $new pins]} { incr rewired_count }
  if {$old_master eq $new_master} { continue }
  if {[legal_tier $old_master] ne $tier || [legal_tier $new_master] ne $tier} { error "Repair changed tier: $name" }
  set old_db [[ord::get_db] findMaster $old_master];set new_db [[ord::get_db] findMaster $new_master]
  if {[legal_pin_signature $old_db] ne [legal_pin_signature $new_db] || ![legal_model_covers $new_db]} { error "Incompatible resized master: $name" }
  incr resize_count
  puts $changes "[binary encode hex $name]\t$old_master\t$new_master"
  puts $edits "resized\t[binary encode hex $name]\t$old_master\t$new_master"
}
dict for {name new} [dict get $after instances] {
  if {[dict exists $before instances $name]} { continue }
  set master [dict get $new master];set model [[ord::get_db] findMaster $master]
  if {[legal_tier $master] ne $tier || ![legal_model_covers $model]} { error "Invalid inserted cell: $name $master" }
  set lib [sta::find_liberty_cell $master]
  set action [expr {[$lib is_buffer] ? "inserted_buffer" : "cloned_gate"}]
  incr inserted_count
  puts $edits "$action\t[binary encode hex $name]\t\t$master"
}
close $changes;close $edits
set edits [open $::env(LEGAL_REPORT_DIR)/net_changes.tsv w]
puts $edits "action\tnet_hex\tbefore_endpoints\tafter_endpoints"
dict for {name old} [dict get $before nets] {
  if {![dict exists $after nets $name]} {
    puts $edits "removed\t[binary encode hex $name]\t[llength [dict get $old pins]]\t0"
  } elseif {$old ne [dict get $after nets $name]} {
    puts $edits "rewired\t[binary encode hex $name]\t[llength [dict get $old pins]]\t[llength [dict get $after nets $name pins]]"
  }
}
dict for {name new} [dict get $after nets] {
  if {![dict exists $before nets $name]} { puts $edits "inserted\t[binary encode hex $name]\t0\t[llength [dict get $new pins]]" }
}
close $edits
fresh_check_liberty $::env(LEGAL_REPORT_DIR)/output_liberty
estimate_parasitics -placement
legal_metrics $::env(LEGAL_REPORT_DIR)/after_unlegalized
file mkdir [file dirname $::env(LEGAL_OUTPUT_DB)]
write_db $::env(LEGAL_OUTPUT_DB)
puts "LEGAL_REPAIR_STRUCTURAL_PASS tier=$tier resizes=$resize_count inserted=$inserted_count removed=$removed_count rewired_instances=$rewired_count invocations=1"
