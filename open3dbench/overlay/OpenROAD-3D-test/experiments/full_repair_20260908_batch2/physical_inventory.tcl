# Read/modify only the database selected by the Python transaction wrapper.
# All names in the transport are UTF-8 hex, avoiding Tcl/name quoting ambiguity.
# Use all CPUs allocated to this helper container for inventory and placement readback.
if {[llength [info commands set_thread_count]] > 0} {
  set _thread_limit [string trim [exec nproc]]
  if {[file exists "/sys/fs/cgroup/cpu.max"]} {
    set _quota_file [open "/sys/fs/cgroup/cpu.max" r]
    lassign [split [gets $_quota_file]] _cpu_quota _cpu_period
    close $_quota_file
    if {$_cpu_quota ne "max" && [string is integer -strict $_cpu_quota] &&
        [string is integer -strict $_cpu_period] && $_cpu_period > 0} {
      set _quota_threads [expr {($_cpu_quota + $_cpu_period - 1) / $_cpu_period}]
      if {$_quota_threads > 0 && $_quota_threads < $_thread_limit} {
        set _thread_limit $_quota_threads
      }
    }
  } elseif {[file exists "/sys/fs/cgroup/cpu/cpu.cfs_quota_us"] &&
            [file exists "/sys/fs/cgroup/cpu/cpu.cfs_period_us"]} {
    set _quota_file [open "/sys/fs/cgroup/cpu/cpu.cfs_quota_us" r]
    set _cpu_quota [string trim [gets $_quota_file]]
    close $_quota_file
    set _period_file [open "/sys/fs/cgroup/cpu/cpu.cfs_period_us" r]
    set _cpu_period [string trim [gets $_period_file]]
    close $_period_file
    if {$_cpu_quota > 0 && $_cpu_period > 0} {
      set _quota_threads [expr {($_cpu_quota + $_cpu_period - 1) / $_cpu_period}]
      if {$_quota_threads > 0 && $_quota_threads < $_thread_limit} {
        set _thread_limit $_quota_threads
      }
    }
  }
  set_thread_count $_thread_limit
}
proc hx {s} { return [binary encode hex [encoding convertto utf-8 $s]] }
proc unhex {s} { return [encoding convertfrom utf-8 [binary decode hex $s]] }
proc get_inst {name} {
  set obj [[ord::get_db_block] findInst $name]
  if {$obj eq "NULL"} { error "Missing instance: $name" }
  return $obj
}
proc get_net {name} {
  set obj [[ord::get_db_block] findNet $name]
  if {$obj eq "NULL"} { error "Missing net: $name" }
  return $obj
}
proc dump_inventory {} {
  set b [ord::get_db_block]
  set c [$b getCoreArea]
  puts "NORMALIZE_BEGIN"
  puts [join [list M [$b getDbUnitsPerMicron] [$c xMin] [$c yMin] [$c xMax] [$c yMax]] "\t"]
  foreach master_name {HBT_BOTIN HBT_TOPIN} {
    set master [[ord::get_db] findMaster $master_name]
    if {$master eq "NULL"} { continue }
    puts [join [list D [hx $master_name] [$master getWidth] [$master getHeight]] "\t"]
    foreach pin [$master getMTerms] {
      puts [join [list E [hx $master_name] [hx [$pin getName]] [$pin getIoType]] "\t"]
    }
  }
  foreach inst [$b getInsts] {
    set master [$inst getMaster]
    set box [$inst getBBox]
    lassign [$inst getLocation] x y
    set module ""
    if {[$inst getModule] ne "NULL"} {set module [[$inst getModule] getName]}
    puts [join [list I [hx [$inst getName]] [hx [$master getName]] [$master getType] [$box xMin] [$box yMin] [$box xMax] [$box yMax] $x $y [$inst getOrient] [$inst getPlacementStatus] [hx $module] [$inst isDoNotTouch]] "\t"]
    if {[string match -nocase "*hbt*" [$master getName]]} {
      foreach p [$inst getITerms] {
        set net ""
        if {[$p getNet] ne "NULL"} {set net [[$p getNet] getName]}
        puts [join [list H [hx [$inst getName]] [hx [[$p getMTerm] getName]] [$p getIoType] [hx $net]] "\t"]
      }
    }
  }
  foreach row [$b getRows] {
    set box [$row getBBox]
    lassign [$row getOrigin] ox oy
    puts [join [list R [hx [$row getName]] [$box xMin] [$box yMin] [$box xMax] [$box yMax] $ox $oy [$row getSpacing]] "\t"]
  }
  foreach p [$b getBTerms] {
    foreach bp [$p getBPins] {
      foreach box [$bp getBoxes] {
        set layer [$box getTechLayer]
        if {$layer ne "NULL"} {
          puts [join [list L [hx [$p getName]] [hx [$layer getName]] [$layer getRoutingLevel] [$box xMin] [$box yMin] [$box xMax] [$box yMax]] "\t"]
        }
      }
    }
  }
  foreach net [$b getNets] {
    if {[$net getSigType] in {POWER GROUND}} {continue}
    puts [join [list N [hx [$net getName]] [$net getSigType]] "\t"]
    foreach p [$net getITerms] {
      puts [join [list P I [$p getIoType] [hx [[$p getInst] getName]] [hx [[$p getMTerm] getName]]] "\t"]
    }
    foreach p [$net getBTerms] {
      puts [join [list P B [$p getIoType] [hx [$p getName]]] "\t"]
    }
  }
  set die [$b getDieArea]
  puts [join [list DIE [$die xMin] [$die yMin] [$die xMax] [$die yMax]] "\t"]
  foreach row [$b getRows] {
    set site [$row getSite]
    set box [$row getBBox]
    lassign [$row getOrigin] ox oy
    puts [join [list ROW [hx [$row getName]] [hx [$site getName]] [$box xMin] [$box yMin] [$box xMax] [$box yMax] $ox $oy [$row getSpacing] [$row getOrient] [$site getWidth] [$site getHeight] [$site getSymmetryX] [$site getSymmetryY] [$site getSymmetryR90]] "\t"]
  }
  set seen [dict create]
  foreach inst [$b getInsts] {
    set master [$inst getMaster]
    set name [$master getName]
    if {[dict exists $seen $name]} {continue}
    dict set seen $name 1
    set site [$master getSite]
    set sn ""
    if {$site ne "NULL"} {set sn [$site getName]}
    puts [join [list MASTER [hx $name] [$master getWidth] [$master getHeight] [hx $sn] [$master getSymmetryX] [$master getSymmetryY] [$master getSymmetryR90]] "\t"]
  }
  puts "NORMALIZE_END"
}

read_db $::env(NORMALIZE_INPUT)
if {$::env(NORMALIZE_ACTION) eq "apply"} {
  source $::env(NORMALIZE_PLAN)
  write_db $::env(NORMALIZE_OUTPUT)
} elseif {$::env(NORMALIZE_ACTION) ne "dump"} {
  error "Unknown NORMALIZE_ACTION"
}
dump_inventory
