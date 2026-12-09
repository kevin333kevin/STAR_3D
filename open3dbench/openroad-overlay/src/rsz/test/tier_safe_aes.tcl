# Real AES regression for the protected-HBT endpoint missed by the first
# tier-safety patch. Wrapper sets a private RESULTS_DIR with copied seed/SDC.
if {$::env(TIER_AES_MODE) eq "full_repair"} {
  set_debug_level RSZ remove_buffer 1
  source $::env(TIER_TREE)/flow/scripts_3D/lol_pre_route_opt.tcl
  puts "TIER_SAFE_AES_PASS full_repair"
} elseif {$::env(TIER_AES_MODE) eq "buffer_removal"} {
  foreach lib $::env(LIB_FILES) {read_liberty $lib}
  read_db $::env(RESULTS_DIR)/4_cts.odb
  read_sdc $::env(RESULTS_DIR)/4_cts.sdc
  source $::env(PLATFORM_DIR)/setRC.tcl
  estimate_parasitics -placement
  set block [ord::get_db_block]
  set hbt [$block findInst $::env(TIER_BOUNDARY_HBT)]
  set buffer [$block findInst $::env(TIER_BOUNDARY_BUFFER)]
  if {$hbt eq "NULL" || $buffer eq "NULL"} {error "reference endpoints missing"}
  set hbt_in [$hbt findITerm BOT]
  set hbt_net [$hbt_in getNet]
  if {[[$buffer findITerm Z] getNet] ne $hbt_net} {error "source graph differs from observed failure"}
  set old_name [$hbt_net getName]
  $hbt setDoNotTouch true
  set_debug_level RSZ remove_buffer 1
  remove_buffers [get_cells $::env(TIER_BOUNDARY_BUFFER)]
  if {[$block findInst $::env(TIER_BOUNDARY_BUFFER)] eq "NULL"} {error "buffer driving protected HBT was removed"}
  if {[[$hbt_in getNet] getName] ne $old_name} {error "HBT was reconnected"}
  puts "TIER_SAFE_AES_PASS buffer_removal: $::env(TIER_BOUNDARY_DESIGN) $::env(TIER_BOUNDARY_BUFFER) / $::env(TIER_BOUNDARY_HBT) preserved"
} else {
  error "unknown TIER_AES_MODE"
}
