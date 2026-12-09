# Evaluator-only literal-name adapter and loaded-signal annotation gate.
# Same numerical convention as the established BP baseline adapter.
namespace eval spef_guard { variable policy literal_names_loaded_rc_v1 }

proc spef_guard::literal {token} {
  set result ""
  for {set i 0} {$i < [string length $token]} {incr i} {
    set char [string index $token $i]
    if {$char eq "\\"} {
      incr i
      if {$i == [string length $token]} { error "Trailing SPEF escape" }
      set char [string index $token $i]
      if {$char in {"|" "\[" "\]" "\\"}} { append result "\\" }
    }
    append result $char
  }
  return $result
}

proc spef_guard::read_checked {input output_dir} {
  variable policy
  set block [ord::get_db_block]
  set top [$block getTopModule]
  if {$top eq "NULL" || [llength [$top getModInsts]]} {
    error "Literal SPEF adapter requires an explicit flat top module"
  }
  set names [dict create]
  set masters [dict create]
  foreach inst [$block getInsts] {
    set module [$inst getModule]
    if {$module ne $top && $module ne "NULL"} { error "Actual child hierarchy is unsupported" }
    set master [$inst getMaster]
    set sta_inst [sta::find_instance [$inst getName]]
    if {$sta_inst eq "NULL"} { error "Exact flat STA instance missing: [$inst getName]" }
    set model [$sta_inst liberty_cell]
    if {$model eq "NULL" || [$model name] ne [$master getName]} {
      error "Exact Liberty model mismatch: [$inst getName]"
    }
    dict set masters $master 1
  }
  foreach objects [list [$block getInsts] [$block getNets] [$block getBTerms] [dict keys $masters]] {
    foreach obj $objects {
      set name [$obj getName]
      if {[string first "|" $name] >= 0} { error "Literal separator collides with DB name: $name" }
    }
  }
  foreach objects [list [$block getInsts] [$block getNets] [$block getBTerms]] {
    foreach obj $objects { dict set names [$obj getName] 1 }
  }
  foreach master [dict keys $masters] {
    foreach pin [$master getMTerms] {
      if {[string first "|" [$pin getName]] >= 0} { error "Literal separator collides with master pin" }
    }
  }
  # Decode only for validation; never edit NAME_MAP tokens or numerical RC.
  set src [open $input r]
  set in_names 0
  set ids [dict create]
  set decoded [dict create]
  try {
    while {[gets $src line] >= 0} {
      if {$line eq "*NAME_MAP"} { set in_names 1; continue }
      if {$in_names && [regexp {^\*(PORTS|D_NET)} $line]} { break }
      if {!$in_names || [string trim $line] eq ""} { continue }
      if {![regexp {^\*([0-9]+)\s+(\S+)\s*$} $line -> id token]} { error "Malformed SPEF NAME_MAP entry" }
      set value [literal $token]
      if {[string first "|" $token] >= 0 || [dict exists $ids $id] ||
          [dict exists $decoded $value] || ![dict exists $names $value]} {
        error "Unresolved or ambiguous SPEF NAME_MAP: $line"
      }
      dict set ids $id 1
      dict set decoded $value 1
    }
  } finally { close $src }
  if {![dict size $ids]} { error "Explicit nonempty SPEF NAME_MAP required" }
  set derived [file join $output_dir literal_names.spef]
  set src [open $input rb]
  set dst [open $derived {WRONLY CREAT EXCL}]
  fconfigure $dst -translation binary -encoding binary
  try {
    set header [read $src 65536]
    if {[regexp -all -line {^\*DIVIDER [^\r\n]+} $header] != 1 ||
        ![regexp -indices -line {^\*DIVIDER ([/|])\r?$} $header whole divider]} {
      error "Expected exactly one supported SPEF DIVIDER in header"
    }
    set offset [lindex $divider 0]
    set original [string index $header $offset]
    set changed [expr {$original ne "|"}]
    puts -nonewline $dst [string replace $header $offset $offset |]
    fcopy $src $dst
  } finally { close $src; close $dst }
  set saved $::hierarchy_separator
  if {$saved ne "/"} { error "Unexpected pre-read hierarchy separator" }
  set_hierarchy_separator {|}
  try { read_spef $derived } finally { set_hierarchy_separator $saved }
  set fh [open [file join $output_dir spef_namespace_adapter.tsv] {WRONLY CREAT EXCL}]
  puts $fh "policy\t$policy"
  puts $fh "name_map_entries\t[dict size $ids]"
  puts $fh "changed_header_bytes\t$changed"
  puts $fh "divider_during\t|"
  puts $fh "divider_restored\t$::hierarchy_separator"
  puts $fh "flat_instance_count\t[llength [$block getInsts]]"
  close $fh
}

proc spef_guard::check_annotation {output_dir} {
  variable policy
  set report [file join $output_dir parasitic_annotation.rpt]
  report_parasitic_annotation -report_unannotated > $report
  set fh [open $report r]
  set text [read $fh]
  close $fh
  set section ""
  set expected [dict create]
  set drivers {}
  set partial 0
  set partial_loads [dict create]
  set current_driver ""
  foreach line [split $text "\n"] {
    if {[regexp {^Found ([0-9]+) (partially )?unannotated drivers\.$} $line -> count qualifier]} {
      set section [expr {$qualifier eq "" ? "unannotated" : "partial"}]
      if {[dict exists $expected $section]} { error "Duplicate annotation report section" }
      dict set expected $section $count
    } elseif {[string trim $line] ne ""} {
      if {$section eq "unannotated"} { lappend drivers [string trim $line] } elseif {$section eq "partial"} {
        if {![string match "  *" $line]} {
          incr partial
          set current_driver [string trim $line]
          if {[dict exists $partial_loads $current_driver]} { error "Duplicate partially annotated driver" }
          dict set partial_loads $current_driver {}
        } else {
          if {$current_driver eq ""} { error "Partial load precedes driver" }
          dict lappend partial_loads $current_driver [string trim $line]
        }
      } else { error "Unexpected annotation report content" }
    }
  }
  if {![dict exists $expected unannotated] || ![dict exists $expected partial] ||
      [dict get $expected unannotated] != [llength $drivers] || [dict get $expected partial] != $partial} {
    error "Incomplete annotation report"
  }
  set block [ord::get_db_block]
  set partial_nets [dict create]
  set missing_nodes [dict create]
  dict for {name loads} $partial_loads {
    set terminal [resolve_terminal $block $name]
    if {$terminal eq "NULL" || [$terminal getNet] eq "NULL" || ![llength $loads]} {
      error "Unresolved partial driver or missing load details: $name"
    }
    set net [$terminal getNet]
    dict set partial_nets [$net getName] 1
    foreach load $loads {
      set load_pin [resolve_terminal $block $load]
      if {$load_pin eq "NULL" || [$load_pin getNet] ne $net} {
        error "Unresolved or wrong-net partial load: $load"
      }
      dict set missing_nodes $load 1
    }
  }
  set clocks [dict create]
  # TaiWei clocks are propagated. A missing loaded clock must not be
  # excused as an ideal clock; the original parser/limited bound is retained.
  set any_propagated 0
  foreach clock [all_clocks] { if {[$clock is_propagated]} { set any_propagated 1 } }
  if {!$any_propagated} {
    foreach net [sta::find_all_clk_nets] { dict set clocks [$net getName] 1 }
  }
  set counts [dict create no_load 0 ideal_clock_with_loads 0 signal_with_loads 0 unresolved 0]
  set detail [open [file join $output_dir unannotated_classification.tsv] {WRONLY CREAT EXCL}]
  puts $detail "driver_hex\tnet_hex\tclass\tload_count"
  foreach name $drivers {
    set terminal [$block findBTerm $name]
    if {$terminal eq "NULL"} {
      set cut [string last / $name]
      if {$cut >= 0} {
        set inst [$block findInst [string range $name 0 [expr {$cut-1}]]]
        if {$inst ne "NULL"} { set terminal [$inst findITerm [string range $name [expr {$cut+1}] end]] }
      }
    }
    set category unresolved
    set net_name ""
    set loads 0
    if {$terminal ne "NULL"} {
      set net [$terminal getNet]
      if {$net ne "NULL"} {
        set net_name [$net getName]
        foreach pin [$net getITerms] {
          if {$pin ne $terminal && [[$pin getMTerm] getIoType] in {INPUT INOUT}} { incr loads }
        }
        foreach pin [$net getBTerms] {
          if {$pin ne $terminal && [$pin getIoType] in {OUTPUT INOUT}} { incr loads }
        }
        set category [expr {$loads == 0 ? "no_load" : ([dict exists $clocks $net_name] ? "ideal_clock_with_loads" : "signal_with_loads")}]
      } else {
        # A resolved native terminal with no net has no RC load. TaiWei
        # intentionally leaves CTS dummy-load buffer outputs unconnected.
        # Missing terminal names remain unresolved and fail this audit.
        set category no_load
      }
    }
    dict incr counts $category
    puts $detail "[binary encode hex $name]\t[binary encode hex $net_name]\t$category\t$loads"
  }
  close $detail
  set complete [expr {$partial == 0 && [dict get $counts signal_with_loads] == 0 && [dict get $counts unresolved] == 0}]
  set max_nets 0
  set max_loads 0
  if {[info exists ::env(SPEF_MAX_PARTIAL_NETS)]} { set max_nets $::env(SPEF_MAX_PARTIAL_NETS) }
  if {[info exists ::env(SPEF_MAX_MISSING_LOADS)]} { set max_loads $::env(SPEF_MAX_MISSING_LOADS) }
  if {![string is integer -strict $max_nets] || ![string is integer -strict $max_loads] ||
      $max_nets < 0 || $max_nets > 1 || $max_loads < 0 || $max_loads > 8} {
    error "Limited-RC policy exceeds the explicitly authorized 1-net/8-load bound"
  }
  set limited [expr {!$complete && $partial > 0 && [dict size $partial_nets] <= $max_nets &&
      [dict size $missing_nodes] <= $max_loads && [dict get $counts signal_with_loads] == 0 && [dict get $counts unresolved] == 0}]
  set accepted [expr {$complete || $limited}]
  set fh [open [file join $output_dir rc_annotation_coverage.tsv] {WRONLY CREAT EXCL}]
  puts $fh "policy\t$policy"
  puts $fh "unannotated_drivers\t[llength $drivers]"
  puts $fh "partially_unannotated_drivers\t$partial"
  dict for {key value} $counts { puts $fh "$key\t$value" }
  puts $fh "loaded_signal_coverage_complete\t$complete"
  puts $fh "partially_unannotated_nets\t[dict size $partial_nets]"
  puts $fh "unannotated_load_nodes\t[dict size $missing_nodes]"
  puts $fh "max_partial_nets\t$max_nets"
  puts $fh "max_missing_load_nodes\t$max_loads"
  puts $fh "limited_missing_accepted\t$limited"
  puts $fh "accepted_under_policy\t$accepted"
  set net_hex {}
  foreach name [dict keys $partial_nets] { lappend net_hex [binary encode hex $name] }
  puts $fh "partial_net_names_hex\t[join $net_hex ,]"
  close $fh
  if {!$accepted} { error "Loaded-signal parasitic annotation incomplete: $counts partial=$partial" }
}

proc spef_guard::resolve_terminal {block name} {
  set terminal [$block findBTerm $name]
  if {$terminal eq "NULL"} {
    set cut [string last / $name]
    if {$cut >= 0} {
      set inst [$block findInst [string range $name 0 [expr {$cut-1}]]]
      if {$inst ne "NULL"} { set terminal [$inst findITerm [string range $name [expr {$cut+1}] end]] }
    }
  }
  return $terminal
}
