# Read-only semantic snapshot beyond the production inventory's public schema.
# Object IDs and typed custom properties make lost attributes observable.
proc native_fixture_state {path} {
  set stream [open $path {WRONLY CREAT EXCL}]
  set bindings [dict create]
  foreach cell [get_cells -hierarchical *] {
    set inst [sta::sta_to_db_inst $cell]
    if {$inst ne "NULL"} { dict set bindings [$inst getName] $cell }
  }
  set block [ord::get_db_block]
  foreach inst [$block getInsts] {
    set name [$inst getName]
    set liberty ""
    if {[dict exists $bindings $name]} {
      set model [[dict get $bindings $name] liberty_cell]
      if {$model ne "NULL"} { set liberty [$model name] }
    }
    set module ""
    if {[$inst getModule] ne "NULL"} { set module [[$inst getModule] getName] }
    set record [list INSTANCE [hx $name] [$inst getId] [hx [[$inst getMaster] getName]] \
        [[$inst getMaster] getType] {*}[ $inst getLocation] [$inst getOrient] \
        [$inst getPlacementStatus] [$inst isDoNotTouch] [hx $module] \
        [hx [odb::dbProperty_writeProperties $inst]] [hx $liberty]]
    puts $stream [join $record "\t"]
    foreach term [$inst getITerms] {
      set net ""
      if {[$term getNet] ne "NULL"} { set net [[$term getNet] getName] }
      puts $stream [join [list EDGE [hx $name] [hx [[$term getMTerm] getName]] \
          [$term getId] [$term getIoType] [$term getSigType] [hx $net] \
          [hx [odb::dbProperty_writeProperties $term]]] "\t"]
    }
  }
  foreach net [$block getNets] {
    puts $stream [join [list NET [hx [$net getName]] [$net getId] [$net getSigType] \
        [$net isDoNotTouch] [hx [odb::dbProperty_writeProperties $net]]] "\t"]
  }
  foreach term [$block getBTerms] {
    set net ""
    if {[$term getNet] ne "NULL"} { set net [[$term getNet] getName] }
    puts $stream [join [list PORT [hx [$term getName]] [$term getId] [$term getIoType] \
        [$term getSigType] [hx $net] [hx [odb::dbProperty_writeProperties $term]]] "\t"]
  }
  close $stream
}
