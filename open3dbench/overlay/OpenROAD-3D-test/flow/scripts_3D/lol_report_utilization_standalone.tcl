# Read-only geometry report for a generated LoL seed.  The caller supplies
# LOL_UTIL_DB, avoiding any Makefile state or design-specific environment.
read_db $::env(LOL_UTIL_DB)
set block [ord::get_db_block]
set core [$block getCoreArea]
set core_area [expr double([$core dx]) * double([$core dy])]
set bottom_area 0
set upper_area 0
set bottom_count 0
set upper_count 0
set unknown_area 0
set unknown_count 0
foreach inst [$block getInsts] {
  set master [$inst getMaster]
  set name [$master getName]
  set area [expr [$master getWidth] * [$master getHeight]]
  if {[string match "*_bottom" $name]} {
    set bottom_area [expr $bottom_area + $area]
    incr bottom_count
  } elseif {[string match "*_upper" $name]} {
    set upper_area [expr $upper_area + $area]
    incr upper_count
  } elseif {![string match "*HBT*" [string toupper $name]]} {
    set unknown_area [expr $unknown_area + $area]
    incr unknown_count
  }
}
puts [format "LOL_UTIL core_area=%g bottom_area=%g bottom_util=%.9f upper_area=%g upper_util=%.9f unknown_area=%g bottom_count=%d upper_count=%d unknown_count=%d" \
  $core_area $bottom_area [expr $bottom_area / $core_area] \
  $upper_area [expr $upper_area / $core_area] $unknown_area \
  $bottom_count $upper_count $unknown_count]
