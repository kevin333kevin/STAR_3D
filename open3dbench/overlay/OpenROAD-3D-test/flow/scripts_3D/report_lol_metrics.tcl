# Report logical 3D HPWL/terminal-cost metrics from a completed LoL database.
# Physical *_BOT and *_TOP subnet names are folded back to one logical net;
# HBT instances are not counted as logical terminals.

source $::env(SCRIPTS_DIR)/load.tcl

proc lol_base {name} {
  if {[regexp {^(.*)_(BOT|TOP)$} $name -> base tier]} {
    return $base
  }
  return $name
}

proc lol_tier {name} {
  if {[string match "*_BOT" $name]} {
    return bottom
  }
  if {[string match "*_TOP" $name]} {
    return upper
  }
  return unknown
}

proc lol_is_hbt {inst} {
  return [string match -nocase "*hbt*" [[$inst getMaster] getName]]
}

proc lol_add_point {groups_var base x y tier} {
  upvar 1 $groups_var groups
  if {![dict exists $groups $base]} {
    dict set groups $base x_min $x
    dict set groups $base x_max $x
    dict set groups $base y_min $y
    dict set groups $base y_max $y
    dict set groups $base terminals 0
    dict set groups $base tiers {}
  }
  set group [dict get $groups $base]
  dict set group x_min [expr {min([dict get $group x_min], $x)}]
  dict set group x_max [expr {max([dict get $group x_max], $x)}]
  dict set group y_min [expr {min([dict get $group y_min], $y)}]
  dict set group y_max [expr {max([dict get $group y_max], $y)}]
  dict set group terminals [expr {[dict get $group terminals] + 1}]
  if {$tier ne "unknown"} {
    set tiers [dict get $group tiers]
    if {[lsearch -exact $tiers $tier] < 0} {
      lappend tiers $tier
      dict set group tiers [lsort $tiers]
    }
  }
  dict set groups $base $group
}

set db_file "6_final.odb"
set sdc_file "6_final.sdc"
if {[info exists ::env(LOL_METRICS_DB)]} {
  set db_file $::env(LOL_METRICS_DB)
}
if {[info exists ::env(LOL_METRICS_SDC)]} {
  set sdc_file $::env(LOL_METRICS_SDC)
}
if {[info exists ::env(LOL_METRICS_FILE)]} {
  set metrics_file $::env(LOL_METRICS_FILE)
} else {
  set metrics_file "$::env(REPORTS_DIR)/lol_metrics.json"
}

read_db $db_file
set db [ord::get_db]
set block [[$db getChip] getBlock]
set dbu [$block getDefUnits]
set groups {}
set physical_net_count 0
set physical_hbt_count 0

foreach inst [$block getInsts] {
  if {[lol_is_hbt $inst]} {
    incr physical_hbt_count
  }
}

foreach net [$block getNets] {
  if {[$net isSpecial]} {
    continue
  }
  set net_name [$net getName]
  set base [lol_base $net_name]
  set tier [lol_tier $net_name]
  set has_terminal 0
  foreach iterm [$net getITerms] {
    set inst [$iterm getInst]
    if {[lol_is_hbt $inst]} {
      continue
    }
    set box [$inst getBBox]
    set x [expr {([$box xMin] + [$box xMax]) / 2.0}]
    set y [expr {([$box yMin] + [$box yMax]) / 2.0}]
    lol_add_point groups $base $x $y $tier
    set has_terminal 1
  }
  foreach bterm [$net getBTerms] {
    foreach bpin [$bterm getBPins] {
      set box [$bpin getBBox]
      set x [expr {([$box xMin] + [$box xMax]) / 2.0}]
      set y [expr {([$box yMin] + [$box yMax]) / 2.0}]
      lol_add_point groups $base $x $y $tier
      set has_terminal 1
    }
  }
  if {$has_terminal} {
    incr physical_net_count
  }
}

set logical_net_count [dict size $groups]
set cross_die_nets 0
set terminal_count 0
set xy_hpwl_dbu 0.0
set terminal_cost_dbu 0.0
foreach base [dict keys $groups] {
  set group [dict get $groups $base]
  set tiers [dict get $group tiers]
  set hpwl [expr {([dict get $group x_max] - [dict get $group x_min]) + ([dict get $group y_max] - [dict get $group y_min])}]
  set xy_hpwl_dbu [expr {$xy_hpwl_dbu + $hpwl}]
  set terminal_cost_dbu [expr {$terminal_cost_dbu + $hpwl}]
  set terminal_count [expr {$terminal_count + [dict get $group terminals]}]
  if {[llength $tiers] > 1} {
    incr cross_die_nets
  }
}

set scale [expr {double($dbu)}]
set xy_hpwl_um [expr {$xy_hpwl_dbu / $scale}]
set terminal_cost_um [expr {$terminal_cost_dbu / $scale}]
set out [open $metrics_file w]
puts $out "{"
puts $out "  \"schema_version\": 1,"
puts $out "  \"metric_definition\": \"logical nets fold *_BOT/*_TOP; HBTs are excluded from terminal HPWL\","
puts $out "  \"db_units_per_micron\": $dbu,"
puts $out "  \"physical_net_count\": $physical_net_count,"
puts $out "  \"logical_net_count\": $logical_net_count,"
puts $out "  \"terminal_count\": $terminal_count,"
puts $out "  \"cross_die_logical_nets\": $cross_die_nets,"
puts $out "  \"physical_hbt_count\": $physical_hbt_count,"
puts $out "  \"logical_3d_hpwl_xy_um\": [format %.9f $xy_hpwl_um],"
puts $out "  \"logical_3d_terminal_cost_um\": [format %.9f $terminal_cost_um]"
puts $out "}"
close $out
puts "LoL logical metrics: $metrics_file"
