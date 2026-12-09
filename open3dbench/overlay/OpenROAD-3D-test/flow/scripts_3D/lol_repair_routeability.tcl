# Repair only standard cells whose resized bounding box extends outside the
# placement rows/die.  This is a narrow post-repair_timing legalization guard
# for the two-tier LoL database: ordinary 2-D detailed placement cannot be used
# because bottom and upper tier cells intentionally share the same XY rows.
source $::env(SCRIPTS_DIR)/load.tcl

set input_db 4_cts.odb
set input_sdc 4_cts.sdc
if {[info exists ::env(LOL_ROUTEABILITY_DB)]} {
  set input_db $::env(LOL_ROUTEABILITY_DB)
}
if {[info exists ::env(LOL_ROUTEABILITY_SDC)]} {
  set input_sdc $::env(LOL_ROUTEABILITY_SDC)
}
set output_db "$::env(RESULTS_DIR)/preopt_routeable.odb"
set output_def "$::env(RESULTS_DIR)/preopt_routeable.def"
set report_file "$::env(REPORTS_DIR)/preopt_routeability.json"

load_design $input_db $input_sdc \
  "Loading repaired LoL checkpoint for tier-aware routeability legalization."

proc routeability_tier {inst} {
  set master_name [[ $inst getMaster] getName]
  if {[string match "*_upper" $master_name]} {
    return upper
  }
  if {[string match "*_bottom" $master_name]} {
    return bottom
  }
  return ""
}

proc routeability_abs {value} {
  if {$value < 0} {
    return [expr {-$value}]
  }
  return $value
}

proc routeability_aligned_candidate {gap_lo gap_hi width origin spacing old_x} {
  set first_k [expr {int(ceil(double($gap_lo - $origin) / $spacing))}]
  set last_k [expr {int(floor(double($gap_hi - $width - $origin) / $spacing))}]
  if {$first_k > $last_k} {
    return ""
  }
  set old_k [expr {int(round(double($old_x - $origin) / $spacing))}]
  if {$old_k < $first_k} {
    set old_k $first_k
  }
  if {$old_k > $last_k} {
    set old_k $last_k
  }
  return [expr {$origin + $old_k * $spacing}]
}

set block [ord::get_db_block]
set die [$block getDieArea]
set die_xlo [$die xMin]
set die_ylo [$die yMin]
set die_xhi [$die xMax]
set die_yhi [$die yMax]

# Cache occupied X intervals by tier and row origin.  A target is filtered out
# by name when its candidate gaps are evaluated.
set occupied [dict create]
set offenders {}
foreach inst [$block getInsts] {
  set tier [routeability_tier $inst]
  if {$tier eq ""} {
    continue
  }
  set box [$inst getBBox]
  set key "$tier:[$box yMin]"
  dict lappend occupied $key \
    [list [$box xMin] [$box xMax] [$inst getName]]
  # FIRM SRAM/macros can intentionally extend outside the standard-cell row
  # envelope and OpenDB does not permit moving them here.  Keep their occupied
  # interval in the gap map, but never classify a block as a repair target.
  if {![$inst isBlock]
      && ([$box xMin] < $die_xlo || [$box yMin] < $die_ylo
          || [$box xMax] > $die_xhi || [$box yMax] > $die_yhi)} {
    lappend offenders $inst
  }
}

set moves {}
foreach target $offenders {
  set target_name [$target getName]
  set tier [routeability_tier $target]
  set target_box [$target getBBox]
  set old_x [$target_box xMin]
  set old_y [$target_box yMin]
  set width [$target_box getDX]
  set height [$target_box getDY]
  set best_found 0
  set best_cost 0
  set best_x 0
  set best_y 0

  foreach row [$block getRows] {
    set row_box [$row getBBox]
    set row_xlo [expr {max($die_xlo, [$row_box xMin])}]
    set row_xhi [expr {min($die_xhi, [$row_box xMax])}]
    set row_y [$row_box yMin]
    if {$row_y < $die_ylo || $row_y + $height > $die_yhi} {
      continue
    }
    set origin [lindex [$row getOrigin] 0]
    set spacing [$row getSpacing]
    set intervals {}
    set key "$tier:$row_y"
    if {[dict exists $occupied $key]} {
      foreach interval [dict get $occupied $key] {
        if {[lindex $interval 2] ne $target_name} {
          lappend intervals $interval
        }
      }
    }
    set intervals [lsort -integer -index 0 $intervals]
    set cursor $row_xlo
    foreach interval $intervals {
      set interval_lo [lindex $interval 0]
      set interval_hi [lindex $interval 1]
      if {$interval_lo > $cursor} {
        set candidate [routeability_aligned_candidate \
          $cursor $interval_lo $width $origin $spacing $old_x]
        if {$candidate ne ""} {
          set cost [expr {[routeability_abs [expr {$candidate - $old_x}]]
                          + [routeability_abs [expr {$row_y - $old_y}]]}]
          if {!$best_found || $cost < $best_cost} {
            set best_found 1
            set best_cost $cost
            set best_x $candidate
            set best_y $row_y
          }
        }
      }
      if {$interval_hi > $cursor} {
        set cursor $interval_hi
      }
    }
    if {$cursor < $row_xhi} {
      set candidate [routeability_aligned_candidate \
        $cursor $row_xhi $width $origin $spacing $old_x]
      if {$candidate ne ""} {
        set cost [expr {[routeability_abs [expr {$candidate - $old_x}]]
                        + [routeability_abs [expr {$row_y - $old_y}]]}]
        if {!$best_found || $cost < $best_cost} {
          set best_found 1
          set best_cost $cost
          set best_x $candidate
          set best_y $row_y
        }
      }
    }
  }

  if {!$best_found} {
    error "No tier-aware legal site for out-of-die instance $target_name"
  }
  $target setLocation $best_x $best_y
  lappend moves [list $target_name $tier $old_x $old_y $best_x $best_y $width $height]
  puts "routeability: moved $target_name ($tier) from ($old_x,$old_y) to ($best_x,$best_y)"
}

file mkdir $::env(RESULTS_DIR)
file mkdir $::env(REPORTS_DIR)
write_db $output_db
write_def $output_def

set stream [open $report_file w]
puts $stream "{"
puts $stream "  \"schema_version\": 1,"
puts $stream "  \"status\": \"ok\","
puts $stream "  \"policy\": \"move only resized tier cells whose bbox is outside the die; preserve master and choose nearest unoccupied same-tier row site\","
puts $stream "  \"moved_count\": [llength $moves],"
puts $stream "  \"moves\": \["
set index 0
foreach move $moves {
  incr index
  lassign $move name tier old_x old_y new_x new_y width height
  set comma ","
  if {$index == [llength $moves]} {
    set comma ""
  }
  puts $stream "    {\"instance\": \"$name\", \"tier\": \"$tier\", \"old_x\": $old_x, \"old_y\": $old_y, \"new_x\": $new_x, \"new_y\": $new_y, \"width\": $width, \"height\": $height}$comma"
}
puts $stream "  \]"
puts $stream "}"
close $stream
