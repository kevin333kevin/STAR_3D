# Run pre-route optimization on the LoL legal seed with tier-aware legalization.

source $::env(SCRIPTS_DIR)/load.tcl

proc preopt_env_default {name fallback} {
  if {[info exists ::env($name)] && $::env($name) ne ""} {
    return $::env($name)
  }
  return $fallback
}

proc preopt_json_number {value} {
  set lower [string tolower $value]
  if {$value eq "" || [string match "*inf*" $lower]
      || [string match "*nan*" $lower]} {
    return "null"
  }
  if {[catch {expr {double($value)}} number]} {
    return "null"
  }
  return [format %.12g $number]
}

proc preopt_master_tier {master} {
  if {[string match *_bottom $master]} { return 1 }
  if {[string match *_upper $master]} { return 2 }
  return 0
}

# Guard the physical 3D contract at the repair boundary. HBT direction does
# not change the physical meaning of its BOT/TOP pins. Existing input
# violations are reported, not silently declared legal: only a clean input
# completes placement legalization before routing.
proc preopt_tier_snapshot {} {
  set block [ord::get_db_block]
  set state [dict create tiers {} hbts {} mixed {}]
  set masters {}
  foreach inst [$block getInsts] {
    set name [$inst getName]
    set master [[$inst getMaster] getName]
    dict set masters $name $master
    if {[string match HBT_* $master]} {
      dict set state hbts $name [list $master [$inst getLocation] [$inst getOrient]]
    } else {
      dict set state tiers $name [preopt_master_tier $master]
    }
  }
  foreach net [$block getNets] {
    if {[$net getSigType] in {POWER GROUND}} { continue }
    set sides [dict create 1 {} 2 {}]
    foreach pin [$net getITerms] {
      if {[$pin getSigType] in {POWER GROUND}} { continue }
      set name [[$pin getInst] getName]
      set master [dict get $masters $name]
      set port [[$pin getMTerm] getName]
      if {[string match HBT_* $master]} {
        if {$port eq "BOT"} {
          set side 1
        } elseif {$port eq "TOP"} {
          set side 2
        } else {
          error "preopt: unknown HBT physical pin $name/$port"
        }
      } else {
        set side [preopt_master_tier $master]
      }
      if {$side != 0} { dict lappend sides $side "$name/$port" }
    }
    if {[llength [dict get $sides 1]] && [llength [dict get $sides 2]]} {
      dict set state mixed [$net getName] $sides
    }
  }
  return $state
}

proc preopt_check_tier_invariants {before after} {
  set failures {}
  dict for {name old_tier} [dict get $before tiers] {
    if {[dict exists $after tiers $name]
        && [dict get $after tiers $name] != $old_tier} {
      lappend failures "unmanaged tier change: $name"
    }
  }
  dict for {name old_hbt} [dict get $before hbts] {
    if {![dict exists $after hbts $name]
        || [dict get $after hbts $name] ne $old_hbt} {
      lappend failures "HBT removed, resized, or moved: $name"
    }
  }
  if {[dict size [dict get $before hbts]] != [dict size [dict get $after hbts]]} {
    lappend failures "repair changed the number of HBTs"
  }
  dict for {name sides} [dict get $after mixed] {
    if {![dict exists $before mixed $name]} {
      lappend failures "new mixed-tier physical net: $name"
      continue
    }
    foreach side {1 2} {
      foreach pin [dict get $sides $side] {
        if {$pin ni [dict get $before mixed $name $side]} {
          lappend failures "new endpoint on mixed-tier physical net: $name $pin"
        }
      }
    }
  }
  if {[llength $failures]} {
    error "preopt tier-safety invariant failed ([llength $failures]): [join [lrange $failures 0 19] {; }]"
  }
}

load_design 4_cts.odb 4_cts.sdc \
  "Loading the LoL legal seed for pre-global-route optimization."
if {[info exists ::env(FRESH_LIBERTY_COVERAGE_SCRIPT)]} {
  source $::env(FRESH_LIBERTY_COVERAGE_SCRIPT)
  fresh_check_liberty "$::env(REPORTS_DIR)/repair_input_liberty"
}

set repair_tns [preopt_env_default PREOPT_REPAIR_TNS 100]
set max_passes [preopt_env_default PREOPT_MAX_PASSES 10000]

if {[info exists ::env(IDEAL_CLOCK)] && $::env(IDEAL_CLOCK) == 1} {
  unset_propagated_clock [all_clocks]
  foreach clock [all_clocks] {
    if {[$clock is_propagated]} { error "LoL repair requires ideal clocks" }
  }
  set_false_path -through rst_ni
  set_false_path -through reset_i
  set_false_path -through reset_l
  set_false_path -through p_clk_async_reset_i
} else {
  set_propagated_clock [all_clocks]
}

estimate_parasitics -placement

if {[info exists ::env(DONT_USE_CELLS)] && $::env(DONT_USE_CELLS) ne ""} {
  set_dont_use $::env(DONT_USE_CELLS)
}

# The old platform list banned every upper-die buffer, which forces a 2D
# resizer to insert a bottom-die buffer on an upper physical net. Permit
# the local counterparts for tier-safe repair, while preserving all other
# congestion-related exclusions. Set PREOPT_ALLOW_UPPER_BUFFERS=0 only if
# intentionally accepting that upper-die hold insertion may be unavailable.
if {[preopt_env_default PREOPT_ALLOW_UPPER_BUFFERS 1]} {
  set upper_buffers {}
  foreach cell [get_lib_cells -quiet {*BUF*_upper}] {
    set name [get_full_name $cell]
    if {[regexp {(^|/)(BUF_X[0-9]+|CLKBUF_X[0-9]+)_upper$} $name]} {
      lappend upper_buffers $cell
    }
  }
  if {[llength $upper_buffers]} {
    unset_dont_use $upper_buffers
    puts "pre_global_opt: enabled [llength $upper_buffers] upper-die buffer cells for tier-safe repair"
  }
}

set tier_before [preopt_tier_snapshot]
puts "pre_global_opt: input mixed-tier physical nets (including clock/control): [dict size [dict get $tier_before mixed]]"
foreach inst [[ord::get_db_block] getInsts] {
  if {[string match HBT_* [[$inst getMaster] getName]]} {
    $inst setDoNotTouch true
  }
}

puts { [pre_global_opt] before repair_design }
report_design_area
report_checks -path_delay max -fields {slew input_pin capacitance} -digits 3

puts "pre_global_opt: repair_timing -setup -repair_tns $repair_tns -max_passes $max_passes -skip_buffering -skip_gate_cloning -skip_last_gasp"
repair_timing -setup -repair_tns $repair_tns -max_passes $max_passes \
  -skip_buffering -skip_gate_cloning -skip_last_gasp -verbose

puts "pre_global_opt: repair_timing -hold -repair_tns $repair_tns -max_passes $max_passes -max_buffer_percent 0"
repair_timing -hold -repair_tns $repair_tns -max_passes $max_passes \
  -max_buffer_percent 0 -verbose

set tier_after [preopt_tier_snapshot]
preopt_check_tier_invariants $tier_before $tier_after
if {[info exists ::env(FRESH_LIBERTY_COVERAGE_SCRIPT)]} {
  fresh_check_liberty "$::env(REPORTS_DIR)/repair_output_liberty"
}
puts "pre_global_opt: tier/HBT mutation gate passed; remaining input mixed-tier physical nets: [dict size [dict get $tier_after mixed]]"

estimate_parasitics -placement
puts { [pre_global_opt] after repair }
report_design_area
report_checks -path_delay max -fields {slew input_pin capacitance} -digits 3
report_checks -path_delay min -fields {slew input_pin capacitance} -digits 3

set report_dir [preopt_env_default REPORTS_DIR reports]
set results_dir [preopt_env_default RESULTS_DIR results]
file mkdir $report_dir
set report_file "$report_dir/pre_global_opt.json"
set preopt_json [open $report_file w]
puts $preopt_json "{"
puts $preopt_json "  \"repair_tns_percent\": [preopt_json_number $repair_tns],"
puts $preopt_json "  \"max_passes\": [preopt_json_number $max_passes],"
puts $preopt_json "  \"tier_safety_invariants_passed\": true,"
puts $preopt_json "  \"input_mixed_tier_physical_nets\": [dict size [dict get $tier_before mixed]],"
puts $preopt_json "  \"output_mixed_tier_physical_nets\": [dict size [dict get $tier_after mixed]],"
puts $preopt_json "  \"hbt_count_preserved\": [dict size [dict get $tier_after hbts]],"
puts $preopt_json [format {  "commands": ["repair_timing -setup -repair_tns %s -max_passes %s -skip_buffering -skip_gate_cloning -skip_last_gasp -verbose", "repair_timing -hold -repair_tns %s -max_passes %s -max_buffer_percent 0 -verbose"]} $repair_tns $max_passes $repair_tns $max_passes]
puts $preopt_json "}"
close $preopt_json

write_db "$results_dir/preopt.odb"
write_def "$results_dir/preopt.def"
write_sdc "$results_dir/preopt.sdc"

puts { [pre_global_opt] wrote preopt.odb, preopt.def, preopt.sdc }
