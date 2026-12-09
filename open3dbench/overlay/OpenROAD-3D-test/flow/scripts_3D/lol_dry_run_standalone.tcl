# Read-only candidate inspection for a generated LoL seed.
read_db $::env(LOL_DRY_DB)
read_sdc $::env(LOL_DRY_SDC)
estimate_parasitics -placement
detailed_placement_3d \
  -bottom_suffix _bottom \
  -upper_suffix _upper \
  -hbt_masters {HBT_BOTIN HBT_TOPIN} \
  -critical_paths $::env(LOL_CRITICAL_PATHS) \
  -max_cluster_size $::env(LOL_MAX_CLUSTER_SIZE) \
  -batch_migration_percent $::env(LOL_BATCH_MIGRATION_PERCENT) \
  -max_total_migration_percent $::env(LOL_MAX_TOTAL_MIGRATION_PERCENT) \
  -max_displacement $::env(LOL_MAX_DISPLACEMENT_UM) \
  -thermal_grid {10 10} \
  -weights $::env(LOL_WEIGHTS) \
  -report_file $::env(LOL_DRY_REPORT) \
  -dry_run
