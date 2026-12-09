# Minimal, read-only OpenDB inventory exporter used by the search boundary.
# It emits geometry/topology from the current pre-route database only.  Names
# are UTF-8 hex so Tcl quoting cannot change the graph.
proc hx {s} { return [binary encode hex [encoding convertto utf-8 $s]] }
proc out {fields} { puts $::INV_FH [join $fields "\t"]; flush $::INV_FH }
proc box_values {box} {
  if {[llength $box] == 4 && [string is integer -strict [lindex $box 0]]} { return $box }
  return [list [$box xMin] [$box yMin] [$box xMax] [$box yMax]]
}

proc dump_inventory {} {
  set b [ord::get_db_block]
  set core [$b getCoreArea]
  out [list NORMALIZE_BEGIN]
  out [list TECH_GRID [[[ord::get_db] getTech] getManufacturingGrid]]
  out [list M [$b getDbUnitsPerMicron] [$core xMin] [$core yMin] [$core xMax] [$core yMax]]
  foreach master_name {HBT_BOTIN HBT_TOPIN} {
    set master [[ord::get_db] findMaster $master_name]
    if {$master eq "NULL"} { continue }
    out [concat [list D [hx $master_name] [$master getWidth] [$master getHeight]] [$master getOrigin]]
    foreach pin [$master getMTerms] {
      out [list E [hx $master_name] [hx [$pin getName]] [$pin getIoType]]
      foreach mpin [$pin getMPins] {
        foreach shape [$mpin getGeometry] {
          set layer [$shape getTechLayer]
          if {$layer eq "NULL"} {
            out [list HS_UNKNOWN [hx $master_name] [hx [$pin getName]]]
            continue
          }
          out [list HS [hx $master_name] [hx [$pin getName]] [hx [$layer getName]] [$shape xMin] [$shape yMin] [$shape xMax] [$shape yMax]]
        }
      }
    }
  }
  foreach inst [$b getInsts] {
    set master [$inst getMaster]
    set master_name [$master getName]
    set box [box_values [$inst getBBox]]
    lassign $box bx0 by0 bx1 by1
    lassign [$inst getLocation] x y
    set module ""
    if {[$inst getModule] ne "NULL"} { set module [[$inst getModule] getName] }
    set seq 0
    catch { set seq [$master isSequential] }
    if {!$seq && [regexp -nocase {(dff|sdff|dffrs|latch|lat|dlh|dll)} $master_name]} { set seq 1 }
    set block 0
    catch { set block [$master isBlock] }
    set inst_name [$inst getName]
    set master_name [$master getName]
    set master_type [$master getType]
    set orient [$inst getOrient]
    set placement_status [$inst getPlacementStatus]
    set dont_touch [$inst isDoNotTouch]
    set record [list I]
    lappend record [hx $inst_name]
    lappend record [hx $master_name]
    lappend record $master_type $bx0 $by0 $bx1 $by1 $x $y $orient $placement_status [hx $module] $dont_touch
    out $record
    out [list Q [hx [$inst getName]] $seq $block]
    if {[string match -nocase "*hbt*" [$master getName]]} {
      foreach pin [$inst getITerms] {
        set net ""
        if {[$pin getNet] ne "NULL"} { set net [[$pin getNet] getName] }
        set pin_name [[$pin getMTerm] getName]
        set pin_io [$pin getIoType]
        set h_record [list H [hx $inst_name] [hx $pin_name] $pin_io [hx $net]]
        out $h_record
      }
    }
  }
  foreach row [$b getRows] {
    set box [box_values [$row getBBox]]
    lassign $box bx0 by0 bx1 by1
    lassign [$row getOrigin] ox oy
    set row_name [$row getName]
    set spacing [$row getSpacing]
    set r_record [list R]
    lappend r_record [hx $row_name] $bx0 $by0 $bx1 $by1 $ox $oy $spacing
    out $r_record
  }
  foreach bterm [$b getBTerms] {
    foreach bpin [$bterm getBPins] {
      foreach box [$bpin getBoxes] {
        set layer [$box getTechLayer]
        if {$layer ne "NULL"} {
          set l_record [list L]
          lappend l_record [hx [$bterm getName]] [hx [$layer getName]] [$layer getRoutingLevel]
          lappend l_record [$box xMin] [$box yMin] [$box xMax] [$box yMax]
          out $l_record
        }
      }
    }
  }
  foreach net [$b getNets] {
    if {[$net getSigType] in {POWER GROUND}} { continue }
    set wire [$net getWire]
    out [list W [hx [$net getName]] [expr {$wire ne "NULL"}]]
    set n_record [list N]
    lappend n_record [hx [$net getName]] [$net getSigType]
    out $n_record
    foreach pin [$net getITerms] {
      set p_record [list P I [$pin getIoType]]
      lappend p_record [hx [[$pin getInst] getName]] [hx [[$pin getMTerm] getName]]
      out $p_record
    }
    foreach pin [$net getBTerms] {
      set p_record [list P B [$pin getIoType] [hx [$pin getName]]]
      out $p_record
    }
  }
  set die [$b getDieArea]
  set die_record [list DIE [$die xMin] [$die yMin] [$die xMax] [$die yMax]]
  out $die_record
  foreach row [$b getRows] {
    set site [$row getSite]
    set box [box_values [$row getBBox]]
    lassign $box bx0 by0 bx1 by1
    lassign [$row getOrigin] ox oy
    set row_record [list ROW]
    lappend row_record [hx [$row getName]] [hx [$site getName]] $bx0 $by0 $bx1 $by1 $ox $oy
    lappend row_record [$row getSpacing] [$row getOrient] [$site getWidth] [$site getHeight]
    lappend row_record [$site getSymmetryX] [$site getSymmetryY] [$site getSymmetryR90]
    out $row_record
  }
  # Paired tier masters may be available in the native DB without having an
  # existing instance. Export the complete physical model catalog used by
  # findMaster/swapMaster so eligibility does not depend on current use.
  set master_names [dict create]
  foreach lib [[ord::get_db] getLibs] {
    foreach master [$lib getMasters] {
      dict set master_names [$master getName] 1
    }
  }
  foreach name [lsort [dict keys $master_names]] {
    set master [[ord::get_db] findMaster $name]
    set site [$master getSite]
    set site_name ""
    if {$site ne "NULL"} { set site_name [$site getName] }
    set seq 0
    catch { set seq [$master isSequential] }
    if {!$seq && [regexp -nocase {(dff|sdff|dffrs|latch|lat|dlh|dll)} $name]} { set seq 1 }
    set block 0
    catch { set block [$master isBlock] }
    set master_record [list MASTER]
    lappend master_record [hx $name] [$master getWidth] [$master getHeight] [hx $site_name]
    lappend master_record [$master getSymmetryX] [$master getSymmetryY] [$master getSymmetryR90] $seq $block
    out $master_record
    foreach pin [$master getMTerms] {
      out [list E [hx $name] [hx [$pin getName]] [$pin getIoType]]
    }
  }
  out [list NORMALIZE_END]
}


proc dump_target_inventory {path} {
  file mkdir [file dirname $path]
  set ::INV_FH [open $path {WRONLY CREAT EXCL}]
  dump_inventory
  foreach lib [[ord::get_db] getLibs] {
    foreach master [$lib getMasters] {
      out [concat [list TARGET_MASTER [hx [$master getName]] [$master getType]] [$master getOrigin]]
      foreach pin [$master getMTerms] {
        out [list TARGET_PIN [hx [$master getName]] [hx [$pin getName]] [$pin getIoType] [$pin getSigType]]
        foreach mpin [$pin getMPins] {
          foreach shape [$mpin getGeometry] {
            set layer [$shape getTechLayer]
            if {$layer ne "NULL"} {
              out [list TARGET_PIN_GEOM [hx [$master getName]] [hx [$pin getName]] [hx [$layer getName]] [$shape xMin] [$shape yMin] [$shape xMax] [$shape yMax]]
            }
          }
        }
      }
    }
  }
  foreach inst [[ord::get_db_block] getInsts] {
    foreach pin [$inst getITerms] {
      set net ""
      if {[$pin getNet] ne "NULL"} { set net [[$pin getNet] getName] }
      out [list ITERM [hx [$inst getName]] [hx [[$pin getMTerm] getName]] [$pin getIoType] [$pin getSigType] [hx $net]]
    }
    if {[_or_is_split_buffer_name [$inst getName]]} {
      out [list TARGET_PROTECTED [hx [$inst getName]] split_buffer_identity]
    }
  }
  # OpenSTA displays bracketed identifiers without the OpenDB DEF escapes.
  # Export the native object conversion as an explicit reversible name map.
  foreach cell [get_cells -hierarchical *] {
    set inst [sta::sta_to_db_inst $cell]
    if {$inst ne "NULL"} { out [list TARGET_INSTANCE_NAME [hx [get_full_name $cell]] [hx [$inst getName]]] }
  }
  foreach port [get_ports *] {
    set term [sta::sta_to_db_port $port]
    if {$term ne "NULL"} { out [list TARGET_PORT_NAME [hx [get_full_name $port]] [hx [$term getName]]] }
  }
  close $::INV_FH
}
