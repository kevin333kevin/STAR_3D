///////////////////////////////////////////////////////////////////////////////
// Deterministic tier-aware detailed placement refinement for Open3DBench.
//
// This file intentionally lives next to stock DPL.  The regular detailed
// placement implementation remains unchanged; the refiner is an explicit,
// opt-in command used after the two die-specific legalization passes.
///////////////////////////////////////////////////////////////////////////////

#pragma once

#include <functional>
#include <map>
#include <string>
#include <vector>

namespace odb {
class dbDatabase;
}

namespace sta {
class dbSta;
}

namespace utl {
class Logger;
}

namespace dpl {

struct LolRefinerOptions
{
  // "legacy" preserves the original net-slack greedy refiner.  "star3d"
  // enables path-aware segment scoring and reciprocal exchange while keeping
  // the same ECO/legality guards.
  std::string mode = "legacy";
  std::string bottom_suffix = "_bottom";
  std::string upper_suffix = "_upper";
  std::string hbt_bottom_master = "HBT_BOTIN";
  std::string hbt_upper_master = "HBT_TOPIN";
  // Open3DBench TerminalSpacing, edge-to-edge in microns.  This is NOT a
  // manufacturing pitch.  1 um matches the shipped LoL benchmark inputs.
  double hbt_spacing_um = 1.0;
  int critical_paths = 100;
  int max_cluster_size = 8;
  double batch_migration_percent = 0.25;
  double max_total_migration_percent = 1.0;
  double max_displacement_um = 50.0;
  int thermal_grid_x = 10;
  int thermal_grid_y = 10;
  std::string weight_spec;
  std::map<std::string, double> weights;
  // STAR-3D path and verification controls.  They are deliberately kept in
  // the options object so Tcl, C++ reports, and experiment manifests all
  // describe the exact same policy.
  double path_tns_coverage = 0.95;
  int path_cap = 2000;
  double wns_band_ns = 0.05;
  int max_segment_size = 8;
  int sta_verify_topk = 64;
  // Deterministic diversity control used by the optional route-oracle beam:
  // skip this many score-improving candidates before selecting a batch.
  int candidate_rank_offset = 0;
  // Optional route-feedback experiment: evaluate exactly this named cell
  // segment from the current checkpoint.  It still passes the complete ECO,
  // fresh-RC STA, hold, topology, and structural guards.
  std::vector<std::string> forced_cells;
  // Explicit opposite-tier whitespace donors for a direct reciprocal legal
  // exchange.  Both segments move in the same ECO transaction.
  std::vector<std::string> forced_reciprocal_cells;
  // STAR-3D+ route-oracle experiment only: a named routed-feedback segment
  // may bypass the placement-RC setup-improvement gate because placement RC
  // does not model its observed routed detour.  Counterfactual setup values
  // remain reported, while hold and every structural/topology guard remain
  // hard constraints.  The disposable routed oracle decides acceptance.
  bool allow_route_feedback_sta_waiver = false;
  std::string route_probe = "none";
  int route_probe_topk = 8;
  bool allow_data_registers = false;
  std::string timing_priority = "wns_then_tns";
  // AES preopt can carry placement violations introduced by 2D resizer
  // operations on the merged two-tier database.  When enabled, retain those
  // pre-existing categories while keeping every category that was clean as a
  // hard guard; endpoint and HBT guards remain mandatory.  The mode also
  // permits the already-overfull die-utilization state to be evaluated by
  // routing instead of rejecting every target-tier move at placement time.
  bool allow_preexisting_violations = false;
};

class LolRefiner
{
 public:
  LolRefiner(odb::dbDatabase* db, sta::dbSta* sta, utl::Logger* logger);

  void refine(const LolRefinerOptions& options,
              const std::string& report_file,
              const std::string& reject_file,
              bool dry_run,
              const std::function<void()>& refresh_placement_rc = {});
  void checkPlacement3d(const std::string& report_file,
                        double hbt_spacing_um = 1.0);

 private:
  odb::dbDatabase* db_ = nullptr;
  sta::dbSta* sta_ = nullptr;
  utl::Logger* logger_ = nullptr;
};

}  // namespace dpl
