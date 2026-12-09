///////////////////////////////////////////////////////////////////////////////
// Deterministic, tier-aware detailed placement refinement for Open3DBench.
//
// The implementation is deliberately opt-in.  It does not change the stock
// detailed_placement command or its data structures.  A call is a transaction:
// OpenDB's ECO journal is used for master swaps, connectivity changes and HBT
// create/delete operations, so a failed guard restores the exact input ODB.
///////////////////////////////////////////////////////////////////////////////

#include "dpl/LolRefiner.h"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <limits>
#include <map>
#include <numeric>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <tuple>
#include <unordered_map>
#include <utility>
#include <vector>

#include "db_sta/dbNetwork.hh"
#include "db_sta/dbSta.hh"
#include "LolHbtEditAccess.h"
#include "dpl/LolRefinerTestSupport.h"
#include "sta/Corner.hh"
#include "sta/Delay.hh"
#include "sta/EquivCells.hh"
#include "sta/Graph.hh"
#include "sta/MinMax.hh"
#include "sta/Network.hh"
#include "sta/PathEnd.hh"
#include "sta/PathExpanded.hh"
#include "sta/PowerClass.hh"
#include "utl/Logger.h"

namespace dpl {
namespace {

using odb::dbBlock;
using odb::dbBTerm;
using odb::dbDatabase;
using odb::dbInst;
using odb::dbITerm;
using odb::dbMaster;
using odb::dbMTerm;
using odb::dbNet;
using odb::dbRow;
using odb::Point;
using odb::Rect;

enum class Tier
{
  Unknown,
  Bottom,
  Upper
};

struct Box
{
  int x1 = 0;
  int y1 = 0;
  int x2 = 0;
  int y2 = 0;
};

struct Endpoint
{
  dbITerm* iterm = nullptr;
  dbBTerm* bterm = nullptr;
  Tier old_tier = Tier::Unknown;
};

struct LogicalGroup
{
  std::string base;
  std::vector<dbNet*> nets;
  std::vector<Endpoint> endpoints;
  std::vector<dbInst*> hbts;
};

struct Score
{
  double timing = 0.0;
  double hpwl = 0.0;
  double hbt = 0.0;
  double density = 0.0;
  double thermal = 0.0;
  double displacement = 0.0;
  double total = 0.0;
  int transitions_before = 0;
  int transitions_after = 0;
  int shared_paths = 0;
  double proxy_timing = 0.0;
  double hbt_shadow_price = 0.0;
  std::string reason;
  std::string critical_path;
};

struct Candidate
{
  std::vector<dbInst*> cells;
  std::map<dbInst*, dbMaster*> targets;
  std::map<dbInst*, Point> positions;
  std::set<std::string> bases;
  Tier from_tier = Tier::Unknown;
  Tier to_tier = Tier::Unknown;
  int transition_before = 0;
  int transition_after = 0;
  int shared_paths = 0;
  double hbt_shadow_price = 0.0;
  bool route_feedback_forced = false;
  Score score;
};

// A compact path-level view used by STAR-3D.  Keeping DB objects rather than
// STA PathRef objects is important: the latter are owned by OpenSTA and are
// invalidated by the next path query or an ECO timing update.
struct PathRecord
{
  double slack = 0.0;
  std::string endpoint;
  std::vector<dbInst*> cells;
  std::vector<Tier> tiers;
  std::set<std::string> bases;
  int transitions = 0;
};

struct ApplyResult
{
  bool ok = false;
  std::string reason;
  int hbt_created = 0;
  int hbt_deleted = 0;
  int hbt_flipped = 0;
};

struct StaTrialRecord
{
  std::vector<std::string> cells;
  bool applied = false;
  bool verified = false;
  bool qualified = false;
  bool selected = false;
  bool setup_sta_waived = false;
  std::string reject_reason;
  double wns = 0.0;
  double tns = 0.0;
  double hold = 0.0;
  double proxy_score = 0.0;
  int transitions_before = 0;
  int transitions_after = 0;
  int hbt_created = 0;
  int hbt_deleted = 0;
  int hbt_flipped = 0;
};

struct CheckSummary
{
  bool ok = true;
  int bottom_cells = 0;
  int upper_cells = 0;
  int row_violations = 0;
  int overlap_violations = 0;
  int hbt_grid_violations = 0;
  int hbt_quantization_violations = 0;
  int hbt_overlap_violations = 0;
  int hbt_spacing_violations = 0;
  int hbt_die_bounds_violations = 0;
  int hbt_spacing_dbu = 0;
  int hbt_coordinate_quantum_dbu = 0;
  lol::GeometryViolations hbt_geometry_violations;
  int hbt_module_violations = 0;
  int pairing_violations = 0;
  int fanout_violations = 0;
  int topology_violations = 0;
  std::vector<std::string> violations;
};

bool checkNotWorse(const CheckSummary& before, const CheckSummary& after)
{
  return after.row_violations <= before.row_violations
         && after.overlap_violations <= before.overlap_violations
         && after.hbt_grid_violations <= before.hbt_grid_violations
         && lol::geometryNotWorse(before.hbt_geometry_violations,
                                  after.hbt_geometry_violations)
         && after.hbt_module_violations <= before.hbt_module_violations
         && after.pairing_violations <= before.pairing_violations
         && after.fanout_violations <= before.fanout_violations
         && after.topology_violations <= before.topology_violations;
}

// A preopt checkpoint may already contain violations introduced by the merged
// timing-repair database.  Opting into pre-existing violations permits those
// counts to remain, but never permits any category to get worse.  HBT geometry
// additionally preserves violation identity and each axis's deficit. This keeps
// AES searchable while preserving structural legality as a hard relative
// constraint.
bool checkPreoptCompatible(const CheckSummary& before,
                           const CheckSummary& after)
{
  return checkNotWorse(before, after);
}

std::string lower(std::string value)
{
  std::transform(
      value.begin(), value.end(), value.begin(), [](unsigned char c) {
        return static_cast<char>(std::tolower(c));
      });
  return value;
}

bool endsWith(const std::string& value, const std::string& suffix)
{
  return value.size() >= suffix.size()
         && value.compare(value.size() - suffix.size(), suffix.size(), suffix)
                == 0;
}

std::string stripTierSuffix(const std::string& name)
{
  if (endsWith(name, "_BOT")) {
    return name.substr(0, name.size() - 4);
  }
  if (endsWith(name, "_TOP")) {
    return name.substr(0, name.size() - 4);
  }
  return name;
}

std::string logicalBase(const dbNet* net)
{
  return net == nullptr
             ? std::string()
             : stripTierSuffix(const_cast<dbNet*>(net)->getConstName());
}

Tier tierFromNet(const dbNet* net)
{
  if (net == nullptr) {
    return Tier::Unknown;
  }
  const std::string name = const_cast<dbNet*>(net)->getConstName();
  if (endsWith(name, "_BOT")) {
    return Tier::Bottom;
  }
  if (endsWith(name, "_TOP")) {
    return Tier::Upper;
  }
  return Tier::Unknown;
}

Tier tierFromMaster(const dbMaster* master, const LolRefinerOptions& options)
{
  if (master == nullptr) {
    return Tier::Unknown;
  }
  const std::string name = const_cast<dbMaster*>(master)->getConstName();
  if (endsWith(name, options.bottom_suffix)) {
    return Tier::Bottom;
  }
  if (endsWith(name, options.upper_suffix)) {
    return Tier::Upper;
  }
  return Tier::Unknown;
}

Tier opposite(Tier tier)
{
  if (tier == Tier::Bottom) {
    return Tier::Upper;
  }
  if (tier == Tier::Upper) {
    return Tier::Bottom;
  }
  return Tier::Unknown;
}

const char* tierName(Tier tier)
{
  switch (tier) {
    case Tier::Bottom:
      return "bottom";
    case Tier::Upper:
      return "upper";
    default:
      return "unknown";
  }
}

// Serialize the complete tier sequence used by the path model.  This is
// intentionally reconstructed at report time, after candidate generation,
// so every migration records the exact before/after path context without
// retaining OpenSTA PathRef objects across timing updates.
std::vector<Tier> pathTiers(const PathRecord& path,
                            const Candidate* candidate,
                            const LolRefinerOptions& options)
{
  std::vector<Tier> tiers;
  tiers.reserve(path.cells.size());
  for (size_t index = 0; index < path.cells.size(); index++) {
    Tier tier = index < path.tiers.size()
                    ? path.tiers[index]
                    : tierFromMaster(path.cells[index]->getMaster(), options);
    if (candidate != nullptr) {
      const auto target = candidate->targets.find(path.cells[index]);
      if (target != candidate->targets.end()) {
        tier = tierFromMaster(target->second, options);
      }
    }
    tiers.push_back(tier);
  }
  return tiers;
}

bool isHbt(const dbInst* inst)
{
  return inst != nullptr
         && lower(inst->getMaster()->getConstName()).find("hbt")
                != std::string::npos;
}

bool overlaps(const Box& lhs, const Box& rhs)
{
  return lol::boxesOverlap({lhs.x1, lhs.y1, lhs.x2, lhs.y2},
                           {rhs.x1, rhs.y1, rhs.x2, rhs.y2});
}

Box boxAt(const Point& point, const dbMaster* master)
{
  return {point.x(),
          point.y(),
          point.x() + static_cast<int>(master->getWidth()),
          point.y() + static_cast<int>(master->getHeight())};
}

Box instBox(const dbInst* inst)
{
  dbInst* mutable_inst = const_cast<dbInst*>(inst);
  if (mutable_inst == nullptr || mutable_inst->getBBox() == nullptr) {
    return {};
  }
  const Rect rect = mutable_inst->getBBox()->getBox();
  return {rect.xMin(), rect.yMin(), rect.xMax(), rect.yMax()};
}

lol::GeometryBox hbtBox(const dbInst* inst)
{
  const Box box = instBox(inst);
  return {box.x1, box.y1, box.x2, box.y2};
}

int hbtSpacingDbu(const LolRefinerOptions& options, dbBlock* design)
{
  if (!std::isfinite(options.hbt_spacing_um) || options.hbt_spacing_um < 0.0) {
    throw std::invalid_argument(
        "HBT TerminalSpacing must be finite and non-negative");
  }
  const double spacing
      = std::ceil(options.hbt_spacing_um * design->getDbUnitsPerMicron());
  if (spacing > std::numeric_limits<int>::max()) {
    throw std::invalid_argument(
        "HBT TerminalSpacing exceeds DBU coordinate range");
  }
  return static_cast<int>(spacing);
}

Point instCenter(const dbInst* inst, const std::map<dbInst*, Point>* positions)
{
  Point location = inst->getLocation();
  if (positions != nullptr) {
    const auto it = positions->find(const_cast<dbInst*>(inst));
    if (it != positions->end()) {
      location = it->second;
    }
  }
  return Point(
      location.x() + static_cast<int>(inst->getMaster()->getWidth() / 2),
      location.y() + static_cast<int>(inst->getMaster()->getHeight() / 2));
}

Point termCenter(dbITerm* iterm)
{
  const Rect rect = iterm->getBBox();
  return Point((rect.xMin() + rect.xMax()) / 2,
               (rect.yMin() + rect.yMax()) / 2);
}

Point termCenter(dbBTerm* bterm)
{
  const Rect rect = bterm->getBBox();
  return Point((rect.xMin() + rect.xMax()) / 2,
               (rect.yMin() + rect.yMax()) / 2);
}

std::string jsonEscape(const std::string& value)
{
  std::ostringstream out;
  for (const char c : value) {
    switch (c) {
      case '\\':
        out << "\\\\";
        break;
      case '"':
        out << "\\\"";
        break;
      case '\n':
        out << "\\n";
        break;
      case '\r':
        out << "\\r";
        break;
      case '\t':
        out << "\\t";
        break;
      default:
        out << c;
    }
  }
  return out.str();
}

void jsonString(std::ostream& out, const std::string& value)
{
  out << '"' << jsonEscape(value) << '"';
}

uint64_t fnv1a(const std::string& value)
{
  uint64_t hash = 1469598103934665603ULL;
  for (const unsigned char c : value) {
    hash ^= c;
    hash *= 1099511628211ULL;
  }
  return hash;
}

std::string stableHex(uint64_t value)
{
  std::ostringstream out;
  out << std::hex << value;
  return out.str();
}

template <class T>
void setStringProperty(T* object, const char* name, const std::string& value)
{
  if (object == nullptr) {
    return;
  }
  auto* property = odb::dbStringProperty::find(object, name);
  if (property == nullptr) {
    odb::dbStringProperty::create(object, name, value.c_str());
  } else {
    property->setValue(value.c_str());
  }
}

template <class T>
std::string stringPropertyValue(T* object, const char* name)
{
  auto* property = odb::dbStringProperty::find(object, name);
  return property == nullptr ? std::string() : property->getValue();
}

std::vector<dbMTerm*> masterTerms(dbMaster* master)
{
  std::vector<dbMTerm*> terms;
  for (dbMTerm* term : master->getMTerms()) {
    terms.push_back(term);
  }
  std::sort(terms.begin(), terms.end(), [](dbMTerm* lhs, dbMTerm* rhs) {
    return std::string(lhs->getConstName()) < std::string(rhs->getConstName());
  });
  return terms;
}

bool compatibleMasters(dbMaster* lhs, dbMaster* rhs)
{
  if (lhs == nullptr || rhs == nullptr || lhs->getWidth() != rhs->getWidth()
      || lhs->getHeight() != rhs->getHeight()
      || lhs->getMTermCount() != rhs->getMTermCount()) {
    return false;
  }
  const auto lhs_terms = masterTerms(lhs);
  const auto rhs_terms = masterTerms(rhs);
  for (size_t index = 0; index < lhs_terms.size(); index++) {
    if (std::string(lhs_terms[index]->getConstName())
            != std::string(rhs_terms[index]->getConstName())
        || lhs_terms[index]->getIoType().getValue()
               != rhs_terms[index]->getIoType().getValue()
        || lhs_terms[index]->getSigType().getValue()
               != rhs_terms[index]->getSigType().getValue()) {
      return false;
    }
  }
  return true;
}

std::string candidateKey(const std::vector<dbInst*>& cells)
{
  std::vector<std::string> names;
  names.reserve(cells.size());
  for (dbInst* inst : cells) {
    names.emplace_back(inst->getConstName());
  }
  std::sort(names.begin(), names.end());
  std::ostringstream key;
  for (const std::string& name : names) {
    key << name << '\n';
  }
  return key.str();
}

class Runner
{
 public:
  Runner(dbDatabase* db,
         sta::dbSta* sta,
         utl::Logger* logger,
         std::function<void()> refresh_placement_rc = {})
      : db_(db),
        sta_(sta),
        logger_(logger),
        refresh_placement_rc_(std::move(refresh_placement_rc))
  {
  }

  void refine(const LolRefinerOptions& options,
              const std::string& report_file,
              const std::string& reject_file,
              bool dry_run);
  void check(const std::string& report_file, double hbt_spacing_um);

 private:
  dbBlock* block() const;
  std::vector<dbMaster*> allMasters() const;
  std::map<std::string, dbMaster*> pairedMasters(
      const LolRefinerOptions& options) const;
  bool staMasterEquivalent(dbInst* inst, dbMaster* target) const;
  bool eligible(dbInst* inst,
                const LolRefinerOptions& options,
                const std::map<std::string, dbMaster*>& pairs) const;
  Tier projectedTier(dbInst* inst,
                     const LolRefinerOptions& options,
                     const std::map<dbInst*, dbMaster*>* targets
                     = nullptr) const;
  std::map<std::string, LogicalGroup> logicalGroups(
      const std::set<std::string>& bases) const;
  std::string endpointHash() const;
  std::string transactionStateHash() const;
  double netSlack(dbNet* net) const;
  double criticality(dbNet* net) const;
  double cellPower(dbInst* inst) const;
  void annotate(const LolRefinerOptions& options);
  void buildOccupancy(const LolRefinerOptions& options);
  void buildThermalBins(const LolRefinerOptions& options);
  void buildCriticalNets(const LolRefinerOptions& options);
  int pathTransitionCount(const PathRecord& path,
                          const Candidate* candidate,
                          const LolRefinerOptions& options) const;
  bool candidateTouchesPath(const Candidate& candidate,
                            const PathRecord& path) const;
  bool legalPositions(Candidate& candidate,
                      const LolRefinerOptions& options,
                      const std::map<std::string, LogicalGroup>& groups) const;
  Score scoreCandidate(const Candidate& candidate,
                       const LolRefinerOptions& options,
                       const std::map<std::string, LogicalGroup>& groups) const;
  std::vector<Candidate> makeCandidates(
      const std::vector<dbInst*>& eligible_cells,
      const LolRefinerOptions& options,
      const std::map<std::string, dbMaster*>& pairs,
      const std::map<std::string, LogicalGroup>& groups) const;
  ApplyResult applyCandidate(const Candidate& candidate,
                             const LolRefinerOptions& options,
                             const std::map<std::string, LogicalGroup>& groups);
  bool rebuildTopology(const Candidate& candidate,
                       const LolRefinerOptions& options,
                       const std::map<std::string, LogicalGroup>& groups,
                       ApplyResult& result);
  CheckSummary checkState(const LolRefinerOptions& options) const;
  CheckSummary checkHbtState(const LolRefinerOptions& options) const;
  void checkHbtGeometry(const LolRefinerOptions& options,
                        CheckSummary& summary) const;
  void writeCheckReport(const std::string& report_file,
                        const CheckSummary& summary) const;
  void writeRefineReport(
      const std::string& report_file,
      const LolRefinerOptions& options,
      bool dry_run,
      const std::string& before_hash,
      const std::string& after_hash,
      int eligible_count,
      int moved_count,
      int rejected_count,
      int hbt_created,
      int hbt_deleted,
      int hbt_flipped,
      const std::vector<Candidate>& migrations,
      const std::vector<std::pair<std::string, std::string>>& rejects,
      const CheckSummary& check_summary) const;
  void writeRejectReport(
      const std::string& reject_file,
      const std::vector<std::pair<std::string, std::string>>& rejects) const;

  dbDatabase* db_ = nullptr;
  sta::dbSta* sta_ = nullptr;
  utl::Logger* logger_ = nullptr;
  std::function<void()> refresh_placement_rc_;
  std::map<Tier, std::vector<Box>> occupancy_;
  std::map<Tier, double> tier_area_;
  std::map<Tier, std::vector<double>> thermal_bins_;
  int thermal_x_ = 10;
  int thermal_y_ = 10;
  double core_area_ = 1.0;
  Rect core_;
  // Logical net bases represented in the requested top-N setup paths.  The
  // list is built from STA max (setup) net slack with a stable name tie-break
  // so the command remains deterministic even when several nets have equal
  // slack.
  std::set<std::string> critical_bases_;
  std::vector<PathRecord> critical_paths_;
  int path_count_ = 0;
  double path_tns_covered_ = 0.0;
  double path_tns_total_ = 0.0;
  int reciprocal_pairs_ = 0;
  int candidate_count_ = 0;
  int negative_candidate_count_ = 0;
  int bottom_to_upper_candidates_ = 0;
  int upper_to_bottom_candidates_ = 0;
  int reciprocal_opposite_candidates_ = 0;
  int reciprocal_area_rejects_ = 0;
  int reciprocal_conflict_rejects_ = 0;
  int reciprocal_score_rejects_ = 0;
  int reciprocal_matches_ = 0;
  int reciprocal_selected_ = 0;
  int selection_candidate_count_ = 0;
  int selection_reciprocal_count_ = 0;
  std::vector<StaTrialRecord> sta_trials_;
  bool counterfactual_sta_attempted_ = false;
  bool counterfactual_sta_verified_ = false;
  bool counterfactual_setup_waived_ = false;
  double counterfactual_wns_before_ = 0.0;
  double counterfactual_wns_after_ = 0.0;
  double counterfactual_tns_before_ = 0.0;
  double counterfactual_tns_after_ = 0.0;
  double counterfactual_hold_before_ = 0.0;
  double counterfactual_hold_after_ = 0.0;
  CheckSummary input_check_;
};

dbBlock* Runner::block() const
{
  if (db_ == nullptr || db_->getChip() == nullptr) {
    return nullptr;
  }
  return db_->getChip()->getBlock();
}

std::vector<dbMaster*> Runner::allMasters() const
{
  std::vector<dbMaster*> masters;
  if (db_ == nullptr) {
    return masters;
  }
  for (auto* lib : db_->getLibs()) {
    for (auto* master : lib->getMasters()) {
      masters.push_back(master);
    }
  }
  std::sort(masters.begin(), masters.end(), [](dbMaster* lhs, dbMaster* rhs) {
    return std::string(lhs->getConstName()) < std::string(rhs->getConstName());
  });
  return masters;
}

std::map<std::string, dbMaster*> Runner::pairedMasters(
    const LolRefinerOptions& options) const
{
  std::map<std::string, dbMaster*> pairs;
  std::map<std::string, dbMaster*> by_name;
  for (dbMaster* master : allMasters()) {
    by_name[master->getConstName()] = master;
  }
  for (const auto& entry : by_name) {
    const std::string& name = entry.first;
    if (endsWith(name, options.bottom_suffix)) {
      const std::string base
          = name.substr(0, name.size() - options.bottom_suffix.size());
      const std::string counterpart = base + options.upper_suffix;
      auto it = by_name.find(counterpart);
      if (it != by_name.end() && compatibleMasters(entry.second, it->second)) {
        pairs[name] = it->second;
        pairs[counterpart] = entry.second;
      }
    }
  }
  return pairs;
}

bool Runner::staMasterEquivalent(dbInst* inst, dbMaster* target) const
{
  if (sta_ == nullptr || sta_->getDbNetwork() == nullptr
      || sta_->network() == nullptr || inst == nullptr || target == nullptr) {
    return sta_ == nullptr;
  }
  sta::dbNetwork* db_network = sta_->getDbNetwork();
  sta::Cell* from_cell = db_network->dbToSta(inst->getMaster());
  sta::Cell* to_cell = db_network->dbToSta(target);
  if (from_cell == nullptr || to_cell == nullptr) {
    return false;
  }
  sta::LibertyCell* from_liberty = sta_->network()->libertyCell(from_cell);
  sta::LibertyCell* to_liberty = sta_->network()->libertyCell(to_cell);
  return from_liberty != nullptr && to_liberty != nullptr
         && sta::equivCells(from_liberty, to_liberty);
}

bool Runner::eligible(dbInst* inst,
                      const LolRefinerOptions& options,
                      const std::map<std::string, dbMaster*>& pairs) const
{
  if (inst == nullptr || !inst->isCore() || inst->isFixed()
      || inst->isDoNotTouch() || inst->isHierarchical() || isHbt(inst)) {
    return false;
  }
  const std::string master_name = inst->getMaster()->getConstName();
  const bool excluded = lol::isExcludedMasterName(master_name);
  bool data_register = false;
  if (sta_ != nullptr) {
    data_register = sta_->getInstanceType(inst) == sta::dbSta::STD_SEQUENTIAL;
  }
  // Some imported 3-D Liberty views do not expose the sequential class
  // through dbSta even though the master is an ordinary DFF (the DFF upper /
  // bottom views have identical pin/timing semantics).  Keep the explicit
  // data-register opt-in useful for those views by recognizing the same
  // conservative master-name predicate used below.  The later clock-crossing,
  // hold, topology, and transactional legality checks still gate the move.
  if (!data_register && options.allow_data_registers
      && lol::isMovableDataRegisterMasterName(master_name)) {
    data_register = true;
  }
  const bool movable_data_register
      = data_register && options.allow_data_registers
        && lol::isMovableDataRegisterMasterName(master_name);
  const auto pair_it = pairs.find(master_name);
  if ((excluded && !movable_data_register) || pair_it == pairs.end()
      || !staMasterEquivalent(inst, pair_it->second)) {
    return false;
  }
  if (sta_ != nullptr) {
    const auto type = sta_->getInstanceType(inst);
    if (data_register && !movable_data_register) {
      return false;
    }
    if (type != sta::dbSta::STD_CELL && type != sta::dbSta::STD_BUF
        && type != sta::dbSta::STD_INV && type != sta::dbSta::STD_COMBINATIONAL
        && type != sta::dbSta::STD_OTHER && !data_register) {
      return false;
    }
  }
  for (dbITerm* iterm : inst->getITerms()) {
    dbNet* net = iterm->getNet();
    if (net == nullptr) {
      continue;
    }
    int drivers = 0;
    for (dbITerm* other : net->getITerms()) {
      if (!isHbt(other->getInst()) && other->isOutputSignal()) {
        drivers++;
      }
    }
    for (dbBTerm* bterm : net->getBTerms()) {
      if (bterm->getIoType() == odb::dbIoType::INPUT
          || bterm->getIoType() == odb::dbIoType::INOUT) {
        drivers++;
      }
    }
    if (!lol::singleDriverAllowed(drivers)) {
      return false;
    }
  }
  return true;
}

Tier Runner::projectedTier(dbInst* inst,
                           const LolRefinerOptions& options,
                           const std::map<dbInst*, dbMaster*>* targets) const
{
  if (targets != nullptr) {
    const auto it = targets->find(inst);
    if (it != targets->end()) {
      return tierFromMaster(it->second, options);
    }
  }
  return tierFromMaster(inst->getMaster(), options);
}

std::map<std::string, LogicalGroup> Runner::logicalGroups(
    const std::set<std::string>& bases) const
{
  std::map<std::string, LogicalGroup> groups;
  dbBlock* design = block();
  if (design == nullptr) {
    return groups;
  }
  for (dbNet* net : design->getNets()) {
    const std::string base = logicalBase(net);
    if (!bases.empty() && bases.find(base) == bases.end()) {
      continue;
    }
    groups[base].base = base;
    groups[base].nets.push_back(net);
  }
  // Build the HBT index once.  Scanning every instance once per logical group
  // is quadratic on large designs such as AES and becomes especially costly
  // when the map is refreshed after each ECO candidate.
  std::map<std::string, std::set<dbInst*>> hbts_by_base;
  for (dbInst* inst : design->getInsts()) {
    if (!isHbt(inst)) {
      continue;
    }
    for (dbITerm* iterm : inst->getITerms()) {
      dbNet* net = iterm->getNet();
      if (net == nullptr) {
        continue;
      }
      const std::string base = logicalBase(net);
      if (!bases.empty() && bases.find(base) == bases.end()) {
        continue;
      }
      hbts_by_base[base].insert(inst);
    }
  }
  for (auto& entry : groups) {
    LogicalGroup& group = entry.second;
    std::set<dbITerm*> endpoints;
    for (dbNet* net : group.nets) {
      for (dbITerm* iterm : net->getITerms()) {
        if (!isHbt(iterm->getInst())) {
          endpoints.insert(iterm);
        }
      }
      for (dbBTerm* bterm : net->getBTerms()) {
        group.endpoints.push_back({nullptr, bterm, tierFromNet(net)});
      }
    }
    for (dbITerm* iterm : endpoints) {
      group.endpoints.push_back({iterm, nullptr, tierFromNet(iterm->getNet())});
    }
    const auto hbt_it = hbts_by_base.find(entry.first);
    if (hbt_it != hbts_by_base.end()) {
      group.hbts.assign(hbt_it->second.begin(), hbt_it->second.end());
    }
  }
  return groups;
}

std::string Runner::endpointHash() const
{
  dbBlock* design = block();
  if (design == nullptr) {
    return stableHex(0);
  }
  std::vector<std::string> endpoints;
  for (dbNet* net : design->getNets()) {
    const std::string base = logicalBase(net);
    for (dbITerm* iterm : net->getITerms()) {
      if (!isHbt(iterm->getInst())) {
        endpoints.push_back(std::string(iterm->getInst()->getConstName()) + "/"
                            + iterm->getName() + "/" + base);
      }
    }
    for (dbBTerm* bterm : net->getBTerms()) {
      endpoints.push_back(std::string("PORT/") + bterm->getConstName() + "/"
                          + base);
    }
  }
  std::sort(endpoints.begin(), endpoints.end());
  std::ostringstream serialized;
  for (const std::string& endpoint : endpoints) {
    serialized << endpoint << '\n';
  }
  return stableHex(fnv1a(serialized.str()));
}

std::string Runner::transactionStateHash() const
{
  dbBlock* design = block();
  if (design == nullptr) {
    return stableHex(0);
  }

  std::vector<std::string> records;
  for (dbInst* inst : design->getInsts()) {
    const Point location = inst->getLocation();
    std::ostringstream record;
    record << "I/" << inst->getConstName() << "/"
           << (inst->getMaster() == nullptr
                   ? std::string()
                   : std::string(inst->getMaster()->getConstName()))
           << "/" << location.x() << "/" << location.y() << "/"
           << inst->getPlacementStatus().getValue() << "/"
           << inst->getOrient().getValue() << "/dont_touch="
           << inst->isDoNotTouch() << "/module="
           << (inst->getModule() == nullptr
                   ? std::string()
                   : std::string(inst->getModule()->getName()));
    for (const char* property_name :
         {"3d_tier", "3d_base_master", "3d_hbt_owner", "3d_hbt_direction"}) {
      record << "/" << property_name << "="
             << stringPropertyValue(inst, property_name);
    }
    records.push_back(record.str());
  }

  for (dbNet* net : design->getNets()) {
    std::vector<std::string> endpoints;
    for (dbITerm* iterm : net->getITerms()) {
      endpoints.push_back(std::string("I/") + iterm->getInst()->getConstName()
                          + "/" + iterm->getName());
    }
    for (dbBTerm* bterm : net->getBTerms()) {
      endpoints.push_back(std::string("B/") + bterm->getConstName());
    }
    std::sort(endpoints.begin(), endpoints.end());
    std::ostringstream record;
    record << "N/" << net->getConstName() << "/" << net->getSigType().getValue()
           << "/3d_logical_net_id="
           << stringPropertyValue(net, "3d_logical_net_id")
           << "/3d_tier=" << stringPropertyValue(net, "3d_tier");
    for (const std::string& endpoint : endpoints) {
      record << "/" << endpoint;
    }
    records.push_back(record.str());
  }

  std::sort(records.begin(), records.end());
  std::ostringstream serialized;
  for (const std::string& record : records) {
    serialized << record << '\n';
  }
  return stableHex(fnv1a(serialized.str()));
}

double Runner::netSlack(dbNet* net) const
{
  if (sta_ == nullptr || net == nullptr || sta_->getDbNetwork() == nullptr
      || sta_->getDbNetwork()->dbToSta(net) == nullptr) {
    return 0.0;
  }
  return sta::delayAsFloat(sta_->netSlack(net, sta::MinMax::max()));
}

double Runner::criticality(dbNet* net) const
{
  const double slack = netSlack(net);
  const double slack_ns = std::max(0.0, slack * 1.0e9);
  return (slack < 0.0 ? 2.0 : 1.0) / (1.0 + slack_ns);
}

double Runner::cellPower(dbInst* inst) const
{
  if (sta_ == nullptr || inst == nullptr || sta_->getDbNetwork() == nullptr) {
    return 1.0;
  }
  sta::Instance* sta_inst = sta_->getDbNetwork()->dbToSta(inst);
  if (sta_inst == nullptr || sta_->corners() == nullptr
      || sta_->corners()->count() == 0) {
    return 1.0;
  }
  double power = 0.0;
  for (sta::Corner* corner : *sta_->corners()) {
    const sta::PowerResult result = sta_->power(sta_inst, corner);
    power += result.total();
  }
  return std::isfinite(power) && power > 0.0 ? power : 1.0;
}

void Runner::annotate(const LolRefinerOptions& options)
{
  dbBlock* design = block();
  if (design == nullptr) {
    return;
  }
  for (dbInst* inst : design->getInsts()) {
    const Tier tier = tierFromMaster(inst->getMaster(), options);
    if (tier != Tier::Unknown) {
      setStringProperty(inst, "3d_tier", tierName(tier));
      std::string master = inst->getMaster()->getConstName();
      if (endsWith(master, options.bottom_suffix)) {
        master.resize(master.size() - options.bottom_suffix.size());
      } else if (endsWith(master, options.upper_suffix)) {
        master.resize(master.size() - options.upper_suffix.size());
      }
      setStringProperty(inst, "3d_base_master", master);
    } else if (isHbt(inst)) {
      setStringProperty(inst, "3d_tier", "both");
      std::string owner;
      for (dbITerm* iterm : inst->getITerms()) {
        if (iterm->getNet() != nullptr) {
          owner = logicalBase(iterm->getNet());
          if (!owner.empty()) {
            break;
          }
        }
      }
      if (!owner.empty()) {
        setStringProperty(inst, "3d_hbt_owner", owner);
      }
      setStringProperty(inst,
                        "3d_hbt_direction",
                        std::string(inst->getMaster()->getConstName())
                                == options.hbt_bottom_master
                            ? "bottom_to_upper"
                            : "upper_to_bottom");
    }
  }
  for (dbNet* net : design->getNets()) {
    setStringProperty(net, "3d_logical_net_id", logicalBase(net));
    const Tier tier = tierFromNet(net);
    setStringProperty(net, "3d_tier", tierName(tier));
  }
}

void Runner::buildOccupancy(const LolRefinerOptions& options)
{
  occupancy_.clear();
  tier_area_.clear();
  dbBlock* design = block();
  if (design == nullptr) {
    return;
  }
  for (dbInst* inst : design->getInsts()) {
    // Ordinary cells are row occupancy.  Fixed SRAM/BTB blocks are also
    // placement obstacles, even though OpenDB classifies them as non-core;
    // omitting them lets STAR-3D project a legal master into a macro and
    // leaves the independent geometry gate to discover it much later.
    if (isHbt(inst)
        || (!inst->isCore() && !inst->getMaster()->isBlock())) {
      continue;
    }
    const Tier tier = tierFromMaster(inst->getMaster(), options);
    if (tier != Tier::Unknown) {
      occupancy_[tier].push_back(instBox(inst));
      tier_area_[tier] += inst->getMaster()->getArea();
    }
  }
}

void Runner::buildThermalBins(const LolRefinerOptions& options)
{
  thermal_x_ = std::max(1, options.thermal_grid_x);
  thermal_y_ = std::max(1, options.thermal_grid_y);
  thermal_bins_[Tier::Bottom]
      = std::vector<double>(thermal_x_ * thermal_y_, 0.0);
  thermal_bins_[Tier::Upper]
      = std::vector<double>(thermal_x_ * thermal_y_, 0.0);
  dbBlock* design = block();
  if (design == nullptr) {
    return;
  }
  core_ = design->getCoreArea();
  const int64_t width = std::max(1, core_.xMax() - core_.xMin());
  const int64_t height = std::max(1, core_.yMax() - core_.yMin());
  core_area_ = static_cast<double>(width) * static_cast<double>(height);

  // Power lookup through OpenSTA is substantially more expensive than the
  // geometry-only terms.  When the caller explicitly sets thermal=0 (as in
  // route-feedback timing experiments), the bins are multiplied by zero in
  // scoreCandidate(), so leave them at zero and skip one full-chip power
  // traversal.  The default/positive-thermal behavior is unchanged.
  bool thermal_enabled = true;
  {
    std::istringstream tokens(options.weight_spec);
    std::string token;
    while (tokens >> token) {
      const size_t equal = token.find('=');
      if (equal == std::string::npos || token.substr(0, equal) != "thermal") {
        continue;
      }
      try {
        thermal_enabled = std::stod(token.substr(equal + 1)) != 0.0;
      } catch (...) {
        thermal_enabled = true;
      }
      break;
    }
  }
  if (!thermal_enabled) {
    return;
  }
  for (dbInst* inst : design->getInsts()) {
    if (isHbt(inst) || !inst->isCore()) {
      continue;
    }
    const Tier tier = tierFromMaster(inst->getMaster(), options);
    if (tier == Tier::Unknown) {
      continue;
    }
    Point center = instCenter(inst, nullptr);
    const int x = std::clamp(
        static_cast<int>((center.x() - core_.xMin()) * thermal_x_ / width),
        0,
        thermal_x_ - 1);
    const int y = std::clamp(
        static_cast<int>((center.y() - core_.yMin()) * thermal_y_ / height),
        0,
        thermal_y_ - 1);
    thermal_bins_[tier][y * thermal_x_ + x] += cellPower(inst);
  }
}

void Runner::buildCriticalNets(const LolRefinerOptions& options)
{
  critical_bases_.clear();
  critical_paths_.clear();
  path_count_ = 0;
  path_tns_covered_ = 0.0;
  path_tns_total_ = 0.0;
  dbBlock* design = block();
  if (design == nullptr || options.critical_paths <= 0) {
    return;
  }

  // STAR-3D uses OpenSTA path ends instead of treating a net as a path.  The
  // path objects are copied into a small DB-backed representation immediately
  // because OpenSTA owns and invalidates PathEnd objects on the next query or
  // timing update.  If a design has no usable path ends (for example a
  // placement-only regression fixture), the deterministic net fallback below
  // keeps the legacy command useful.
  if (lower(options.mode) == "star3d" && sta_ != nullptr
      && sta_->network() != nullptr) {
    try {
      sta_->updateTiming(false);
      // Collect every violating endpoint and the configured near-critical
      // band.  The OpenSTA API stores slack in seconds while the public Tcl
      // option is expressed in ns, so convert explicitly here.  A repaired
      // preopt design can have a slightly positive WNS even though routing
      // later exposes a violation; using a zero upper bound would silently
      // discard exactly those paths and leave STAR-3D with no timing model.
      // The TNS coverage/cap stopping rules below still bound the query.
      const float slack_max
          = static_cast<float>(std::max(0.0, options.wns_band_ns) * 1.0e-9);
      const int cap = std::max(1, options.path_cap);
      sta::PathEndSeq ends = sta_->findPathEnds(nullptr,
                                                nullptr,
                                                nullptr,
                                                false,
                                                nullptr,
                                                sta::MinMaxAll::max(),
                                                cap,
                                                1,
                                                true,
                                                -sta::INF,
                                                slack_max,
                                                true,
                                                nullptr,
                                                true,
                                                false,
                                                false,
                                                false,
                                                false,
                                                false);
      const double total_tns = std::max(
          0.0,
          -static_cast<double>(sta_->totalNegativeSlack(sta::MinMax::max())));
      path_tns_total_ = total_tns;
      std::set<std::string> endpoint_seen;
      double covered = 0.0;
      const auto db_network = sta_->getDbNetwork();
      for (sta::PathEnd* end : ends) {
        if (end == nullptr || end->path() == nullptr) {
          continue;
        }
        const double slack = sta::delayAsFloat(end->slack(sta_));
        sta::PathExpanded expanded(end->path(), sta_);
        PathRecord record;
        record.slack = slack;
        std::set<dbInst*> cell_seen;
        Tier previous_tier = Tier::Unknown;
        for (size_t index = 0; index < expanded.size(); index++) {
          const sta::PathRef* path_ref = expanded.path(index);
          const sta::Vertex* vertex
              = path_ref == nullptr ? nullptr : path_ref->vertex(sta_);
          const sta::Pin* pin = vertex == nullptr ? nullptr : vertex->pin();
          if (pin == nullptr) {
            continue;
          }
          // Keep the actual endpoint (the last expanded pin), while adding
          // every path net before instance de-duplication.  This avoids losing
          // the boundary net when a path visits several pins on one cell.
          record.endpoint = sta_->network()->pathName(pin);
          if (db_network != nullptr) {
            const sta::Net* sta_net = sta_->network()->net(pin);
            dbNet* db_net
                = sta_net == nullptr ? nullptr : db_network->staToDb(sta_net);
            if (db_net != nullptr) {
              record.bases.insert(logicalBase(db_net));
            }
          }
          const sta::Instance* sta_inst = sta_->network()->instance(pin);
          dbInst* inst = db_network == nullptr || sta_inst == nullptr
                             ? nullptr
                             : db_network->staToDb(sta_inst);
          if (inst == nullptr || isHbt(inst)
              || !cell_seen.insert(inst).second) {
            continue;
          }
          const Tier tier = tierFromMaster(inst->getMaster(), options);
          if (tier == Tier::Unknown) {
            continue;
          }
          record.cells.push_back(inst);
          record.tiers.push_back(tier);
          for (dbITerm* iterm : inst->getITerms()) {
            if (iterm->getNet() != nullptr) {
              record.bases.insert(logicalBase(iterm->getNet()));
            }
          }
          if (previous_tier != Tier::Unknown && previous_tier != tier) {
            record.transitions++;
          }
          previous_tier = tier;
        }
        if (record.cells.empty() || record.endpoint.empty()) {
          continue;
        }
        if (!endpoint_seen.insert(record.endpoint).second) {
          continue;
        }
        critical_bases_.insert(record.bases.begin(), record.bases.end());
        critical_paths_.push_back(std::move(record));
        path_count_++;
        if (slack < 0.0) {
          covered += -slack;
        }
        if (total_tns > 0.0
            && covered
                   >= total_tns
                          * std::clamp(options.path_tns_coverage, 0.0, 1.0)) {
          break;
        }
        if (path_count_ >= cap) {
          break;
        }
      }
      path_tns_covered_ = covered;
      if (!critical_paths_.empty()) {
        return;
      }
    } catch (...) {
      // Keep the command deterministic and usable for partial STA fixtures;
      // the fallback below records the same net-criticality behavior as the
      // legacy mode rather than failing the entire placement transaction.
      critical_paths_.clear();
      critical_bases_.clear();
      path_count_ = 0;
      path_tns_covered_ = 0.0;
      path_tns_total_ = 0.0;
    }
  }

  std::vector<dbNet*> nets;
  for (dbNet* net : design->getNets()) {
    if (net != nullptr && !net->isSpecial()) {
      nets.push_back(net);
    }
  }
  std::sort(nets.begin(), nets.end(), [this](dbNet* lhs, dbNet* rhs) {
    const double lhs_slack = netSlack(lhs);
    const double rhs_slack = netSlack(rhs);
    if (lhs_slack != rhs_slack) {
      return lhs_slack < rhs_slack;
    }
    return std::string(lhs->getConstName()) < std::string(rhs->getConstName());
  });
  const size_t limit = std::min(
      nets.size(), static_cast<size_t>(std::max(0, options.critical_paths)));
  for (size_t index = 0; index < limit; index++) {
    critical_bases_.insert(logicalBase(nets[index]));
  }
}

bool Runner::candidateTouchesPath(const Candidate& candidate,
                                  const PathRecord& path) const
{
  std::set<dbInst*> cells(path.cells.begin(), path.cells.end());
  for (dbInst* inst : candidate.cells) {
    if (cells.count(inst) != 0) {
      return true;
    }
  }
  for (const std::string& base : candidate.bases) {
    if (path.bases.count(base) != 0) {
      return true;
    }
  }
  return false;
}

int Runner::pathTransitionCount(const PathRecord& path,
                                const Candidate* candidate,
                                const LolRefinerOptions& options) const
{
  if (path.cells.empty()) {
    return 0;
  }
  Tier previous = Tier::Unknown;
  int transitions = 0;
  for (size_t index = 0; index < path.cells.size(); index++) {
    Tier tier = index < path.tiers.size()
                    ? path.tiers[index]
                    : tierFromMaster(path.cells[index]->getMaster(), options);
    if (candidate != nullptr) {
      const auto target = candidate->targets.find(path.cells[index]);
      if (target != candidate->targets.end()) {
        tier = tierFromMaster(target->second, options);
      }
    }
    if (tier == Tier::Unknown) {
      continue;
    }
    if (previous != Tier::Unknown && previous != tier) {
      transitions++;
    }
    previous = tier;
  }
  return transitions;
}

double weightedMedian(std::vector<std::pair<int, double>> values)
{
  if (values.empty()) {
    return 0.0;
  }
  std::sort(values.begin(), values.end());
  double total = 0.0;
  for (const auto& value : values) {
    total += value.second;
  }
  double accumulated = 0.0;
  for (const auto& value : values) {
    accumulated += value.second;
    if (accumulated * 2.0 >= total) {
      return value.first;
    }
  }
  return values.back().first;
}

// Defined below the candidate generator; the forward declaration keeps the
// endpoint preflight shared with rebuildTopology without duplicating its
// de-duplication rules.
std::vector<Endpoint> uniqueEndpoints(const LogicalGroup& group);

bool pointInRow(const Point& point,
                const dbMaster* master,
                dbRow* row,
                int max_displacement,
                const Point& original,
                const std::vector<Box>& occupied)
{
  const Rect row_box = row->getBBox();
  const int width = static_cast<int>(master->getWidth());
  const int height = static_cast<int>(master->getHeight());
  const Box box = boxAt(point, master);
  if (box.x1 < row_box.xMin() || box.x2 > row_box.xMax()
      || box.y1 < row_box.yMin() || box.y2 > row_box.yMax()
      || std::abs(point.x() - original.x()) > max_displacement
      || std::abs(point.y() - original.y()) > max_displacement) {
    return false;
  }
  const int spacing = std::max(1, row->getSpacing());
  const Point origin = row->getOrigin();
  if (!lol::gridAligned(point.x(), origin.x(), spacing)) {
    return false;
  }
  for (const Box& other : occupied) {
    if (overlaps(box, other)) {
      return false;
    }
  }
  (void) width;
  (void) height;
  return true;
}

bool Runner::legalPositions(
    Candidate& candidate,
    const LolRefinerOptions& options,
    const std::map<std::string, LogicalGroup>& groups) const
{
  dbBlock* design = block();
  if (design == nullptr || candidate.cells.empty()
      || candidate.to_tier == Tier::Unknown) {
    return false;
  }
  const int dbu_per_micron = std::max(1, design->getDbUnitsPerMicron());
  const int max_displacement = static_cast<int>(
      std::round(std::max(0.0, options.max_displacement_um) * dbu_per_micron));
  std::vector<std::pair<int, double>> x_values;
  std::vector<std::pair<int, double>> y_values;
  for (dbInst* inst : candidate.cells) {
    const Point location = inst->getLocation();
    double weight = 1.0;
    for (dbITerm* iterm : inst->getITerms()) {
      if (iterm->getNet() != nullptr) {
        weight += criticality(iterm->getNet());
      }
    }
    x_values.emplace_back(location.x(), weight);
    y_values.emplace_back(location.y(), weight);
  }
  for (const auto& base : candidate.bases) {
    const auto group_it = groups.find(base);
    if (group_it == groups.end()) {
      continue;
    }
    const double weight = criticality(group_it->second.nets.front());
    for (const Endpoint& endpoint : group_it->second.endpoints) {
      Point point = endpoint.iterm != nullptr ? termCenter(endpoint.iterm)
                                              : termCenter(endpoint.bterm);
      x_values.emplace_back(point.x(), weight);
      y_values.emplace_back(point.y(), weight);
    }
  }
  const int median_x = static_cast<int>(std::round(weightedMedian(x_values)));
  const int median_y = static_cast<int>(std::round(weightedMedian(y_values)));

  std::vector<dbRow*> rows;
  for (dbRow* row : design->getRows()) {
    rows.push_back(row);
  }
  std::sort(rows.begin(), rows.end(), [median_y](dbRow* lhs, dbRow* rhs) {
    const int lhs_y = lhs->getBBox().yMin();
    const int rhs_y = rhs->getBBox().yMin();
    if (std::abs(lhs_y - median_y) != std::abs(rhs_y - median_y)) {
      return std::abs(lhs_y - median_y) < std::abs(rhs_y - median_y);
    }
    return std::string(lhs->getConstName()) < std::string(rhs->getConstName());
  });
  if (rows.empty()) {
    return false;
  }
  std::vector<Box> occupied;
  const auto occupancy_it = occupancy_.find(candidate.to_tier);
  if (occupancy_it != occupancy_.end()) {
    occupied = occupancy_it->second;
  }
  // The target tier can contain tens of thousands of placed cells.  A
  // forced STAR-3D segment may contain hundreds of cells, and the old
  // pointInRow() call scanned every target-tier box for every trial point.
  // Index the immutable occupancy by row once, then append each accepted
  // trial position to that row's short interval list.  This preserves the
  // exact geometric predicate while avoiding an O(segment * rows * cells)
  // scan for large explicit path segments.
  std::vector<std::vector<Box>> occupied_by_row;
  occupied_by_row.resize(rows.size());
  std::unordered_map<int, std::vector<size_t>> rows_by_y;
  rows_by_y.reserve(rows.size());
  for (size_t row_index = 0; row_index < rows.size(); row_index++) {
    rows_by_y[rows[row_index]->getBBox().yMin()].push_back(row_index);
  }
  for (const Box& box : occupied) {
    const auto row_it = rows_by_y.find(box.y1);
    if (row_it != rows_by_y.end()) {
      for (const size_t row_index : row_it->second) {
        occupied_by_row[row_index].push_back(box);
      }
      continue;
    }
    // Keep the fallback for non-row-aligned macro-like boxes so the indexed
    // predicate remains equivalent to the original all-box scan.
    for (size_t row_index = 0; row_index < rows.size(); row_index++) {
      const Rect row_box = rows[row_index]->getBBox();
      if (box.y2 > row_box.yMin() && box.y1 < row_box.yMax()) {
        occupied_by_row[row_index].push_back(box);
      }
    }
  }
  std::sort(candidate.cells.begin(),
            candidate.cells.end(),
            [](dbInst* lhs, dbInst* rhs) {
              return std::string(lhs->getConstName())
                     < std::string(rhs->getConstName());
            });

  // Explicit routed-feedback segments can be hundreds of cells long.  The
  // generic site-by-site search below is useful for automatic candidates but
  // is unnecessarily expensive here (rows * 2049 trial offsets * blockers).
  // Use sorted row intervals to select the nearest legal gap directly.  The
  // same row bounds, site grid and per-cell displacement checks are applied,
  // and every accepted box is appended before placing the next cell, so the
  // resulting predicate is equivalent to the exhaustive search.
  if (candidate.route_feedback_forced) {
    // Materialize the immutable occupancy as merged x-intervals once.  The
    // previous implementation rebuilt and sorted the complete blocker list
    // for every cell/row pair.  On bp_multi a target die has roughly 140k
    // cells, so a few hundred-cell route-feedback segment could spend an hour
    // repeatedly sorting the same row contents.  Candidate boxes are inserted
    // into the small interval vector as they are accepted; the geometric
    // predicate is unchanged, while the expensive base sort is paid once.
    std::vector<std::vector<Box>> interval_occupied = occupied_by_row;
    std::vector<std::vector<std::pair<int, int>>> row_intervals(rows.size());
    for (size_t row_index = 0; row_index < rows.size(); row_index++) {
      const Rect row_box = rows[row_index]->getBBox();
      std::vector<std::pair<int, int>> blockers;
      blockers.reserve(occupied_by_row[row_index].size());
      for (const Box& box : occupied_by_row[row_index]) {
        if (box.y2 > row_box.yMin() && box.y1 < row_box.yMax()
            && box.x2 > row_box.xMin() && box.x1 < row_box.xMax()) {
          blockers.emplace_back(std::max(box.x1, row_box.xMin()),
                                std::min(box.x2, row_box.xMax()));
        }
      }
      std::sort(blockers.begin(), blockers.end());
      auto& merged = row_intervals[row_index];
      for (const auto& blocker : blockers) {
        if (merged.empty() || blocker.first > merged.back().second) {
          merged.push_back(blocker);
        } else {
          merged.back().second = std::max(merged.back().second,
                                          blocker.second);
        }
      }
    }
    const auto add_interval = [&](const size_t row_index, const Box& box) {
      const Rect row_box = rows[row_index]->getBBox();
      const int left = std::max(box.x1, row_box.xMin());
      const int right = std::min(box.x2, row_box.xMax());
      if (right <= left || box.y2 <= row_box.yMin()
          || box.y1 >= row_box.yMax()) {
        return;
      }
      auto& intervals = row_intervals[row_index];
      auto it = std::lower_bound(
          intervals.begin(), intervals.end(), std::make_pair(left, right));
      if (it != intervals.begin() && (it - 1)->second >= left) {
        --it;
      }
      int merged_left = left;
      int merged_right = right;
      while (it != intervals.end() && it->first <= merged_right) {
        merged_left = std::min(merged_left, it->first);
        merged_right = std::max(merged_right, it->second);
        it = intervals.erase(it);
      }
      intervals.insert(it, {merged_left, merged_right});
    };
    const auto align_nearest = [](const int x, const int origin, const int spacing) {
      return origin + static_cast<int>(std::llround(
                                      static_cast<double>(x - origin) / spacing))
                         * spacing;
    };
    int packed_offset_x = 0;
    for (dbInst* inst : candidate.cells) {
      dbMaster* master = candidate.targets.at(inst);
      const Point original = inst->getLocation();
      const int desired_x = median_x + packed_offset_x;
      bool found = false;
      int best_cost = std::numeric_limits<int>::max();
      Point best_point;
      size_t best_row_index = 0;
      for (size_t row_index = 0; row_index < rows.size(); row_index++) {
        dbRow* row = rows[row_index];
        const Rect row_box = row->getBBox();
        const int y = row_box.yMin();
        if (std::abs(y - original.y()) > max_displacement) {
          continue;
        }
        const auto& merged = row_intervals[row_index];
        const int spacing = std::max(1, row->getSpacing());
        const int origin_x = row->getOrigin().x();
        int gap_begin = row_box.xMin();
        for (size_t gap_index = 0; gap_index <= merged.size(); gap_index++) {
          const int gap_end = gap_index < merged.size()
                                  ? merged[gap_index].first
                                  : row_box.xMax();
          const int first = std::max(
              {gap_begin, row_box.xMin(), original.x() - max_displacement});
          const int last = std::min(
              {gap_end - static_cast<int>(master->getWidth()),
               row_box.xMax() - static_cast<int>(master->getWidth()),
               original.x() + max_displacement});
          if (first <= last) {
            int point_x = align_nearest(desired_x, origin_x, spacing);
            point_x = std::max(first, std::min(last, point_x));
            point_x = align_nearest(point_x, origin_x, spacing);
            if (point_x < first) {
              point_x += spacing;
            }
            if (point_x <= last) {
              const Point point(point_x, y);
              const int cost = std::abs(point_x - original.x())
                               + std::abs(y - original.y());
              if (cost < best_cost
                  && pointInRow(point,
                                master,
                                row,
                                max_displacement,
                                original,
                                interval_occupied[row_index])) {
                found = true;
                best_cost = cost;
                best_point = point;
                best_row_index = row_index;
              }
            }
          }
          if (gap_index < merged.size()) {
            gap_begin = std::max(gap_begin, merged[gap_index].second);
          }
        }
      }
      if (!found) {
        return false;
      }
      candidate.positions[inst] = best_point;
      const Box accepted_box = boxAt(best_point, master);
      interval_occupied[best_row_index].push_back(accepted_box);
      add_interval(best_row_index, accepted_box);
      packed_offset_x += static_cast<int>(master->getWidth());
    }
    return true;
  }

  int offset_x = 0;
  for (dbInst* inst : candidate.cells) {
    dbMaster* master = candidate.targets.at(inst);
    const Point original = inst->getLocation();
    const int desired_x = median_x + offset_x;
    bool found = false;
    for (size_t row_index = 0; row_index < rows.size(); row_index++) {
      dbRow* row = rows[row_index];
      const Rect row_box = row->getBBox();
      const int spacing = std::max(1, row->getSpacing());
      const Point origin = row->getOrigin();
      int aligned
          = origin.x()
            + static_cast<int>(std::llround(
                  static_cast<double>(desired_x - origin.x()) / spacing))
                  * spacing;
      aligned = std::max(
          row_box.xMin(),
          std::min(aligned,
                   row_box.xMax() - static_cast<int>(master->getWidth())));
      std::vector<int> deltas{0};
      for (int step = 1; step <= 1024; step++) {
        deltas.push_back(step);
        deltas.push_back(-step);
      }
      for (const int delta : deltas) {
        const int x = aligned + delta * spacing;
        const int y = row_box.yMin();
        const Point point(x, y);
        if (pointInRow(
                point,
                master,
                row,
                max_displacement,
                original,
                occupied_by_row[row_index])) {
          candidate.positions[inst] = point;
          occupied_by_row[row_index].push_back(boxAt(point, master));
          offset_x += static_cast<int>(master->getWidth());
          found = true;
          break;
        }
      }
      if (found) {
        break;
      }
    }
    if (!found) {
      return false;
    }
  }
  return true;
}

Score Runner::scoreCandidate(
    const Candidate& candidate,
    const LolRefinerOptions& options,
    const std::map<std::string, LogicalGroup>& groups) const
{
  Score score;
  std::map<std::string, double> weights{{"timing", 1.0},
                                        {"hpwl", 1.0},
                                        {"hbt", 1.0},
                                        {"density", 1.0},
                                        {"thermal", 1.0},
                                        {"displacement", 1.0}};
  std::istringstream tokens(options.weight_spec);
  std::string token;
  while (tokens >> token) {
    const size_t equal = token.find('=');
    const std::string name
        = equal == std::string::npos ? token : token.substr(0, equal);
    const double value
        = equal == std::string::npos ? 1.0 : std::stod(token.substr(equal + 1));
    if (weights.find(name) != weights.end()) {
      weights[name] = value;
    }
  }
  double old_hpwl = 0.0;
  double new_hpwl = 0.0;
  double old_timing = 0.0;
  double new_timing = 0.0;
  int old_hbt = 0;
  int new_hbt = 0;
  std::string worst_net;
  double worst_slack = std::numeric_limits<double>::infinity();
  for (const auto& base : candidate.bases) {
    const auto group_it = groups.find(base);
    if (group_it == groups.end()) {
      continue;
    }
    const LogicalGroup& group = group_it->second;
    std::set<Tier> old_tiers;
    std::set<Tier> new_tiers;
    std::vector<Point> old_points;
    std::vector<Point> new_points;
    for (const Endpoint& endpoint : group.endpoints) {
      dbInst* inst
          = endpoint.iterm == nullptr ? nullptr : endpoint.iterm->getInst();
      const Point old_point = inst != nullptr ? instCenter(inst, nullptr)
                                              : termCenter(endpoint.bterm);
      const Point new_point = inst != nullptr
                                  ? instCenter(inst, &candidate.positions)
                                  : old_point;
      old_points.push_back(old_point);
      new_points.push_back(new_point);
      Tier old_tier = endpoint.old_tier;
      if (inst != nullptr) {
        old_tier = projectedTier(inst, options, nullptr);
      }
      const Tier new_tier
          = inst != nullptr ? projectedTier(inst, options, &candidate.targets)
                            : old_tier;
      if (old_tier != Tier::Unknown) {
        old_tiers.insert(old_tier);
      }
      if (new_tier != Tier::Unknown) {
        new_tiers.insert(new_tier);
      }
    }
    auto hpwl = [](const std::vector<Point>& points) {
      if (points.size() < 2) {
        return 0.0;
      }
      int x_min = points.front().x();
      int x_max = x_min;
      int y_min = points.front().y();
      int y_max = y_min;
      for (const Point& point : points) {
        x_min = std::min(x_min, point.x());
        x_max = std::max(x_max, point.x());
        y_min = std::min(y_min, point.y());
        y_max = std::max(y_max, point.y());
      }
      return static_cast<double>(x_max - x_min + y_max - y_min);
    };
    old_hpwl += hpwl(old_points);
    new_hpwl += hpwl(new_points);
    const bool old_cross = old_tiers.size() > 1;
    const bool new_cross = new_tiers.size() > 1;
    const bool is_critical
        = critical_bases_.empty() || critical_bases_.count(base) != 0;
    const double critical = group.nets.empty() || !is_critical
                                ? 0.0
                                : criticality(group.nets.front());
    // Legacy mode retains the historical net-level z-hop proxy.  STAR-3D
    // replaces it below with complete-path transition deltas, so a single
    // net's binary cross-die state cannot dominate path ordering.
    if (lower(options.mode) != "star3d") {
      constexpr double z_hop_delay_ns = 0.03;
      old_timing += critical * (old_cross ? z_hop_delay_ns : 0.0);
      new_timing += critical * (new_cross ? z_hop_delay_ns : 0.0);
    }
    old_hbt += static_cast<int>(group.hbts.size());
    new_hbt += new_cross ? 1 : 0;
    for (dbNet* net : group.nets) {
      const double slack = netSlack(net);
      if (slack < worst_slack) {
        worst_slack = slack;
        worst_net = net->getConstName();
      }
    }
  }
  const double normalization = std::max(1.0, core_area_);
  score.hpwl = (new_hpwl - old_hpwl) / normalization;
  score.timing = new_timing - old_timing;
  score.hbt = static_cast<double>(new_hbt - old_hbt);
  double moved_area = 0.0;
  for (dbInst* inst : candidate.cells) {
    moved_area += inst->getMaster()->getArea();
  }
  auto tierUtil = [this](Tier tier) {
    const auto it = tier_area_.find(tier);
    return core_area_ > 0.0 && it != tier_area_.end() ? it->second / core_area_
                                                      : 0.0;
  };
  const double source_util = tierUtil(candidate.from_tier);
  const double target_util
      = tierUtil(candidate.to_tier)
        + (core_area_ > 0.0 ? moved_area / core_area_ : 0.0);
  const auto& target_bins = thermal_bins_.at(candidate.to_tier);
  const auto& source_bins = thermal_bins_.at(candidate.from_tier);
  std::vector<double> new_target_bins = target_bins;
  std::vector<double> new_source_bins = source_bins;
  const int width = std::max(1, core_.xMax() - core_.xMin());
  const int height = std::max(1, core_.yMax() - core_.yMin());
  auto bin = [&](Tier tier, const Point& point) {
    const int x = std::clamp(
        (point.x() - core_.xMin()) * thermal_x_ / width, 0, thermal_x_ - 1);
    const int y = std::clamp(
        (point.y() - core_.yMin()) * thermal_y_ / height, 0, thermal_y_ - 1);
    return std::pair<Tier, int>(tier, y * thermal_x_ + x);
  };
  double moved_power = 0.0;
  for (dbInst* inst : candidate.cells) {
    const double power = cellPower(inst);
    moved_power += power;
    const auto old_bin = bin(candidate.from_tier, inst->getLocation());
    const auto new_bin = bin(candidate.to_tier, candidate.positions.at(inst));
    new_source_bins[old_bin.second] -= power;
    new_target_bins[new_bin.second] += power;
  }
  const double old_peak
      = std::max(*std::max_element(source_bins.begin(), source_bins.end()),
                 *std::max_element(target_bins.begin(), target_bins.end()));
  const double new_peak = std::max(
      *std::max_element(new_source_bins.begin(), new_source_bins.end()),
      *std::max_element(new_target_bins.begin(), new_target_bins.end()));
  double old_overlap = 0.0;
  double new_overlap = 0.0;
  for (size_t index = 0; index < source_bins.size(); index++) {
    old_overlap += std::min(source_bins[index], target_bins[index]);
    new_overlap += std::min(new_source_bins[index], new_target_bins[index]);
  }
  // The peak term captures local density/power pressure; the overlap term
  // explicitly penalizes vertically aligned hot bins on the two dies.
  score.thermal = (new_peak - old_peak) / std::max(1.0, old_peak)
                  + (new_overlap - old_overlap) / std::max(1.0, old_peak);
  score.density = target_util - source_util;
  score.hbt_shadow_price = std::max(0.0, (target_util - 0.70) / 0.10);
  double displacement = 0.0;
  const double dbu_per_micron = std::max(1, block()->getDbUnitsPerMicron());
  for (dbInst* inst : candidate.cells) {
    const Point old_point = inst->getLocation();
    const Point new_point = candidate.positions.at(inst);
    displacement += std::hypot(new_point.x() - old_point.x(),
                               new_point.y() - old_point.y())
                    / dbu_per_micron;
  }
  score.displacement
      = displacement
        / std::max(1.0, options.max_displacement_um * candidate.cells.size());
  score.critical_path = worst_net;
  if (lower(options.mode) == "star3d" && !critical_paths_.empty()) {
    int transitions_before = 0;
    int transitions_after = 0;
    int shared_paths = 0;
    for (const PathRecord& path : critical_paths_) {
      if (!candidateTouchesPath(candidate, path)) {
        continue;
      }
      transitions_before += pathTransitionCount(path, nullptr, options);
      transitions_after += pathTransitionCount(path, &candidate, options);
      shared_paths++;
    }
    score.transitions_before = transitions_before;
    score.transitions_after = transitions_after;
    score.shared_paths = shared_paths;
    // A transition is a path-level event, not a fixed net delay.  Give the
    // event a unit cost in the deterministic proxy and retain a small local
    // placement-RC term so boundary sliding still has a tie-breaker.
    score.proxy_timing
        = static_cast<double>(transitions_after - transitions_before);
    score.timing = score.proxy_timing
                   + 0.05 * (new_hpwl - old_hpwl) / std::max(1.0, core_area_);
    score.hbt += score.hbt_shadow_price
                 * std::max(0.0, static_cast<double>(new_hbt - old_hbt));
  }
  if (score.hbt < 0.0 && score.timing <= 0.0) {
    score.reason = "CRITICAL_ZHOP_COLLAPSE";
  } else if (lower(options.mode) == "star3d"
             && score.transitions_after < score.transitions_before) {
    score.reason = score.transitions_before - score.transitions_after >= 2
                       ? "ISLAND_COLLAPSE"
                       : "BOUNDARY_SLIDE";
  } else if (score.timing < 0.0 || score.hpwl < 0.0) {
    score.reason = "CRITICAL_FANOUT_COLOCATE";
  } else if (score.density < 0.0) {
    score.reason = "DENSITY_RELIEF";
  } else if (score.thermal < 0.0) {
    score.reason = "THERMAL_DEALIGN";
  } else {
    score.reason = "CRITICAL_FANOUT_COLOCATE";
  }
  score.total = weights["timing"] * score.timing + weights["hpwl"] * score.hpwl
                + weights["hbt"] * score.hbt
                + weights["density"] * score.density
                + weights["thermal"] * score.thermal
                + weights["displacement"] * score.displacement;
  if (lower(options.mode) == "star3d" && !critical_paths_.empty()) {
    // Timing-first Pareto ordering: a transition increase cannot be bought by
    // density, thermal, or displacement improvements.  Equal-transition
    // candidates then use the ordinary proxy terms as deterministic tie-breaks.
    const double non_timing = score.total - weights["timing"] * score.timing;
    if (score.proxy_timing > 0.0) {
      score.total = 1.0e6 + non_timing;
    } else {
      score.total = 1000.0 * score.proxy_timing + non_timing;
    }
  }
  (void) moved_power;
  return score;
}

std::vector<Candidate> Runner::makeCandidates(
    const std::vector<dbInst*>& eligible_cells,
    const LolRefinerOptions& options,
    const std::map<std::string, dbMaster*>& pairs,
    const std::map<std::string, LogicalGroup>& groups) const
{
  std::map<dbInst*, std::vector<dbInst*>> neighbors;
  std::set<dbInst*> eligible_set(eligible_cells.begin(), eligible_cells.end());
  dbBlock* design = block();
  // Explicit route-feedback candidates already name the complete ECO
  // segment.  The same-net neighbor graph is only used by the automatic
  // candidate generator; constructing it for a forced segment scans every
  // net (and can be quadratic on bp_multi) without affecting the result.
  if (options.forced_cells.empty()) {
    for (dbNet* net : design->getNets()) {
      std::vector<dbInst*> connected;
      for (dbITerm* iterm : net->getITerms()) {
        if (eligible_set.count(iterm->getInst()) != 0) {
          connected.push_back(iterm->getInst());
        }
      }
      std::sort(connected.begin(), connected.end(), [](dbInst* lhs, dbInst* rhs) {
        return std::string(lhs->getConstName())
               < std::string(rhs->getConstName());
      });
      for (dbInst* lhs : connected) {
        for (dbInst* rhs : connected) {
          if (lhs != rhs
              && tierFromMaster(lhs->getMaster(), options)
                     == tierFromMaster(rhs->getMaster(), options)) {
            neighbors[lhs].push_back(rhs);
          }
        }
      }
    }
    for (auto& entry : neighbors) {
      std::sort(
          entry.second.begin(), entry.second.end(), [](dbInst* lhs, dbInst* rhs) {
            return std::string(lhs->getConstName())
                   < std::string(rhs->getConstName());
          });
      entry.second.erase(std::unique(entry.second.begin(), entry.second.end()),
                         entry.second.end());
    }
  }

  std::set<std::string> seen;
  std::vector<Candidate> candidates;
  const int segment_limit
      = std::max(1,
                 lower(options.mode) == "star3d"
                     ? std::min(std::max(1, options.max_segment_size),
                                std::max(1, options.max_cluster_size))
                     : std::max(1, options.max_cluster_size));
  std::string forced_preflight_failure;
  const auto prepare_candidate = [&](std::vector<dbInst*> cells,
                                     const bool route_feedback_forced,
                                     const bool find_legal_positions,
                                     Candidate& candidate) {
    const auto reject_preflight = [&](const char* reason) {
      if (route_feedback_forced) {
        forced_preflight_failure = reason;
      }
      return false;
    };
    if (cells.empty()) {
      return reject_preflight("EMPTY_SEGMENT");
    }
    std::sort(cells.begin(), cells.end(), [](dbInst* lhs, dbInst* rhs) {
      return std::string(lhs->getConstName())
             < std::string(rhs->getConstName());
    });
    candidate.cells = cells;
    candidate.from_tier = tierFromMaster(cells.front()->getMaster(), options);
    candidate.to_tier = opposite(candidate.from_tier);
    if (candidate.from_tier == Tier::Unknown) {
      return reject_preflight("UNKNOWN_FROM_TIER");
    }
    bool valid = true;
    for (dbInst* inst : cells) {
      if (tierFromMaster(inst->getMaster(), options) != candidate.from_tier) {
        valid = false;
        break;
      }
      auto pair_it = pairs.find(inst->getMaster()->getConstName());
      if (pair_it == pairs.end()) {
        valid = false;
        break;
      }
      candidate.targets[inst] = pair_it->second;
      for (dbITerm* iterm : inst->getITerms()) {
        bool clock_pin = false;
        if (sta_ != nullptr && sta_->network() != nullptr
            && sta_->getDbNetwork() != nullptr) {
          sta::Pin* pin = sta_->getDbNetwork()->dbToSta(iterm);
          clock_pin = pin != nullptr && sta_->network()->isRegClkPin(pin);
        }
        // Clock connectivity is frozen.  A data-register master swap keeps
        // the equivalent clock pin connected to the existing logical net, so
        // do not send that net through the signal-HBT topology rebuilder.
        if (iterm->getNet() != nullptr && !clock_pin) {
          candidate.bases.insert(logicalBase(iterm->getNet()));
        }
      }
    }
    if (!valid) {
      return reject_preflight("MIXED_TIER_OR_UNPAIRED_MASTER");
    }
    // Ordinary data registers may move only when every affected clock net is
    // already cross-tier or remains same-tier.  This makes
    // -allow_data_registers useful without creating a new clock HBT or
    // modifying the frozen clock topology.  The subsequent counterfactual
    // STA transaction still applies the independent hold hard guard.
    if (sta_ != nullptr && sta_->network() != nullptr
        && sta_->getDbNetwork() != nullptr) {
      std::set<std::string> checked_clock_bases;
      for (dbInst* inst : cells) {
        if (sta_->getInstanceType(inst) != sta::dbSta::STD_SEQUENTIAL) {
          continue;
        }
        for (dbITerm* iterm : inst->getITerms()) {
          sta::Pin* pin = sta_->getDbNetwork()->dbToSta(iterm);
          dbNet* net = iterm->getNet();
          if (pin == nullptr || net == nullptr
              || !sta_->network()->isRegClkPin(pin)) {
            continue;
          }
          const std::string base = logicalBase(net);
          if (!checked_clock_bases.insert(base).second) {
            continue;
          }
          const auto group_it = groups.find(base);
          if (group_it == groups.end()) {
            return reject_preflight("CLOCK_GROUP_MISSING");
          }
          bool before_bottom = false;
          bool before_upper = false;
          bool after_bottom = false;
          bool after_upper = false;
          for (const Endpoint& endpoint : uniqueEndpoints(group_it->second)) {
            const Tier before = endpoint.iterm != nullptr ? projectedTier(
                                    endpoint.iterm->getInst(), options, nullptr)
                                                          : endpoint.old_tier;
            const Tier after
                = endpoint.iterm != nullptr ? projectedTier(
                      endpoint.iterm->getInst(), options, &candidate.targets)
                                            : endpoint.old_tier;
            before_bottom = before_bottom || before == Tier::Bottom;
            before_upper = before_upper || before == Tier::Upper;
            after_bottom = after_bottom || after == Tier::Bottom;
            after_upper = after_upper || after == Tier::Upper;
          }
          if (lol::clockCrossingIncreases(
                  before_bottom, before_upper, after_bottom, after_upper)) {
            return reject_preflight("CLOCK_CROSSING_INCREASE");
          }
        }
      }
    }
    // Apply-time topology repair is transactional, but a candidate with an
    // endpoint whose tier is unknowable can still poison an otherwise valid
    // multi-candidate ECO and force the whole batch to roll back.  Perform
    // the same read-only endpoint preflight here so such candidates are
    // filtered before reciprocal matching; this preserves the hard
    // UNKNOWN_ENDPOINT_TIER guard without sacrificing valid neighbours.
    for (const std::string& base : candidate.bases) {
      const auto group_it = groups.find(base);
      if (group_it == groups.end()) {
        continue;
      }
      for (const Endpoint& endpoint : uniqueEndpoints(group_it->second)) {
        const Tier tier
            = endpoint.iterm != nullptr ? projectedTier(
                  endpoint.iterm->getInst(), options, &candidate.targets)
                                        : endpoint.old_tier;
        if (tier == Tier::Unknown) {
          return reject_preflight("UNKNOWN_ENDPOINT_TIER");
        }
      }
    }
    candidate.route_feedback_forced = route_feedback_forced;
    if (find_legal_positions && !legalPositions(candidate, options, groups)) {
      return reject_preflight("NO_LEGAL_TARGET_POSITION");
    }
    if (!find_legal_positions) {
      return true;
    }
    if (route_feedback_forced) {
      // The named segment is the route oracle's candidate.  Give it a stable
      // negative score so the forced-selection path accepts it without a
      // second full-chip STA/net-slack traversal.
      candidate.score.total = -1.0;
      candidate.score.proxy_timing = -1.0;
      candidate.score.shared_paths = 1;
    } else {
      candidate.score = scoreCandidate(candidate, options, groups);
    }
    if (lower(options.mode) == "star3d" && !critical_paths_.empty()
        && candidate.score.shared_paths == 0 && !route_feedback_forced) {
      // A path-centric STAR batch must not be filled by unrelated
      // density/thermal moves.  HBT collapse is the one deliberate
      // exception: it is path-neutral (no transition increase) but removes a
      // physical boundary that can dominate routed RC, so it remains a
      // reciprocal-ECO candidate when its HBT delta is strictly negative.
      const bool path_neutral_hbt_collapse
          = candidate.score.proxy_timing <= 0.0 && candidate.score.hbt < 0.0;
      if (!path_neutral_hbt_collapse) {
        return false;
      }
    }
    candidate.transition_before = candidate.score.transitions_before;
    candidate.transition_after = candidate.score.transitions_after;
    candidate.shared_paths = candidate.score.shared_paths;
    candidate.hbt_shadow_price = candidate.score.hbt_shadow_price;
    candidate.route_feedback_forced = route_feedback_forced;
    return true;
  };
  const auto emit_candidate
      = [&](std::vector<dbInst*> cells, const bool route_feedback_forced) {
          if (cells.empty()) {
            return;
          }
          std::sort(cells.begin(), cells.end(), [](dbInst* lhs, dbInst* rhs) {
            return std::string(lhs->getConstName())
                   < std::string(rhs->getConstName());
          });
          const std::string key = candidateKey(cells);
          if (seen.count(key) != 0) {
            return;
          }
          Candidate candidate;
          if (!prepare_candidate(
                  std::move(cells), route_feedback_forced, true, candidate)) {
            return;
          }
          seen.insert(key);
          candidates.push_back(std::move(candidate));
        };

  // Pack one side of an explicit reciprocal exchange into the row interval
  // released by the opposite side.  Unlike ordinary candidates, this is
  // allowed to use occupied target-tier space only because every occupying
  // instance in that interval is named in the reciprocal segment and moves
  // in the same ECO transaction.
  const auto exchange_positions = [&](Candidate& candidate,
                                      const std::vector<dbInst*>& released) {
    if (candidate.cells.empty() || released.empty()) {
      return false;
    }
    int min_x = std::numeric_limits<int>::max();
    int max_x = std::numeric_limits<int>::min();
    int row_y = released.front()->getLocation().y();
    bool single_released_row = true;
    std::set<dbInst*> released_set(released.begin(), released.end());
    for (dbInst* inst : released) {
      if (tierFromMaster(inst->getMaster(), options) != candidate.to_tier) {
        return false;
      }
      single_released_row
          = single_released_row && inst->getLocation().y() == row_y;
      const Box box = instBox(inst);
      min_x = std::min(min_x, box.x1);
      max_x = std::max(max_x, box.x2);
    }
    std::vector<Box> occupied;
    for (dbInst* inst : design->getInsts()) {
      if (released_set.count(inst) != 0 || isHbt(inst)
          || tierFromMaster(inst->getMaster(), options) != candidate.to_tier) {
        continue;
      }
      occupied.push_back(instBox(inst));
    }
    const int dbu_per_micron = std::max(1, design->getDbUnitsPerMicron());
    const int max_displacement = static_cast<int>(std::round(
        std::max(0.0, options.max_displacement_um) * dbu_per_micron));

    // A path island normally spans many placement rows.  Treat the cells on
    // the opposite side as transactionally released, then place the wider
    // cells first into the nearest legal free intervals on that tier.  This
    // is the multi-row counterpart of the interval exchange below: capacity
    // remains reciprocal, every site is checked against the post-release
    // occupancy, and the ordinary per-cell displacement guard still applies.
    if (!single_released_row) {
      std::vector<dbInst*> packing_order = candidate.cells;
      std::stable_sort(
          packing_order.begin(),
          packing_order.end(),
          [&candidate](dbInst* lhs, dbInst* rhs) {
            const int lhs_width
                = static_cast<int>(candidate.targets.at(lhs)->getWidth());
            const int rhs_width
                = static_cast<int>(candidate.targets.at(rhs)->getWidth());
            if (lhs_width != rhs_width) {
              return lhs_width > rhs_width;
            }
            return std::string(lhs->getConstName())
                   < std::string(rhs->getConstName());
          });
      std::vector<Box> trial_occupied = occupied;
      std::map<dbInst*, Point> trial_positions;
      for (dbInst* inst : packing_order) {
        dbMaster* target = candidate.targets.at(inst);
        const int target_width = static_cast<int>(target->getWidth());
        const Point original = inst->getLocation();
        bool found = false;
        int best_cost = std::numeric_limits<int>::max();
        Point best_point;
        dbRow* best_row = nullptr;
        for (dbRow* row : design->getRows()) {
          const Rect row_box = row->getBBox();
          const int y = row_box.yMin();
          if (std::abs(y - original.y()) > max_displacement) {
            continue;
          }
          std::vector<std::pair<int, int>> blockers;
          for (const Box& box : trial_occupied) {
            if (box.y2 <= row_box.yMin() || box.y1 >= row_box.yMax()
                || box.x2 <= row_box.xMin() || box.x1 >= row_box.xMax()) {
              continue;
            }
            blockers.emplace_back(std::max(box.x1, row_box.xMin()),
                                  std::min(box.x2, row_box.xMax()));
          }
          std::sort(blockers.begin(), blockers.end());
          std::vector<std::pair<int, int>> merged;
          for (const auto& blocker : blockers) {
            if (merged.empty() || blocker.first > merged.back().second) {
              merged.push_back(blocker);
            } else {
              merged.back().second
                  = std::max(merged.back().second, blocker.second);
            }
          }
          const int spacing = std::max(1, row->getSpacing());
          const int origin_x = row->getOrigin().x();
          const auto align_up = [&](const int x) {
            return origin_x
                   + static_cast<int>(
                         std::ceil(static_cast<double>(x - origin_x) / spacing))
                         * spacing;
          };
          const auto align_down = [&](const int x) {
            return origin_x
                   + static_cast<int>(std::floor(
                         static_cast<double>(x - origin_x) / spacing))
                         * spacing;
          };
          int gap_begin = row_box.xMin();
          for (size_t gap_index = 0; gap_index <= merged.size(); gap_index++) {
            const int gap_end = gap_index < merged.size()
                                    ? merged[gap_index].first
                                    : row_box.xMax();
            const int allowed_begin
                = std::max(gap_begin, original.x() - max_displacement);
            const int allowed_end = std::min(gap_end - target_width,
                                             original.x() + max_displacement);
            if (allowed_begin <= allowed_end) {
              const int first = align_up(allowed_begin);
              const int last = align_down(allowed_end);
              if (first <= last) {
                const int nearest = std::max(
                    first,
                    std::min(last, align_down(original.x() + spacing / 2)));
                const Point point(nearest, y);
                const int cost = std::abs(nearest - original.x())
                                 + std::abs(y - original.y());
                if (cost < best_cost
                    && pointInRow(point,
                                  target,
                                  row,
                                  max_displacement,
                                  original,
                                  trial_occupied)) {
                  found = true;
                  best_cost = cost;
                  best_point = point;
                  best_row = row;
                }
              }
            }
            if (gap_index < merged.size()) {
              gap_begin = std::max(gap_begin, merged[gap_index].second);
            }
          }
        }
        if (!found || best_row == nullptr) {
          return false;
        }
        trial_positions[inst] = best_point;
        trial_occupied.push_back(boxAt(best_point, target));
      }
      candidate.positions = std::move(trial_positions);
      return true;
    }

    dbRow* exchange_row = nullptr;
    for (dbRow* row : design->getRows()) {
      const Rect row_box = row->getBBox();
      if (row_y == row_box.yMin() && min_x >= row_box.xMin()
          && max_x <= row_box.xMax()) {
        exchange_row = row;
        break;
      }
    }
    if (exchange_row == nullptr) {
      return false;
    }
    const int spacing = std::max(1, exchange_row->getSpacing());
    const int origin_x = exchange_row->getOrigin().x();
    int first_x = origin_x
                  + static_cast<int>(std::ceil(
                        static_cast<double>(min_x - origin_x) / spacing))
                        * spacing;
    for (int start_x = first_x; start_x <= max_x; start_x += spacing) {
      std::map<dbInst*, Point> trial_positions;
      std::vector<Box> trial_occupied = occupied;
      int x = start_x;
      bool fits = true;
      for (dbInst* inst : candidate.cells) {
        dbMaster* target = candidate.targets.at(inst);
        const Point point(x, row_y);
        if (x + static_cast<int>(target->getWidth()) > max_x
            || !pointInRow(point,
                           target,
                           exchange_row,
                           max_displacement,
                           inst->getLocation(),
                           trial_occupied)) {
          fits = false;
          break;
        }
        trial_positions[inst] = point;
        trial_occupied.push_back(boxAt(point, target));
        x += static_cast<int>(target->getWidth());
      }
      if (fits) {
        candidate.positions = std::move(trial_positions);
        return true;
      }
    }

    // The released cells can overlap on repaired pre-route checkpoints (for
    // example, two timing buffers inserted at the same logical boundary), so
    // their bounding interval is occasionally smaller than the reciprocal
    // segment's total width.  The exchange is still area neutral and legal if
    // the opposite segment can use nearby whitespace on the released tier.
    // Search such whitespace deterministically while excluding only the cells
    // that move in this same transaction.  Every member retains the ordinary
    // per-axis displacement and row/site guards enforced by pointInRow().
    std::vector<dbRow*> nearby_rows;
    for (dbRow* row : design->getRows()) {
      nearby_rows.push_back(row);
    }
    std::stable_sort(nearby_rows.begin(),
                     nearby_rows.end(),
                     [row_y](dbRow* lhs, dbRow* rhs) {
                       const int lhs_y = lhs->getBBox().yMin();
                       const int rhs_y = rhs->getBBox().yMin();
                       if (std::abs(lhs_y - row_y) != std::abs(rhs_y - row_y)) {
                         return std::abs(lhs_y - row_y)
                                < std::abs(rhs_y - row_y);
                       }
                       return std::string(lhs->getConstName())
                              < std::string(rhs->getConstName());
                     });
    for (dbRow* row : nearby_rows) {
      const Rect row_box = row->getBBox();
      const int y = row_box.yMin();
      int total_width = 0;
      int start_low = row_box.xMin();
      int start_high = row_box.xMax();
      bool y_legal = true;
      for (dbInst* inst : candidate.cells) {
        dbMaster* target = candidate.targets.at(inst);
        const Point original = inst->getLocation();
        if (std::abs(y - original.y()) > max_displacement) {
          y_legal = false;
          break;
        }
        start_low = std::max(start_low,
                             original.x() - max_displacement - total_width);
        start_high = std::min(start_high,
                              original.x() + max_displacement - total_width);
        total_width += static_cast<int>(target->getWidth());
      }
      if (!y_legal) {
        continue;
      }
      start_high = std::min(start_high, row_box.xMax() - total_width);
      if (start_low > start_high) {
        continue;
      }
      const int row_spacing = std::max(1, row->getSpacing());
      const int row_origin = row->getOrigin().x();
      const auto align_up = [&](const int x) {
        return row_origin
               + static_cast<int>(std::ceil(static_cast<double>(x - row_origin)
                                            / row_spacing))
                     * row_spacing;
      };
      const auto align_nearest = [&](const int x) {
        return row_origin
               + static_cast<int>(std::llround(
                     static_cast<double>(x - row_origin) / row_spacing))
                     * row_spacing;
      };
      const int first = align_up(start_low);
      const int last
          = row_origin
            + static_cast<int>(std::floor(
                  static_cast<double>(start_high - row_origin) / row_spacing))
                  * row_spacing;
      if (first > last) {
        continue;
      }
      const int preferred
          = std::max(first, std::min(last, align_nearest(min_x)));
      const int max_steps = (last - first) / row_spacing;
      for (int step = 0; step <= max_steps; step++) {
        for (const int sign :
             (step == 0 ? std::vector<int>{0} : std::vector<int>{1, -1})) {
          const int start_x = preferred + sign * step * row_spacing;
          if (start_x < first || start_x > last) {
            continue;
          }
          std::map<dbInst*, Point> trial_positions;
          std::vector<Box> trial_occupied = occupied;
          int x = start_x;
          bool fits = true;
          for (dbInst* inst : candidate.cells) {
            dbMaster* target = candidate.targets.at(inst);
            const Point point(x, y);
            if (!pointInRow(point,
                            target,
                            row,
                            max_displacement,
                            inst->getLocation(),
                            trial_occupied)) {
              fits = false;
              break;
            }
            trial_positions[inst] = point;
            trial_occupied.push_back(boxAt(point, target));
            x += static_cast<int>(target->getWidth());
          }
          if (fits) {
            candidate.positions = std::move(trial_positions);
            return true;
          }
        }
      }
    }
    return false;
  };

  // A routed checkpoint can reveal a boundary whose real RC sensitivity is
  // absent from placement parasitics.  Keep that feedback reproducible by
  // resolving an explicit named segment against this exact input, then run it
  // through the same legality and counterfactual-STA machinery as every other
  // candidate.  Missing or frozen cells are a hard experiment error instead
  // of silently falling back to an unrelated candidate.
  if (!options.forced_cells.empty()) {
    std::vector<dbInst*> forced;
    std::vector<std::string> ineligible_forced;
    for (const std::string& name : options.forced_cells) {
      dbInst* inst = design->findInst(name.c_str());
      if (inst == nullptr || eligible_set.count(inst) == 0) {
        ineligible_forced.push_back(name);
        continue;
      }
      forced.push_back(inst);
    }
    if (!ineligible_forced.empty()) {
      std::ostringstream message;
      message << "STAR-3D forced cells are not eligible:";
      for (const std::string& name : ineligible_forced) {
        message << " " << name;
      }
      throw std::runtime_error(message.str());
    }
    if (options.forced_reciprocal_cells.empty()) {
      emit_candidate(std::move(forced), true);
    } else {
      std::vector<dbInst*> reciprocal_cells;
      std::vector<std::string> ineligible_reciprocal;
      for (const std::string& name : options.forced_reciprocal_cells) {
        dbInst* inst = design->findInst(name.c_str());
        if (inst == nullptr || eligible_set.count(inst) == 0) {
          ineligible_reciprocal.push_back(name);
          continue;
        }
        reciprocal_cells.push_back(inst);
      }
      if (!ineligible_reciprocal.empty()) {
        std::ostringstream message;
        message << "STAR-3D forced reciprocal cells are not eligible:";
        for (const std::string& name : ineligible_reciprocal) {
          message << " " << name;
        }
        throw std::runtime_error(message.str());
      }
      Candidate forward;
      Candidate reciprocal;
      if (!prepare_candidate(forced, true, false, forward)
          || !prepare_candidate(reciprocal_cells, true, false, reciprocal)
          || forward.from_tier != reciprocal.to_tier
          || forward.to_tier != reciprocal.from_tier
          || !exchange_positions(forward, reciprocal_cells)
          || !exchange_positions(reciprocal, forced)) {
        throw std::runtime_error(
            "STAR-3D forced reciprocal exchange failed legality preflight");
      }
      for (Candidate* candidate : {&forward, &reciprocal}) {
        candidate->score = scoreCandidate(*candidate, options, groups);
        candidate->transition_before = candidate->score.transitions_before;
        candidate->transition_after = candidate->score.transitions_after;
        candidate->shared_paths = candidate->score.shared_paths;
        candidate->hbt_shadow_price = candidate->score.hbt_shadow_price;
        candidate->route_feedback_forced = true;
        seen.insert(candidateKey(candidate->cells));
        candidates.push_back(std::move(*candidate));
      }
    }
    const int expected_forced_candidates
        = options.forced_reciprocal_cells.empty() ? 1 : 2;
    int forced_candidates = 0;
    for (const Candidate& candidate : candidates) {
      forced_candidates += candidate.route_feedback_forced ? 1 : 0;
    }
    if (forced_candidates != expected_forced_candidates) {
      throw std::runtime_error(
          "STAR-3D forced segment failed candidate legality preflight: "
          + (forced_preflight_failure.empty() ? std::string("UNKNOWN")
                                              : forced_preflight_failure));
    }

    // Explicit route-feedback experiments name the complete candidate (and,
    // when requested, its reciprocal capacity donor).  No automatically
    // generated candidate can be selected in that mode, so avoid spending
    // most of the runtime enumerating and scoring the full JPEG path/cone
    // space.  The named candidates still pass the same legality, topology,
    // scoring, counterfactual-STA, and transactional-apply checks below.
    std::sort(candidates.begin(),
              candidates.end(),
              [](const Candidate& lhs, const Candidate& rhs) {
                if (lhs.score.total != rhs.score.total) {
                  return lhs.score.total < rhs.score.total;
                }
                return candidateKey(lhs.cells) < candidateKey(rhs.cells);
              });
    return candidates;
  }

  // Path segments are emitted first.  A segment is a contiguous run of cells
  // on one tier in a complete STA path; every bounded subsegment is considered
  // so an island can collapse without moving an unrelated fanout cone.
  if (lower(options.mode) == "star3d") {
    for (const PathRecord& path : critical_paths_) {
      size_t run_begin = 0;
      while (run_begin < path.cells.size()) {
        const Tier run_tier = path.tiers[run_begin];
        size_t run_end = run_begin + 1;
        while (run_end < path.cells.size() && path.tiers[run_end] == run_tier
               && eligible_set.count(path.cells[run_end]) != 0) {
          run_end++;
        }
        if (run_tier != Tier::Unknown
            && eligible_set.count(path.cells[run_begin]) != 0) {
          for (size_t start = run_begin; start < run_end; start++) {
            std::vector<dbInst*> segment;
            for (size_t end = start;
                 end < run_end
                 && end < start + static_cast<size_t>(segment_limit);
                 end++) {
              segment.push_back(path.cells[end]);
              emit_candidate(segment, false);
            }
          }
        }
        run_begin = run_end;
      }
    }
  }

  // Retain the original same-net cluster candidates as a complementary cone
  // move generator.  STAR-3D scores these with the same complete-path model,
  // while legacy mode remains byte-for-byte equivalent in candidate scope.
  for (dbInst* seed : eligible_cells) {
    std::vector<dbInst*> cluster{seed};
    std::set<dbInst*> visited{seed};
    for (dbInst* neighbor : neighbors[seed]) {
      if (static_cast<int>(cluster.size()) >= segment_limit) {
        break;
      }
      if (visited.insert(neighbor).second) {
        cluster.push_back(neighbor);
      }
    }
    emit_candidate(std::vector<dbInst*>{seed}, false);
    if (cluster.size() > 1) {
      emit_candidate(cluster, false);
    }
  }
  std::sort(candidates.begin(),
            candidates.end(),
            [](const Candidate& lhs, const Candidate& rhs) {
              if (lhs.score.total != rhs.score.total) {
                return lhs.score.total < rhs.score.total;
              }
              return candidateKey(lhs.cells) < candidateKey(rhs.cells);
            });
  return candidates;
}

std::vector<Endpoint> uniqueEndpoints(const LogicalGroup& group)
{
  std::vector<Endpoint> endpoints;
  std::set<dbITerm*> iterms;
  std::set<dbBTerm*> bterms;
  for (const Endpoint& endpoint : group.endpoints) {
    if (endpoint.iterm != nullptr && iterms.insert(endpoint.iterm).second) {
      endpoints.push_back(endpoint);
    } else if (endpoint.bterm != nullptr
               && bterms.insert(endpoint.bterm).second) {
      endpoints.push_back(endpoint);
    }
  }
  return endpoints;
}

dbNet* findOrCreateNet(dbBlock* design,
                       const std::string& name,
                       odb::dbSigType signal_type)
{
  dbNet* net = design->findNet(name.c_str());
  if (net == nullptr) {
    net = dbNet::create(design, name.c_str(), true);
    if (net != nullptr) {
      net->setSigType(signal_type);
    }
  }
  return net;
}

dbITerm* findHbtPin(dbInst* hbt, const char* pin_name)
{
  dbITerm* pin = hbt->findITerm(pin_name);
  if (pin != nullptr) {
    return pin;
  }
  for (dbITerm* iterm : hbt->getITerms()) {
    if (lower(iterm->getName()) == lower(pin_name)) {
      return iterm;
    }
  }
  return nullptr;
}

dbMaster* findMasterByName(dbDatabase* db, const std::string& name)
{
  if (db == nullptr) {
    return nullptr;
  }
  if (dbMaster* master = db->findMaster(name.c_str())) {
    return master;
  }
  for (auto* lib : db->getLibs()) {
    if (dbMaster* master = lib->findMaster(name.c_str())) {
      return master;
    }
  }
  return nullptr;
}

bool Runner::rebuildTopology(const Candidate& candidate,
                             const LolRefinerOptions& options,
                             const std::map<std::string, LogicalGroup>& groups,
                             ApplyResult& result)
{
  dbBlock* design = block();
  if (design == nullptr) {
    result.reason = "NO_BLOCK";
    return false;
  }

  // Validate every endpoint before disconnecting anything.  In particular,
  // an unsuffixed control net can have an endpoint whose tier is not encoded
  // in the physical net name.  Failing after the first disconnect leaves an
  // ECO journal that older OpenDB revisions do not fully restore on undo,
  // which can make a rejected batch look like an endpoint-hash mutation.
  // Preflight keeps the topology transaction atomic even on those revisions.
  for (const std::string& base : candidate.bases) {
    const auto group_it = groups.find(base);
    if (group_it == groups.end()) {
      continue;
    }
    const LogicalGroup& group = group_it->second;
    for (dbNet* net : group.nets) {
      if (net->getWire() != nullptr || !net->getSWires().empty()) {
        result.reason = "ROUTED_NET_REJECTED";
        return false;
      }
    }
    for (const Endpoint& endpoint : uniqueEndpoints(group)) {
      const Tier tier
          = endpoint.iterm != nullptr ? projectedTier(
                endpoint.iterm->getInst(), options, &candidate.targets)
                                      : endpoint.old_tier;
      if (tier == Tier::Unknown) {
        result.reason = "UNKNOWN_ENDPOINT_TIER";
        return false;
      }
    }
  }

  for (const std::string& base : candidate.bases) {
    const auto group_it = groups.find(base);
    if (group_it == groups.end()) {
      continue;
    }
    LogicalGroup group = group_it->second;
    for (dbNet* net : group.nets) {
      if (net->getWire() != nullptr || !net->getSWires().empty()) {
        result.reason = "ROUTED_NET_REJECTED";
        return false;
      }
    }
    std::vector<Endpoint> endpoints = uniqueEndpoints(group);
    std::set<Tier> endpoint_tiers;
    Tier driver_tier = Tier::Unknown;
    for (const Endpoint& endpoint : endpoints) {
      if (endpoint.iterm != nullptr) {
        const Tier tier = projectedTier(
            endpoint.iterm->getInst(), options, &candidate.targets);
        if (tier != Tier::Unknown) {
          endpoint_tiers.insert(tier);
        }
        if (endpoint.iterm->isOutputSignal() && driver_tier == Tier::Unknown) {
          driver_tier = tier;
        }
      } else if (endpoint.bterm != nullptr) {
        const Tier tier = endpoint.old_tier;
        if (tier != Tier::Unknown) {
          endpoint_tiers.insert(tier);
        }
        if ((endpoint.bterm->getIoType() == odb::dbIoType::INPUT
             || endpoint.bterm->getIoType() == odb::dbIoType::INOUT)
            && driver_tier == Tier::Unknown) {
          driver_tier = tier;
        }
      }
    }
    if (driver_tier == Tier::Unknown && !endpoint_tiers.empty()) {
      driver_tier = *endpoint_tiers.begin();
    }
    const bool cross_die = endpoint_tiers.size() > 1;

    dbNet* bottom_net = design->findNet((base + "_BOT").c_str());
    dbNet* upper_net = design->findNet((base + "_TOP").c_str());
    if (bottom_net == nullptr && !cross_die
        && endpoint_tiers.count(Tier::Bottom)) {
      bottom_net = findOrCreateNet(
          design, base + "_BOT", group.nets.front()->getSigType());
    }
    if (upper_net == nullptr && !cross_die
        && endpoint_tiers.count(Tier::Upper)) {
      upper_net = findOrCreateNet(
          design, base + "_TOP", group.nets.front()->getSigType());
    }
    if (cross_die) {
      if (bottom_net == nullptr) {
        bottom_net = findOrCreateNet(
            design, base + "_BOT", group.nets.front()->getSigType());
      }
      if (upper_net == nullptr) {
        upper_net = findOrCreateNet(
            design, base + "_TOP", group.nets.front()->getSigType());
      }
    }
    if ((endpoint_tiers.count(Tier::Bottom) && bottom_net == nullptr)
        || (endpoint_tiers.count(Tier::Upper) && upper_net == nullptr)) {
      result.reason = "NET_CREATE_FAILED";
      return false;
    }

    for (const Endpoint& endpoint : endpoints) {
      if (endpoint.iterm != nullptr) {
        endpoint.iterm->disconnect();
      } else if (endpoint.bterm != nullptr) {
        endpoint.bterm->disconnect();
      }
    }
    for (dbInst* hbt : group.hbts) {
      std::vector<dbITerm*> hbt_terms;
      for (dbITerm* iterm : hbt->getITerms()) {
        hbt_terms.push_back(iterm);
      }
      for (dbITerm* iterm : hbt_terms) {
        iterm->disconnect();
      }
    }

    for (const Endpoint& endpoint : endpoints) {
      Tier tier = endpoint.old_tier;
      if (endpoint.iterm != nullptr) {
        tier = projectedTier(
            endpoint.iterm->getInst(), options, &candidate.targets);
      }
      dbNet* target_net = tier == Tier::Bottom ? bottom_net : upper_net;
      if (target_net == nullptr || tier == Tier::Unknown) {
        result.reason = "UNKNOWN_ENDPOINT_TIER";
        return false;
      }
      if (endpoint.iterm != nullptr) {
        endpoint.iterm->connect(target_net);
      } else if (endpoint.bterm != nullptr) {
        endpoint.bterm->connect(target_net);
      }
    }

    if (cross_die) {
      if (group.hbts.size() > 1) {
        result.reason = "MULTIPLE_HBT_REJECTED";
        return false;
      }
      const Tier input_tier
          = driver_tier == Tier::Unknown ? Tier::Bottom : driver_tier;
      const std::string hbt_master_name = input_tier == Tier::Bottom
                                              ? options.hbt_bottom_master
                                              : options.hbt_upper_master;
      dbMaster* hbt_master = findMasterByName(db_, hbt_master_name);
      if (hbt_master == nullptr) {
        result.reason = "HBT_MASTER_NOT_FOUND";
        return false;
      }
      dbInst* hbt = group.hbts.empty() ? nullptr : group.hbts.front();
      if (hbt == nullptr) {
        const std::string hbt_name = "HBT_3D_" + stableHex(fnv1a(base));
        std::string unique_name = hbt_name;
        int suffix = 0;
        while (design->findInst(unique_name.c_str()) != nullptr) {
          unique_name = hbt_name + "_" + std::to_string(++suffix);
        }
        hbt = dbInst::create(design, hbt_master, unique_name.c_str(), true);
        if (hbt == nullptr) {
          result.reason = "HBT_CREATE_FAILED";
          return false;
        }
        result.hbt_created++;
        Point desired = core_.ll();
        if (!endpoints.empty()) {
          desired = endpoints.front().iterm != nullptr
                        ? endpoints.front().iterm->getInst()->getLocation()
                        : termCenter(endpoints.front().bterm);
        }
        // Coordinate quantization and TerminalSpacing are independent.
        // The former is 0.01 um (the converted-input coordinate unit), NOT
        // a manufacturing site pitch.  Keep the existing HBTs fixed and find
        // the nearest location outside every terminal's rectangular keepout.
        // Searching arrangement boundaries avoids a dense quantum-by-quantum
        // scan.  Failure remains inside the caller's ECO/undo transaction.
        const int quantum = std::max(1, design->getDbUnitsPerMicron() / 100);
        const int spacing = hbtSpacingDbu(options, design);
        const Rect die = design->getDieArea();
        std::vector<lol::GeometryBox> obstacles;
        for (dbInst* other : design->getInsts()) {
          if (other != hbt && isHbt(other)) {
            obstacles.push_back(hbtBox(other));
          }
        }
        int x = 0;
        int y = 0;
        if (!lol::nearestLegalHbtLocation(
                {die.xMin(), die.yMin(), die.xMax(), die.yMax()},
                hbt_master->getWidth(),
                hbt_master->getHeight(),
                spacing,
                quantum,
                desired.x(),
                desired.y(),
                obstacles,
                x,
                y)) {
          result.reason = "HBT_TERMINAL_SPACING_PLACEMENT_FAILED";
          return false;
        }
        hbt->setLocation(x, y);
        hbt->setPlacementStatus(odb::dbPlacementStatus::PLACED);
      } else if (hbt->getMaster() != hbt_master) {
        // HBT direction masters intentionally have opposite pin directions,
        // so dbInst::swapMaster rejects them as non-equivalent.  Replace the
        // disconnected instance inside the ECO transaction while preserving
        // its stable name and grid location; rollback restores both objects.
        const std::string hbt_name = hbt->getConstName();
        const Point hbt_location = hbt->getLocation();
        const auto hbt_orientation = hbt->getOrient();
        const auto hbt_status = hbt->getPlacementStatus();
        dbInst::destroy(hbt);
        hbt = dbInst::create(design, hbt_master, hbt_name.c_str(), true);
        if (hbt == nullptr) {
          result.reason = "HBT_DIRECTION_FLIP_FAILED";
          return false;
        }
        hbt->setOrient(hbt_orientation);
        hbt->setLocation(hbt_location.x(), hbt_location.y());
        hbt->setPlacementStatus(hbt_status);
        result.hbt_flipped++;
      }
      dbITerm* bot_pin = findHbtPin(hbt, "BOT");
      dbITerm* top_pin = findHbtPin(hbt, "TOP");
      if (bot_pin == nullptr || top_pin == nullptr) {
        result.reason = "HBT_PIN_MISMATCH";
        return false;
      }
      bot_pin->connect(bottom_net);
      top_pin->connect(upper_net);
    } else {
      for (dbInst* hbt : group.hbts) {
        dbInst::destroy(hbt);
        result.hbt_deleted++;
      }
    }
  }
  return true;
}

ApplyResult Runner::applyCandidate(
    const Candidate& candidate,
    const LolRefinerOptions& options,
    const std::map<std::string, LogicalGroup>& groups)
{
  ApplyResult result;
  for (dbInst* inst : candidate.cells) {
    if (!inst->swapMaster(candidate.targets.at(inst))) {
      result.reason = "MASTER_SWAP_FAILED";
      return result;
    }
    const Point position = candidate.positions.at(inst);
    inst->setLocation(position.x(), position.y());
    inst->setPlacementStatus(odb::dbPlacementStatus::PLACED);
  }
  if (!rebuildTopology(candidate, options, groups, result)) {
    return result;
  }
  // Metadata is deliberately deferred until the accepted transaction.  DB
  // properties are not part of OpenDB's ECO undo contract, whereas annotate()
  // deterministically reconstructs every 3d_* property from the final state.
  result.ok = true;
  return result;
}

CheckSummary Runner::checkState(const LolRefinerOptions& options) const
{
  CheckSummary summary;
  dbBlock* design = block();
  if (design == nullptr) {
    summary.ok = false;
    summary.violations.push_back("NO_BLOCK");
    return summary;
  }
  const auto pairs = pairedMasters(options);
  // Standard-cell row membership is determined by the row's y coordinate.
  // Index rows once so the large-design audit does not rescan every row for
  // every instance (bp_multi has ~142k cells but only 564 rows).
  std::unordered_map<int, std::vector<dbRow*>> rows_by_y;
  rows_by_y.reserve(design->getRows().size());
  for (dbRow* row : design->getRows()) {
    rows_by_y[row->getBBox().yMin()].push_back(row);
  }
  std::map<Tier, std::vector<std::pair<dbInst*, Box>>> placed;
  for (dbInst* inst : design->getInsts()) {
    if (isHbt(inst) || !inst->isCore()) {
      continue;
    }
    const Tier tier = tierFromMaster(inst->getMaster(), options);
    if (tier == Tier::Unknown) {
      continue;
    }
    placed[tier].push_back({inst, instBox(inst)});
    if (tier == Tier::Bottom) {
      summary.bottom_cells++;
    } else {
      summary.upper_cells++;
    }
    if (pairs.find(inst->getMaster()->getConstName()) == pairs.end()) {
      summary.pairing_violations++;
    }
    bool in_row = false;
    const Box box = instBox(inst);
    const auto row_it = rows_by_y.find(box.y1);
    const std::vector<dbRow*>* row_candidates =
        row_it == rows_by_y.end() ? nullptr : &row_it->second;
    const auto check_row = [&](dbRow* row) {
      const Rect row_box = row->getBBox();
      const Point origin = row->getOrigin();
      const int spacing = std::max(1, row->getSpacing());
      if (box.x1 >= row_box.xMin() && box.x2 <= row_box.xMax()
          && box.y1 >= row_box.yMin() && box.y2 <= row_box.yMax()
          && (box.x1 - origin.x()) % spacing == 0) {
        return true;
      }
      return false;
    };
    if (row_candidates != nullptr) {
      for (dbRow* row : *row_candidates) {
        if (check_row(row)) {
          in_row = true;
          break;
        }
      }
    } else {
      for (dbRow* row : design->getRows()) {
        if (check_row(row)) {
          in_row = true;
          break;
        }
      }
    }
    if (!in_row) {
      summary.row_violations++;
    }
  }
  for (auto& entry : placed) {
    auto& cells = entry.second;
    std::sort(cells.begin(), cells.end(), [](const auto& lhs, const auto& rhs) {
      if (lhs.second.x1 != rhs.second.x1) {
        return lhs.second.x1 < rhs.second.x1;
      }
      return lhs.second.y1 < rhs.second.y1;
    });
    for (size_t index = 0; index < cells.size(); index++) {
      for (size_t next = index + 1;
           next < cells.size()
           && cells[next].second.x1 < cells[index].second.x2;
           next++) {
        if (overlaps(cells[index].second, cells[next].second)) {
          summary.overlap_violations++;
          if (summary.violations.size() < 100) {
            summary.violations.push_back(
                std::string("OVERLAP:") + cells[index].first->getConstName()
                + ":" + cells[next].first->getConstName());
          }
        }
      }
    }
  }

  checkHbtGeometry(options, summary);

  const auto groups = logicalGroups({});
  for (const auto& entry : groups) {
    const LogicalGroup& group = entry.second;
    std::set<Tier> tiers;
    for (const Endpoint& endpoint : group.endpoints) {
      if (endpoint.iterm != nullptr) {
        tiers.insert(
            tierFromMaster(endpoint.iterm->getInst()->getMaster(), options));
      } else if (endpoint.bterm != nullptr) {
        tiers.insert(endpoint.old_tier);
      }
    }
    // A split logical net can legitimately have one driver on each die.
    // Check fanout on each physical segment instead of summing both tiers.
    for (dbNet* net : group.nets) {
      int drivers = 0;
      for (dbITerm* iterm : net->getITerms()) {
        if (!isHbt(iterm->getInst()) && iterm->isOutputSignal()) {
          drivers++;
        }
      }
      for (dbBTerm* bterm : net->getBTerms()) {
        if (bterm->getIoType() == odb::dbIoType::INPUT
            || bterm->getIoType() == odb::dbIoType::INOUT) {
          drivers++;
        }
      }
      if (!lol::singleDriverAllowed(drivers)) {
        summary.fanout_violations++;
      }
    }
    // A moved cell can leave an empty *_BOT or *_TOP segment behind.  The
    // logical topology is defined by live non-HBT endpoints, not by those
    // stale net shells.  A shared unsuffixed control net (for example the
    // clock port) is intentionally allowed to feed both dies directly; only
    // an explicitly partitioned pair of *_BOT/*_TOP physical segments
    // requires an HBT topology transaction.
    std::set<Tier> net_tiers;
    for (dbNet* net : group.nets) {
      const Tier net_tier = tierFromNet(net);
      if (net_tier != Tier::Unknown) {
        net_tiers.insert(net_tier);
      }
    }
    const bool partitioned_segments = net_tiers.count(Tier::Bottom) != 0
                                      && net_tiers.count(Tier::Upper) != 0;
    const bool cross_die = partitioned_segments
                           && tiers.count(Tier::Bottom) != 0
                           && tiers.count(Tier::Upper) != 0;
    if (cross_die && group.hbts.empty()) {
      summary.topology_violations++;
      if (summary.violations.size() < 100) {
        std::ostringstream violation;
        violation << "MISSING_HBT:" << entry.first << ":tiers=";
        if (tiers.count(Tier::Bottom) != 0) {
          violation << "bottom";
        }
        if (tiers.count(Tier::Upper) != 0) {
          violation << ",upper";
        }
        violation << ":nets=";
        for (size_t index = 0; index < group.nets.size(); index++) {
          if (index != 0) {
            violation << ",";
          }
          violation << group.nets[index]->getConstName();
        }
        summary.violations.push_back(violation.str());
      }
    }
    if (!cross_die && !group.hbts.empty()) {
      summary.topology_violations++;
      if (summary.violations.size() < 100) {
        std::ostringstream violation;
        violation << "ORPHAN_HBT:" << entry.first << ":nets=";
        for (size_t index = 0; index < group.nets.size(); index++) {
          if (index != 0) {
            violation << ",";
          }
          violation << group.nets[index]->getConstName();
        }
        summary.violations.push_back(violation.str());
      }
    }
  }
  summary.ok
      = summary.row_violations == 0 && summary.overlap_violations == 0
        && summary.hbt_grid_violations == 0
        && summary.hbt_module_violations == 0 && summary.pairing_violations == 0
        && summary.fanout_violations == 0 && summary.topology_violations == 0;
  return summary;
}

void Runner::checkHbtGeometry(const LolRefinerOptions& options,
                              CheckSummary& summary) const
{
  dbBlock* design = block();
  const int spacing = hbtSpacingDbu(options, design);
  const int quantum = std::max(1, design->getDbUnitsPerMicron() / 100);
  const Rect die = design->getDieArea();
  summary.hbt_spacing_dbu = spacing;
  summary.hbt_coordinate_quantum_dbu = quantum;
  const auto record = [&](const std::string& identity,
                          const int64_t deficit_x,
                          const int64_t deficit_y) {
    // Keep every identity for the transaction guard, independently of the
    // human-readable diagnostic list's truncation limit.
    summary.hbt_geometry_violations[identity] = {deficit_x, deficit_y};
    if (summary.violations.size() < 100) {
      summary.violations.push_back(identity);
    }
  };
  std::vector<std::pair<dbInst*, lol::GeometryBox>> hbts;
  for (dbInst* inst : design->getInsts()) {
    if (!isHbt(inst)) {
      continue;
    }
    const std::string name = inst->getConstName();
    const auto box = hbtBox(inst);
    hbts.emplace_back(inst, box);
    if (name.rfind("HBT_3D_", 0) == 0 && inst->getModule() != nullptr) {
      summary.hbt_module_violations++;
      if (summary.violations.size() < 100) {
        summary.violations.push_back("HBT_MODULE_MEMBERSHIP:" + name);
      }
    }
    const Point location = inst->getLocation();
    const int64_t residue_x = std::abs(int64_t{location.x()} % quantum);
    const int64_t residue_y = std::abs(int64_t{location.y()} % quantum);
    if (residue_x != 0 || residue_y != 0) {
      summary.hbt_quantization_violations++;
      record("HBT_COORDINATE_QUANTIZATION:" + name,
             std::min(residue_x, quantum - residue_x),
             std::min(residue_y, quantum - residue_y));
    }
    const int64_t outside_x = std::max({int64_t{0},
                                        int64_t{die.xMin()} - box.x1,
                                        int64_t{box.x2} - die.xMax()});
    const int64_t outside_y = std::max({int64_t{0},
                                        int64_t{die.yMin()} - box.y1,
                                        int64_t{box.y2} - die.yMax()});
    if (outside_x != 0 || outside_y != 0) {
      summary.hbt_die_bounds_violations++;
      record("HBT_DIE_BOUNDS:" + name, outside_x, outside_y);
    }
  }
  // Sweep by x so an HBT with 17k neighbors does not require O(n^2) tests.
  std::sort(hbts.begin(), hbts.end(), [](const auto& lhs, const auto& rhs) {
    return std::make_tuple(lhs.second.x1,
                           lhs.second.y1,
                           std::string(lhs.first->getConstName()))
           < std::make_tuple(rhs.second.x1,
                             rhs.second.y1,
                             std::string(rhs.first->getConstName()));
  });
  for (size_t index = 0; index < hbts.size(); index++) {
    const auto& first = hbts[index];
    for (size_t next = index + 1;
         next < hbts.size()
         && int64_t{hbts[next].second.x1} < int64_t{first.second.x2} + spacing;
         next++) {
      const auto& second = hbts[next];
      if (!lol::boxesViolateSpacing(first.second, second.second, spacing)) {
        continue;
      }
      summary.hbt_spacing_violations++;
      if (lol::boxesOverlap(first.second, second.second)) {
        summary.hbt_overlap_violations++;
      }
      std::string first_name = first.first->getConstName();
      std::string second_name = second.first->getConstName();
      if (second_name < first_name) {
        std::swap(first_name, second_name);
      }
      const auto [gap_x, gap_y] = lol::boxEdgeGaps(first.second, second.second);
      // Length-prefixed names avoid aliasing hierarchical names containing
      // punctuation.  Direction/master changes preserve this pair identity.
      record("HBT_TERMINAL_SPACING:" + std::to_string(first_name.size()) + ":"
                 + first_name + ":" + std::to_string(second_name.size()) + ":"
                 + second_name,
             int64_t{spacing} - gap_x,
             int64_t{spacing} - gap_y);
    }
  }
  // Backward-compatible aggregate: each conflicting pair is counted once
  // (overlap is a subset of spacing), separately from coordinate/bounds errors.
  summary.hbt_grid_violations = summary.hbt_quantization_violations
                                + summary.hbt_spacing_violations
                                + summary.hbt_die_bounds_violations;
  summary.ok = summary.ok && summary.hbt_grid_violations == 0
               && summary.hbt_module_violations == 0;
}

CheckSummary Runner::checkHbtState(const LolRefinerOptions& options) const
{
  CheckSummary summary;
  if (block() == nullptr) {
    summary.ok = false;
    summary.violations.push_back("NO_BLOCK");
    return summary;
  }
  checkHbtGeometry(options, summary);
  return summary;
}

void Runner::writeCheckReport(const std::string& report_file,
                              const CheckSummary& summary) const
{
  std::ofstream out(report_file);
  if (!out) {
    return;
  }
  out << "{\n  \"schema_version\": 2,\n  \"ok\": "
      << (summary.ok ? "true" : "false") << ",\n"
      << "  \"tiers\": {\"bottom_cells\": " << summary.bottom_cells
      << ", \"upper_cells\": " << summary.upper_cells << "},\n"
      << "  \"row_site_violations\": " << summary.row_violations << ",\n"
      << "  \"same_tier_overlap_violations\": " << summary.overlap_violations
      << ",\n"
      << "  \"hbt_grid_spacing_violations\": " << summary.hbt_grid_violations
      << ",\n  \"hbt_coordinate_quantization_violations\": "
      << summary.hbt_quantization_violations
      << ",\n  \"hbt_overlap_violations\": " << summary.hbt_overlap_violations
      << ",\n  \"hbt_terminal_spacing_violations\": "
      << summary.hbt_spacing_violations
      << ",\n  \"hbt_die_bounds_violations\": "
      << summary.hbt_die_bounds_violations
      << ",\n  \"hbt_geometry_contract\": {\"terminal_spacing_dbu\": "
      << summary.hbt_spacing_dbu
      << ", \"coordinate_quantum_dbu\": " << summary.hbt_coordinate_quantum_dbu
      << ", \"coordinate_origin_dbu\": [0, 0],"
      << " \"spacing_metric\": \"rectangular_edge_keepout\","
      << " \"manufacturing_grid_enforced\": false}"
      << ",\n  \"hbt_module_membership_violations\": "
      << summary.hbt_module_violations << ",\n"
      << "  \"master_pairing_violations\": " << summary.pairing_violations
      << ",\n"
      << "  \"logical_fanout_violations\": " << summary.fanout_violations
      << ",\n"
      << "  \"cross_die_topology_violations\": " << summary.topology_violations
      << ",\n  \"violations\": [";
  for (size_t index = 0; index < summary.violations.size(); index++) {
    if (index != 0) {
      out << ", ";
    }
    jsonString(out, summary.violations[index]);
  }
  out << "]\n}\n";
}

void Runner::writeRejectReport(
    const std::string& reject_file,
    const std::vector<std::pair<std::string, std::string>>& rejects) const
{
  if (reject_file.empty()) {
    return;
  }
  std::ofstream out(reject_file);
  if (!out) {
    return;
  }
  out << "{\n  \"schema_version\": 1,\n  \"rejects\": [";
  for (size_t index = 0; index < rejects.size(); index++) {
    if (index != 0) {
      out << ",";
    }
    out << "{\"candidate\":";
    jsonString(out, rejects[index].first);
    out << ",\"reason\":";
    jsonString(out, rejects[index].second);
    out << "}";
  }
  out << "]\n}\n";
}

void Runner::writeRefineReport(
    const std::string& report_file,
    const LolRefinerOptions& options,
    const bool dry_run,
    const std::string& before_hash,
    const std::string& after_hash,
    const int eligible_count,
    const int moved_count,
    const int rejected_count,
    const int hbt_created,
    const int hbt_deleted,
    const int hbt_flipped,
    const std::vector<Candidate>& migrations,
    const std::vector<std::pair<std::string, std::string>>& rejects,
    const CheckSummary& check_summary) const
{
  if (report_file.empty()) {
    return;
  }
  std::ofstream out(report_file);
  if (!out) {
    return;
  }
  out << std::setprecision(12);
  out << "{\n"
      << "  \"schema_version\": 2,\n"
      << "  \"command\": \"detailed_placement_3d\",\n"
      << "  \"deterministic\": true,\n"
      << "  \"dry_run\": " << (dry_run ? "true" : "false") << ",\n"
      << "  \"status\": ";
  const bool check_allowed
      = check_summary.ok
        || (options.allow_preexisting_violations
            && checkPreoptCompatible(input_check_, check_summary));
  if (moved_count > 0 && check_allowed) {
    jsonString(out, "qualified_batch");
  } else if (dry_run && !migrations.empty()) {
    jsonString(out, "dry_run_candidates");
  } else {
    jsonString(out, "no_qualified_migration");
  }
  out << ",\n  \"options\": {\n"
      << "    \"bottom_suffix\": ";
  jsonString(out, options.bottom_suffix);
  out << ",\n    \"upper_suffix\": ";
  jsonString(out, options.upper_suffix);
  out << ",\n    \"hbt_masters\": [";
  jsonString(out, options.hbt_bottom_master);
  out << ", ";
  jsonString(out, options.hbt_upper_master);
  out << "],\n"
      << "    \"hbt_spacing_um\": " << options.hbt_spacing_um << ",\n"
      << "    \"critical_paths\": " << options.critical_paths << ",\n"
      << "    \"max_cluster_size\": " << options.max_cluster_size << ",\n"
      << "    \"batch_migration_percent\": " << options.batch_migration_percent
      << ",\n"
      << "    \"max_total_migration_percent\": "
      << options.max_total_migration_percent << ",\n"
      << "    \"max_displacement_um\": " << options.max_displacement_um
      << ",\n    \"thermal_grid\": [" << options.thermal_grid_x << ", "
      << options.thermal_grid_y << "],\n    \"weights\": ";
  jsonString(out, options.weight_spec);
  out << ",\n    \"mode\": ";
  jsonString(out, options.mode);
  out << ",\n    \"path_tns_coverage\": " << options.path_tns_coverage
      << ",\n    \"path_cap\": " << options.path_cap
      << ",\n    \"wns_band_ns\": " << options.wns_band_ns
      << ",\n    \"max_segment_size\": " << options.max_segment_size
      << ",\n    \"sta_verify_topk\": " << options.sta_verify_topk
      << ",\n    \"candidate_rank_offset\": " << options.candidate_rank_offset
      << ",\n    \"forced_cells\": [";
  for (size_t index = 0; index < options.forced_cells.size(); index++) {
    if (index != 0) {
      out << ", ";
    }
    jsonString(out, options.forced_cells[index]);
  }
  out << "],\n    \"forced_reciprocal_cells\": [";
  for (size_t index = 0; index < options.forced_reciprocal_cells.size();
       index++) {
    if (index != 0) {
      out << ", ";
    }
    jsonString(out, options.forced_reciprocal_cells[index]);
  }
  out << "]"
      << ",\n    \"allow_route_feedback_sta_waiver\": "
      << (options.allow_route_feedback_sta_waiver ? "true" : "false")
      << ",\n    \"route_probe\": ";
  jsonString(out, options.route_probe);
  out << ",\n    \"route_probe_topk\": " << options.route_probe_topk
      << ",\n    \"allow_data_registers\": "
      << (options.allow_data_registers ? "true" : "false")
      << ",\n    \"timing_priority\": ";
  jsonString(out, options.timing_priority);
  out << ",\n    \"reciprocal_exchange\": "
      << (lower(options.mode) == "star3d" ? "true" : "false")
      << ",\n    \"allow_preexisting_violations\": "
      << (options.allow_preexisting_violations ? "true" : "false") << "\n  },\n"
      << "  \"path_model\": {\"path_count\": " << path_count_
      << ", \"tns_total\": " << path_tns_total_
      << ", \"tns_covered\": " << path_tns_covered_ << ", \"tns_coverage\": "
      << (path_tns_total_ > 0.0 ? path_tns_covered_ / path_tns_total_ : 0.0)
      << ", \"reciprocal_pairs\": " << reciprocal_pairs_
      << ", \"candidate_count\": " << candidate_count_
      << ", \"negative_candidate_count\": " << negative_candidate_count_
      << ", \"bottom_to_upper_candidates\": " << bottom_to_upper_candidates_
      << ", \"upper_to_bottom_candidates\": " << upper_to_bottom_candidates_
      << ", \"reciprocal_opposite_candidates\": "
      << reciprocal_opposite_candidates_
      << ", \"reciprocal_area_rejects\": " << reciprocal_area_rejects_
      << ", \"reciprocal_conflict_rejects\": " << reciprocal_conflict_rejects_
      << ", \"reciprocal_score_rejects\": " << reciprocal_score_rejects_
      << ", \"reciprocal_matches\": " << reciprocal_matches_
      << ", \"reciprocal_selected\": " << reciprocal_selected_
      << ", \"selection_candidate_count\": " << selection_candidate_count_
      << ", \"selection_reciprocal_count\": " << selection_reciprocal_count_
      << ", \"critical_path_records\":[";
  for (size_t path_index = 0; path_index < critical_paths_.size();
       path_index++) {
    if (path_index != 0) {
      out << ",";
    }
    const PathRecord& path = critical_paths_[path_index];
    out << "{\"endpoint\":";
    jsonString(out, path.endpoint);
    out << ",\"slack\":" << path.slack
        << ",\"transitions\":" << path.transitions << ",\"cells\":[";
    for (size_t cell_index = 0; cell_index < path.cells.size(); cell_index++) {
      if (cell_index != 0) {
        out << ",";
      }
      jsonString(out, path.cells[cell_index]->getConstName());
    }
    out << "],\"tiers\":[";
    for (size_t tier_index = 0; tier_index < path.tiers.size(); tier_index++) {
      if (tier_index != 0) {
        out << ",";
      }
      jsonString(out, tierName(path.tiers[tier_index]));
    }
    out << "]}";
  }
  out << "]"
      << ", \"counterfactual_sta\": {\"enabled\": "
      << (options.sta_verify_topk > 0 ? "true" : "false")
      << ", \"verified\": " << (counterfactual_sta_verified_ ? "true" : "false")
      << ", \"wns_before\": " << counterfactual_wns_before_
      << ", \"wns_after\": " << counterfactual_wns_after_
      << ", \"tns_before\": " << counterfactual_tns_before_
      << ", \"tns_after\": " << counterfactual_tns_after_
      << ", \"hold_before\": " << counterfactual_hold_before_
      << ", \"hold_after\": " << counterfactual_hold_after_
      << ", \"fresh_placement_rc\": "
      << (refresh_placement_rc_ ? "true" : "false") << ", \"note\": ";
  jsonString(out,
             refresh_placement_rc_
                 ? "Placement parasitics were rebuilt inside the ECO before "
                   "setup/hold verification and rebuilt again after rollback."
                 : "No placement-RC refresh callback was available; timing "
                   "values are diagnostic only.");
  out << "}, \"sta_trials\":[";
  for (size_t trial_index = 0; trial_index < sta_trials_.size();
       trial_index++) {
    if (trial_index != 0) {
      out << ",";
    }
    const StaTrialRecord& trial = sta_trials_[trial_index];
    out << "{\"cells\":[";
    for (size_t cell_index = 0; cell_index < trial.cells.size(); cell_index++) {
      if (cell_index != 0) {
        out << ",";
      }
      jsonString(out, trial.cells[cell_index]);
    }
    out << "],\"applied\":" << (trial.applied ? "true" : "false")
        << ",\"verified\":" << (trial.verified ? "true" : "false")
        << ",\"qualified\":" << (trial.qualified ? "true" : "false")
        << ",\"selected\":" << (trial.selected ? "true" : "false")
        << ",\"setup_sta_waived\":"
        << (trial.setup_sta_waived ? "true" : "false")
        << ",\"fresh_placement_rc\":"
        << (refresh_placement_rc_ ? "true" : "false")
        << ",\"setup_wns\":" << trial.wns << ",\"setup_tns\":" << trial.tns
        << ",\"hold_wns\":" << trial.hold
        << ",\"proxy_score\":" << trial.proxy_score
        << ",\"transitions_before\":" << trial.transitions_before
        << ",\"transitions_after\":" << trial.transitions_after
        << ",\"hbt_created\":" << trial.hbt_created
        << ",\"hbt_deleted\":" << trial.hbt_deleted
        << ",\"hbt_flipped\":" << trial.hbt_flipped << ",\"reject_reason\":";
    jsonString(out, trial.reject_reason);
    out << "}";
  }
  out << "]},\n"
      << "  \"input_check\": {\"ok\": " << (input_check_.ok ? "true" : "false")
      << ",\"row_site\":" << input_check_.row_violations
      << ",\"same_tier_overlap\":" << input_check_.overlap_violations
      << ",\"hbt_grid_spacing\":" << input_check_.hbt_grid_violations
      << ",\"hbt_coordinate_quantization\":"
      << input_check_.hbt_quantization_violations
      << ",\"hbt_overlap\":" << input_check_.hbt_overlap_violations
      << ",\"hbt_terminal_spacing\":" << input_check_.hbt_spacing_violations
      << ",\"hbt_die_bounds\":" << input_check_.hbt_die_bounds_violations
      << ",\"hbt_module_membership\":" << input_check_.hbt_module_violations
      << ",\"master_pairing\":" << input_check_.pairing_violations
      << ",\"logical_fanout\":" << input_check_.fanout_violations
      << ",\"cross_die_topology\":" << input_check_.topology_violations
      << "},\n"
      << "  \"endpoint_hash\": {\"before\": ";
  jsonString(out, before_hash);
  out << ", \"after\": ";
  jsonString(out, after_hash);
  out << ", \"unchanged\": " << (before_hash == after_hash ? "true" : "false")
      << "},\n"
      << "  \"eligible_cells\": " << eligible_count << ",\n"
      << "  \"moved_cells\": " << moved_count << ",\n"
      << "  \"rejected_candidates\": " << rejected_count << ",\n"
      << "  \"hbt\": {\"created\": " << hbt_created
      << ", \"deleted\": " << hbt_deleted << ", \"flipped\": " << hbt_flipped
      << "},\n"
      << "  \"migrations\": [";
  for (size_t index = 0; index < migrations.size(); index++) {
    if (index != 0) {
      out << ",";
    }
    const Candidate& candidate = migrations[index];
    out << "{\"cells\":[";
    for (size_t cell_index = 0; cell_index < candidate.cells.size();
         cell_index++) {
      if (cell_index != 0) {
        out << ",";
      }
      jsonString(out, candidate.cells[cell_index]->getConstName());
    }
    out << "],\"before_tier\":";
    jsonString(out, tierName(candidate.from_tier));
    out << ",\"after_tier\":";
    jsonString(out, tierName(candidate.to_tier));
    out << ",\"route_feedback_forced\":"
        << (candidate.route_feedback_forced ? "true" : "false");
    out << ",\"reason\":";
    jsonString(out, candidate.score.reason);
    out << ",\"critical_path\":";
    jsonString(out, candidate.score.critical_path);
    out << ",\"transition_before\":" << candidate.transition_before
        << ",\"transition_after\":" << candidate.transition_after
        << ",\"shared_paths\":" << candidate.shared_paths
        << ",\"associated_paths\":[";
    bool first_path = true;
    for (const PathRecord& path : critical_paths_) {
      if (!candidateTouchesPath(candidate, path)) {
        continue;
      }
      if (!first_path) {
        out << ",";
      }
      first_path = false;
      jsonString(out, path.endpoint);
    }
    out << "],\"tier_sequence_before\":[";
    first_path = true;
    for (const PathRecord& path : critical_paths_) {
      if (!candidateTouchesPath(candidate, path)) {
        continue;
      }
      if (!first_path) {
        out << ",";
      }
      first_path = false;
      out << "[";
      const std::vector<Tier> before = pathTiers(path, nullptr, options);
      for (size_t tier_index = 0; tier_index < before.size(); tier_index++) {
        if (tier_index != 0) {
          out << ",";
        }
        jsonString(out, tierName(before[tier_index]));
      }
      out << "]";
    }
    out << "],\"tier_sequence_after\":[";
    first_path = true;
    for (const PathRecord& path : critical_paths_) {
      if (!candidateTouchesPath(candidate, path)) {
        continue;
      }
      if (!first_path) {
        out << ",";
      }
      first_path = false;
      out << "[";
      const std::vector<Tier> after = pathTiers(path, &candidate, options);
      for (size_t tier_index = 0; tier_index < after.size(); tier_index++) {
        if (tier_index != 0) {
          out << ",";
        }
        jsonString(out, tierName(after[tier_index]));
      }
      out << "]";
    }
    out << "],\"rudy_proxy_delta\":null"
        << ",\"score\":{\"timing\":" << candidate.score.timing
        << ",\"hpwl\":" << candidate.score.hpwl
        << ",\"hbt\":" << candidate.score.hbt
        << ",\"density\":" << candidate.score.density
        << ",\"thermal\":" << candidate.score.thermal
        << ",\"displacement\":" << candidate.score.displacement
        << ",\"proxy_timing\":" << candidate.score.proxy_timing
        << ",\"hbt_shadow_price\":" << candidate.score.hbt_shadow_price
        << ",\"total\":" << candidate.score.total << "}}";
  }
  out << "],\n  \"rejects\": [";
  for (size_t index = 0; index < rejects.size(); index++) {
    if (index != 0) {
      out << ",";
    }
    out << "{\"candidate\":";
    jsonString(out, rejects[index].first);
    out << ",\"reason\":";
    jsonString(out, rejects[index].second);
    out << "}";
  }
  out << "],\n  \"post_batch_check\": {\"ok\": "
      << (check_summary.ok ? "true" : "false")
      << ",\"row_site\":" << check_summary.row_violations
      << ",\"same_tier_overlap\":" << check_summary.overlap_violations
      << ",\"hbt_grid_spacing\":" << check_summary.hbt_grid_violations
      << ",\"hbt_coordinate_quantization\":"
      << check_summary.hbt_quantization_violations
      << ",\"hbt_overlap\":" << check_summary.hbt_overlap_violations
      << ",\"hbt_terminal_spacing\":" << check_summary.hbt_spacing_violations
      << ",\"hbt_die_bounds\":" << check_summary.hbt_die_bounds_violations
      << ",\"hbt_module_membership\":" << check_summary.hbt_module_violations
      << ",\"master_pairing\":" << check_summary.pairing_violations
      << ",\"logical_fanout\":" << check_summary.fanout_violations
      << ",\"cross_die_topology\":" << check_summary.topology_violations
      << "}\n}\n";
}

void Runner::refine(const LolRefinerOptions& options,
                    const std::string& report_file,
                    const std::string& reject_file,
                    const bool dry_run)
{
  dbBlock* design = block();
  if (design != nullptr) {
    // Reject malformed geometry configuration before touching DB metadata.
    (void) hbtSpacingDbu(options, design);
  }
  // Preopt protects virtual HBT buffers from generic repair.  This refiner
  // owns their explicit topology edits, so temporarily open only HBTs across
  // the COMPLETE trial/replay/undo sequence, never ordinary protected cells.
  lol::ScopedHbtEditAccess hbt_edit_access(design, isHbt);
  // Fresh repaired-preopt inputs have no 3d_* metadata yet.  Establish the
  // deterministic annotation baseline before hashing the ECO transaction
  // state; otherwise undo followed by annotate() appears to change a fully
  // restored database and produces a false rollback mismatch.  Properties
  // are deliberately outside every ECO transaction.
  annotate(options);
  const std::string before_hash = endpointHash();
  const std::string before_state_hash = transactionStateHash();
  // A routed-feedback waiver changes only the setup-surrogate decision.
  // It never bypasses standard-cell, connectivity, or HBT geometry checks.
  // Record the complete input state so pre-existing-violation comparisons
  // cannot accidentally compare a partial scan with a complete trial scan.
  input_check_ = checkState(options);
  std::vector<Candidate> migrations;
  std::vector<std::pair<std::string, std::string>> rejects;
  CheckSummary check_summary;
  reciprocal_pairs_ = 0;
  candidate_count_ = 0;
  negative_candidate_count_ = 0;
  bottom_to_upper_candidates_ = 0;
  upper_to_bottom_candidates_ = 0;
  reciprocal_opposite_candidates_ = 0;
  reciprocal_area_rejects_ = 0;
  reciprocal_conflict_rejects_ = 0;
  reciprocal_score_rejects_ = 0;
  reciprocal_matches_ = 0;
  reciprocal_selected_ = 0;
  selection_candidate_count_ = 0;
  selection_reciprocal_count_ = 0;
  sta_trials_.clear();
  counterfactual_sta_attempted_ = false;
  counterfactual_sta_verified_ = false;
  counterfactual_setup_waived_ = false;
  counterfactual_wns_before_ = 0.0;
  counterfactual_wns_after_ = 0.0;
  counterfactual_tns_before_ = 0.0;
  counterfactual_tns_after_ = 0.0;
  counterfactual_hold_before_ = 0.0;
  counterfactual_hold_after_ = 0.0;
  int eligible_count = 0;
  int moved_count = 0;
  int hbt_created = 0;
  int hbt_deleted = 0;
  int hbt_flipped = 0;
  if (design == nullptr) {
    rejects.emplace_back("<design>", "NO_BLOCK");
    writeRefineReport(report_file,
                      options,
                      dry_run,
                      before_hash,
                      before_hash,
                      0,
                      0,
                      1,
                      0,
                      0,
                      0,
                      migrations,
                      rejects,
                      check_summary);
    writeRejectReport(reject_file, rejects);
    return;
  }
  if (input_check_.hbt_module_violations > 0) {
    rejects.emplace_back("<input>", "HBT_MODULE_MEMBERSHIP_INPUT");
    check_summary = input_check_;
    writeRefineReport(report_file,
                      options,
                      dry_run,
                      before_hash,
                      before_hash,
                      0,
                      0,
                      1,
                      0,
                      0,
                      0,
                      migrations,
                      rejects,
                      check_summary);
    writeRejectReport(reject_file, rejects);
    throw std::runtime_error(
        "STAR-3D input contains generated HBT module-membership pollution");
  }
  if (!options.forced_cells.empty()) {
    if (lower(options.mode) != "star3d") {
      throw std::runtime_error("STAR-3D forced cells require -mode star3d");
    }
    if (options.candidate_rank_offset != 0) {
      throw std::runtime_error(
          "STAR-3D forced cells require -candidate_rank_offset 0");
    }
    // Detailed-route/OpenRCX decides whether a waived setup surrogate is
    // worthwhile, but the forced candidate must first measure fresh setup
    // AND min/hold timing.  In particular, topk=0 must not turn a setup-only
    // waiver into permission to skip the independent hold hard guard.
    if (sta_ == nullptr || !refresh_placement_rc_
        || options.sta_verify_topk <= 0) {
      throw std::runtime_error(
          "STAR-3D forced cells require fresh-RC counterfactual STA");
    }
    std::set<std::string> unique_names;
    for (const std::string& name : options.forced_cells) {
      if (!unique_names.insert(name).second) {
        throw std::runtime_error("STAR-3D forced cell is duplicated: " + name);
      }
    }
    for (const std::string& name : options.forced_reciprocal_cells) {
      if (!unique_names.insert(name).second) {
        throw std::runtime_error(
            "STAR-3D forced reciprocal cell is duplicated or shared: " + name);
      }
    }
    if (options.forced_cells.size()
            > static_cast<size_t>(options.max_cluster_size)
        || options.forced_cells.size()
               > static_cast<size_t>(options.max_segment_size)
        || options.forced_reciprocal_cells.size()
               > static_cast<size_t>(options.max_cluster_size)
        || options.forced_reciprocal_cells.size()
               > static_cast<size_t>(options.max_segment_size)) {
      throw std::runtime_error(
          "STAR-3D forced segment exceeds the configured segment limit");
    }
  }
  if (!options.forced_reciprocal_cells.empty()
      && options.forced_cells.empty()) {
    throw std::runtime_error(
        "forced reciprocal cells require an explicit forced segment");
  }
  if (options.allow_route_feedback_sta_waiver && options.forced_cells.empty()) {
    throw std::runtime_error(
        "route-feedback STA waiver requires an explicit forced segment");
  }

  // Sta::networkChanged() deletes the timing graph, but Graph::~Graph does
  // not clear the vertex ids cached in OpenDB pins.  An ECO undo can therefore
  // leave baseline ITerms pointing at vertices from the rejected trial.  Clear
  // every cached id before rebuilding the graph and top-level dbNetwork view.
  const auto reset_sta_network = [&]() {
    if (sta_ == nullptr) {
      return;
    }
    for (dbInst* inst : design->getInsts()) {
      for (dbITerm* iterm : inst->getITerms()) {
        iterm->staSetVertexId(sta::vertex_id_null);
      }
    }
    for (dbBTerm* bterm : design->getBTerms()) {
      bterm->staSetVertexId(sta::vertex_id_null);
    }
    sta_->networkChanged();
    sta_->getDbNetwork()->setBlock(design);
  };

  buildOccupancy(options);
  buildThermalBins(options);
  // Keep the same path/proxy model for waived and non-waived candidates.
  // The waiver below relaxes setup improvement, not path coverage or timing
  // measurement, and does not authorize stale placement parasitics.
  buildCriticalNets(options);
  if (lower(options.mode) == "star3d" && sta_ != nullptr
      && options.sta_verify_topk > 0) {
    try {
      if (refresh_placement_rc_) {
        reset_sta_network();
        refresh_placement_rc_();
      }
      sta_->updateTiming(false);
      counterfactual_sta_attempted_ = true;
      counterfactual_wns_before_
          = sta::delayAsFloat(sta_->worstSlack(sta::MinMax::max()));
      counterfactual_tns_before_
          = sta::delayAsFloat(sta_->totalNegativeSlack(sta::MinMax::max()));
      counterfactual_hold_before_
          = sta::delayAsFloat(sta_->worstSlack(sta::MinMax::min()));
      if (!options.forced_cells.empty()
          && (!std::isfinite(counterfactual_wns_before_)
              || !std::isfinite(counterfactual_tns_before_)
              || !std::isfinite(counterfactual_hold_before_))) {
        throw std::runtime_error(
            "STAR-3D forced cells require finite baseline setup/hold timing");
      }
    } catch (...) {
      counterfactual_sta_attempted_ = false;
      if (!options.forced_cells.empty()) {
        throw;
      }
    }
  }
  const auto pairs = pairedMasters(options);
  std::vector<dbInst*> eligible_cells;
  if (!options.forced_cells.empty()) {
    // An explicit route-feedback segment is already the complete candidate;
    // only those named instances need the expensive STA Liberty-equivalence
    // test.  Count the remaining pairable core instances with the same
    // conservative structural filters so the migration-budget guard remains
    // meaningful, but do not build a full eligible vector that the forced
    // path never consumes.
    std::set<std::string> forced_names(options.forced_cells.begin(),
                                       options.forced_cells.end());
    forced_names.insert(options.forced_reciprocal_cells.begin(),
                        options.forced_reciprocal_cells.end());
    for (dbInst* inst : design->getInsts()) {
      const std::string name = inst->getConstName();
      if (forced_names.count(name) != 0) {
        if (eligible(inst, options, pairs)) {
          eligible_cells.push_back(inst);
        }
        continue;
      }
      if (!inst->isCore() || inst->isFixed() || inst->isDoNotTouch()
          || inst->isHierarchical() || isHbt(inst)) {
        continue;
      }
      if (tierFromMaster(inst->getMaster(), options) != Tier::Unknown
          && pairs.find(inst->getMaster()->getConstName()) != pairs.end()) {
        eligible_count++;
      }
    }
  } else {
    for (dbInst* inst : design->getInsts()) {
      if (eligible(inst, options, pairs)) {
        eligible_cells.push_back(inst);
      }
    }
  }
  std::sort(eligible_cells.begin(),
            eligible_cells.end(),
            [](dbInst* lhs, dbInst* rhs) {
              return std::string(lhs->getConstName())
                     < std::string(rhs->getConstName());
            });
  if (options.forced_cells.empty()) {
    eligible_count = static_cast<int>(eligible_cells.size());
  } else {
    eligible_count += static_cast<int>(eligible_cells.size());
  }
  const int total_limit = lol::migrationLimit(
      eligible_count, options.max_total_migration_percent);
  const int batch_limit
      = lol::migrationLimit(eligible_count, options.batch_migration_percent);
  const int forced_migration_count = static_cast<int>(
      options.forced_cells.size() + options.forced_reciprocal_cells.size());
  if (!options.forced_cells.empty()
      && (forced_migration_count > total_limit
          || forced_migration_count > batch_limit)) {
    throw std::runtime_error(
        "STAR-3D forced segment exceeds the configured migration budget");
  }
  if (options.max_total_migration_percent <= 0.0
      || options.batch_migration_percent <= 0.0 || total_limit == 0
      || batch_limit == 0) {
    check_summary = checkState(options);
    writeRefineReport(report_file,
                      options,
                      dry_run,
                      before_hash,
                      before_hash,
                      eligible_count,
                      0,
                      0,
                      0,
                      0,
                      0,
                      migrations,
                      rejects,
                      check_summary);
    writeRejectReport(reject_file, rejects);
    return;
  }

  // Keep the group map mutable: an ECO rollback can recreate or destroy HBT
  // objects, so the dbInst pointers captured by logicalGroups are not safe to
  // reuse across retry transactions.
  auto groups = logicalGroups({});
  std::vector<Candidate> candidates
      = makeCandidates(eligible_cells, options, pairs, groups);
  candidate_count_ = static_cast<int>(candidates.size());
  for (const Candidate& candidate : candidates) {
    if (candidate.score.total < 0.0) {
      negative_candidate_count_++;
    }
    if (candidate.from_tier == Tier::Bottom) {
      bottom_to_upper_candidates_++;
    } else if (candidate.from_tier == Tier::Upper) {
      upper_to_bottom_candidates_++;
    }
  }
  // A reciprocal exchange is allowed to use the same XY whitespace on the
  // opposite tier.  Keep the tier alongside each projected box; treating
  // boxes from different dies as overlapping would systematically reject
  // exactly the area-balanced Bottom<->Top pair STAR-3D is meant to find.
  std::vector<std::pair<Tier, Box>> selected_boxes;
  std::set<dbInst*> selected_cells;
  std::set<std::string> selected_bases;
  std::map<Tier, double> projected_tier_area = tier_area_;
  bool utilization_rejected = false;
  const bool input_overutilized
      = options.allow_preexisting_violations
        && (tier_area_[Tier::Bottom] > core_area_ * 0.8
            || tier_area_[Tier::Upper] > core_area_ * 0.8);
  int selected_count = 0;
  std::set<std::string> selected_candidate_keys;
  const auto candidate_area = [](const Candidate& candidate) {
    double area = 0.0;
    for (dbInst* inst : candidate.cells) {
      area += inst->getMaster()->getArea();
    }
    return area;
  };
  const auto candidate_conflicts = [&](const Candidate& candidate) {
    for (dbInst* inst : candidate.cells) {
      if (selected_cells.count(inst) != 0) {
        return true;
      }
    }
    for (const std::string& base : candidate.bases) {
      if (selected_bases.count(base) != 0) {
        return true;
      }
    }
    for (const auto& position : candidate.positions) {
      const Box box
          = boxAt(position.second, candidate.targets.at(position.first));
      for (const auto& other : selected_boxes) {
        if (candidate.to_tier == other.first && overlaps(box, other.second)) {
          return true;
        }
      }
    }
    return false;
  };
  const bool star_mode = lower(options.mode) == "star3d";
  for (size_t candidate_index = 0; candidate_index < candidates.size();
       candidate_index++) {
    const Candidate& candidate = candidates[candidate_index];
    const std::string candidate_id = candidateKey(candidate.cells);
    if (selected_candidate_keys.count(candidate_id) != 0
        || candidate.score.total >= 0.0) {
      continue;
    }
    std::vector<const Candidate*> bundle{&candidate};
    const Candidate* reciprocal = nullptr;
    size_t reciprocal_index = candidates.size();
    if (star_mode) {
      const double source_area = candidate_area(candidate);
      double best_area_delta = std::numeric_limits<double>::infinity();
      // Search the complete opposite-direction pool.  Sorting by score is
      // not a matching order: a good Top->Bottom candidate can precede its
      // Bottom->Top partner, so restricting this loop to ``index + 1`` can
      // silently eliminate an otherwise legal reciprocal exchange.
      for (size_t other_index = 0; other_index < candidates.size();
           other_index++) {
        const Candidate& other = candidates[other_index];
        if (other.from_tier != candidate.to_tier
            || other.to_tier != candidate.from_tier
            || selected_candidate_keys.count(candidateKey(other.cells)) != 0
            || candidateKey(other.cells) == candidate_id) {
          continue;
        }
        reciprocal_opposite_candidates_++;
        const double other_area = candidate_area(other);
        const double area_delta = std::abs(source_area - other_area);
        if (area_delta > std::max(1.0, source_area) * 0.20
            || candidate_conflicts(other)) {
          if (area_delta > std::max(1.0, source_area) * 0.20) {
            reciprocal_area_rejects_++;
          } else {
            reciprocal_conflict_rejects_++;
          }
          continue;
        }
        bool local_conflict = false;
        for (dbInst* lhs : candidate.cells) {
          if (std::find(other.cells.begin(), other.cells.end(), lhs)
              != other.cells.end()) {
            local_conflict = true;
          }
        }
        for (const std::string& base : candidate.bases) {
          if (other.bases.count(base) != 0) {
            local_conflict = true;
          }
        }
        for (const auto& lhs_position : candidate.positions) {
          const Box lhs_box = boxAt(lhs_position.second,
                                    candidate.targets.at(lhs_position.first));
          for (const auto& rhs_position : other.positions) {
            const Box rhs_box = boxAt(rhs_position.second,
                                      other.targets.at(rhs_position.first));
            if (candidate.to_tier == other.to_tier
                && overlaps(lhs_box, rhs_box)) {
              local_conflict = true;
            }
          }
        }
        if (!local_conflict && candidate.score.total + other.score.total < 0.0
            && area_delta < best_area_delta) {
          best_area_delta = area_delta;
          reciprocal = &other;
          reciprocal_index = other_index;
        } else if (!local_conflict) {
          reciprocal_score_rejects_++;
        }
      }
      if (reciprocal != nullptr) {
        bundle.push_back(reciprocal);
        reciprocal_matches_++;
      }
    }
    int bundle_count = 0;
    for (const Candidate* item : bundle) {
      bundle_count += static_cast<int>(item->cells.size());
    }
    if (selected_count + bundle_count > batch_limit
        || selected_count + bundle_count > total_limit) {
      continue;
    }
    bool conflict = false;
    for (const Candidate* item : bundle) {
      if (candidate_conflicts(*item)) {
        conflict = true;
      }
    }
    if (conflict) {
      continue;
    }
    std::map<Tier, double> bundle_delta;
    for (const Candidate* item : bundle) {
      const double area = candidate_area(*item);
      bundle_delta[item->from_tier] -= area;
      bundle_delta[item->to_tier] += area;
    }
    if (!input_overutilized
        && (projected_tier_area[Tier::Bottom] + bundle_delta[Tier::Bottom]
                > core_area_ * 0.8
            || projected_tier_area[Tier::Upper] + bundle_delta[Tier::Upper]
                   > core_area_ * 0.8)) {
      utilization_rejected = true;
      continue;
    }
    for (const Candidate* item : bundle) {
      for (dbInst* inst : item->cells) {
        selected_cells.insert(inst);
      }
      for (const auto& position : item->positions) {
        selected_boxes.emplace_back(
            item->to_tier,
            boxAt(position.second, item->targets.at(position.first)));
      }
      selected_bases.insert(item->bases.begin(), item->bases.end());
      selected_candidate_keys.insert(candidateKey(item->cells));
      migrations.push_back(*item);
    }
    for (const auto& delta : bundle_delta) {
      projected_tier_area[delta.first] += delta.second;
    }
    selected_count += bundle_count;
    selection_candidate_count_++;
    if (reciprocal != nullptr && reciprocal_index < candidates.size()) {
      reciprocal_pairs_++;
      selection_reciprocal_count_++;
      reciprocal_selected_++;
    }
  }
  if (utilization_rejected && !migrations.empty()) {
    rejects.emplace_back("<selection>", "DIE_UTILIZATION_GUARD");
  }
  if (!options.forced_cells.empty()) {
    migrations.clear();
    for (const Candidate& candidate : candidates) {
      if (candidate.route_feedback_forced) {
        migrations.push_back(candidate);
      }
    }
  }
  if (migrations.empty() && negative_candidate_count_ == 0
      && options.forced_cells.empty()) {
    rejects.emplace_back("<batch>", "NO_SCORE_IMPROVING_CANDIDATE");
    check_summary = checkState(options);
    writeRefineReport(report_file,
                      options,
                      dry_run,
                      before_hash,
                      before_hash,
                      eligible_count,
                      0,
                      static_cast<int>(rejects.size()),
                      0,
                      0,
                      0,
                      migrations,
                      rejects,
                      check_summary);
    writeRejectReport(reject_file, rejects);
    return;
  }
  if (dry_run) {
    check_summary = checkState(options);
    writeRefineReport(report_file,
                      options,
                      true,
                      before_hash,
                      before_hash,
                      eligible_count,
                      0,
                      static_cast<int>(rejects.size()),
                      0,
                      0,
                      0,
                      migrations,
                      rejects,
                      check_summary);
    writeRejectReport(reject_file, rejects);
    return;
  }

  const auto count_hbt = [&]() {
    int count = 0;
    for (dbInst* inst : design->getInsts()) {
      count += isHbt(inst) ? 1 : 0;
    }
    return count;
  };

  const auto guards_pass = [&](const int hbt_before,
                               const std::string& candidate_label) {
    const std::string projected_hash = endpointHash();
    int hbt_after = count_hbt();
    const int hbt_limit = lol::hbtIncreaseLimit(eligible_count);
    if (projected_hash != before_hash) {
      rejects.emplace_back("<batch>", "ENDPOINT_HASH_CHANGED");
      return false;
    }
    // Setup waivers retain the COMPLETE physical and topology guard,
    // including existing HBTs whose direction master changed in this ECO.
    check_summary = checkState(options);
    if (!check_summary.ok && input_check_.ok
        && !check_summary.violations.empty()) {
      // A clean input must remain topologically complete.  OpenDB revisions
      // used by the LoL flow can transiently lose an HBT association when a
      // cross-tier net is rewritten inside an ECO transaction.  Repair only
      // the explicitly reported logical bases, then run the same complete
      // guard again; topology therefore remains a hard constraint while a
      // transient orphan does not reject an otherwise legal move.
      for (const std::string& violation : check_summary.violations) {
        const bool orphan = violation.rfind("ORPHAN_HBT:", 0) == 0;
        const bool missing = violation.rfind("MISSING_HBT:", 0) == 0;
        if (!orphan && !missing) {
          continue;
        }
        const size_t prefix = violation.find(':');
        const size_t end = violation.find(':', prefix + 1);
        const std::string base = violation.substr(
            prefix + 1,
            end == std::string::npos ? std::string::npos : end - prefix - 1);
        if (base.empty()) {
          continue;
        }
        Candidate repair;
        repair.bases.insert(base);
        ApplyResult repair_result;
        const auto repair_groups = logicalGroups(repair.bases);
        if (rebuildTopology(repair, options, repair_groups, repair_result)) {
          hbt_created += repair_result.hbt_created;
          hbt_deleted += repair_result.hbt_deleted;
          hbt_flipped += repair_result.hbt_flipped;
        }
      }
      check_summary = checkState(options);
    }
    hbt_after = count_hbt();
    if (hbt_after - hbt_before > hbt_limit) {
      rejects.emplace_back("<batch>", "HBT_GUARD");
      return false;
    }
    const bool check_allowed
        = check_summary.ok
          || (options.allow_preexisting_violations
              && checkPreoptCompatible(input_check_, check_summary));
    if (!check_allowed) {
      // Preserve the stable high-level reason while including the first
      // concrete violation.  This is essential for diagnosing a rejected
      // reciprocal bundle (for example an orphan HBT left by one logical-net
      // transition) without requiring a debugger or a non-reproducible DB
      // snapshot.
      std::string reason = "CHECK_PLACEMENT_3D_GUARD";
      if (!check_summary.violations.empty()) {
        reason += ":" + check_summary.violations.front();
      }
      rejects.emplace_back("<batch>" + candidate_label, reason);
      return false;
    }
    std::map<Tier, double> tier_area{{Tier::Bottom, 0.0}, {Tier::Upper, 0.0}};
    for (dbInst* inst : design->getInsts()) {
      const Tier tier = tierFromMaster(inst->getMaster(), options);
      if (tier != Tier::Unknown && !isHbt(inst)) {
        tier_area[tier] += inst->getMaster()->getArea();
      }
    }
    if (!input_overutilized
        && (tier_area[Tier::Bottom] > core_area_ * 0.8
            || tier_area[Tier::Upper] > core_area_ * 0.8)) {
      rejects.emplace_back("<batch>" + candidate_label,
                           "DIE_UTILIZATION_GUARD");
      return false;
    }
    if (!options.forced_cells.empty() && !counterfactual_sta_attempted_) {
      rejects.emplace_back("<batch>" + candidate_label,
                           "COUNTERFACTUAL_FORCED_TIMING_NOT_MEASURED");
      return false;
    }
    if (counterfactual_sta_attempted_) {
      try {
        if (refresh_placement_rc_) {
          reset_sta_network();
          refresh_placement_rc_();
        }
        sta_->updateTiming(false);
        counterfactual_wns_after_
            = sta::delayAsFloat(sta_->worstSlack(sta::MinMax::max()));
        counterfactual_tns_after_
            = sta::delayAsFloat(sta_->totalNegativeSlack(sta::MinMax::max()));
        counterfactual_hold_after_
            = sta::delayAsFloat(sta_->worstSlack(sta::MinMax::min()));
        if (!options.forced_cells.empty()
            && (!std::isfinite(counterfactual_wns_after_)
                || !std::isfinite(counterfactual_tns_after_)
                || !std::isfinite(counterfactual_hold_after_))) {
          counterfactual_sta_verified_ = false;
          rejects.emplace_back("<batch>" + candidate_label,
                               "COUNTERFACTUAL_NONFINITE_SETUP_OR_HOLD");
          return false;
        }
        counterfactual_sta_verified_ = true;
        if (refresh_placement_rc_) {
          constexpr double kOnePs = 1.0e-12;
          const bool wns_improved
              = counterfactual_wns_after_ > counterfactual_wns_before_ + kOnePs;
          const bool wns_within_tolerance
              = counterfactual_wns_after_
                >= counterfactual_wns_before_ - kOnePs;
          const bool tns_improved
              = counterfactual_tns_after_ > counterfactual_tns_before_;
          const bool hold_ok = counterfactual_hold_after_
                               >= counterfactual_hold_before_ - kOnePs;
          const bool setup_ok
              = wns_improved || (wns_within_tolerance && tns_improved);
          const bool setup_waiver = !setup_ok
                                    && options.allow_route_feedback_sta_waiver
                                    && !options.forced_cells.empty();
          if (!hold_ok || (!setup_ok && !setup_waiver)) {
            rejects.emplace_back("<batch>" + candidate_label,
                                 hold_ok ? "COUNTERFACTUAL_SETUP_NOT_IMPROVED"
                                         : "COUNTERFACTUAL_HOLD_GUARD");
            return false;
          }
          counterfactual_setup_waived_ = setup_waiver;
        }
      } catch (...) {
        counterfactual_sta_verified_ = false;
        if (refresh_placement_rc_) {
          rejects.emplace_back("<batch>" + candidate_label,
                               "COUNTERFACTUAL_PLACEMENT_RC_ERROR");
          return false;
        }
      }
    }
    return true;
  };

  // OpenDB ECO rollback restores objects and placement, but parasitics live
  // outside the database journal.  Rebuild the baseline RC after every undo
  // so the next trial never inherits the previous candidate's geometry.
  const auto restore_timing_after_undo = [&]() {
    // Destroying and undoing an HBT restores the instance and connectivity,
    // but OpenDB does not journal dbProperty objects owned by that instance.
    // Reconstruct the deterministic 3d_* metadata before the full-state hash;
    // any remaining structural, placement, or metadata difference is fatal.
    annotate(options);
    if (transactionStateHash() != before_state_hash) {
      rejects.emplace_back("<rollback>", "ECO_STATE_RESTORE_MISMATCH");
      throw std::runtime_error(
          "STAR-3D ECO rollback did not restore the complete database state");
    }
    if (!refresh_placement_rc_ || sta_ == nullptr) {
      return;
    }
    try {
      reset_sta_network();
      refresh_placement_rc_();
      sta_->updateTiming(false);
      if (counterfactual_sta_attempted_) {
        constexpr double kRestoreTolerance = 1.0e-13;
        const double restored_wns
            = sta::delayAsFloat(sta_->worstSlack(sta::MinMax::max()));
        const double restored_tns
            = sta::delayAsFloat(sta_->totalNegativeSlack(sta::MinMax::max()));
        const double restored_hold
            = sta::delayAsFloat(sta_->worstSlack(sta::MinMax::min()));
        if (std::abs(restored_wns - counterfactual_wns_before_)
                > kRestoreTolerance
            || std::abs(restored_tns - counterfactual_tns_before_)
                   > kRestoreTolerance
            || std::abs(restored_hold - counterfactual_hold_before_)
                   > kRestoreTolerance) {
          rejects.emplace_back("<rollback>", "ECO_TIMING_RESTORE_MISMATCH");
          throw std::runtime_error(
              "STAR-3D ECO rollback did not restore baseline timing");
        }
      }
    } catch (...) {
      rejects.emplace_back("<rollback>",
                           "COUNTERFACTUAL_BASELINE_RC_RESTORE_ERROR");
      throw;
    }
  };

  struct VerifiedBundle
  {
    std::vector<Candidate> candidates;
    double wns = 0.0;
    double tns = 0.0;
    double hold = 0.0;
    double proxy_score = 0.0;
    int hbt_created = 0;
    int hbt_deleted = 0;
    int hbt_flipped = 0;
    CheckSummary check;
  };

  // The greedy reciprocal/path bundle remains one candidate, but it no
  // longer wins merely because it was generated first.  Add distinct
  // individual path segments until sta_verify_topk is exhausted; every
  // bundle is measured from and rolled back to the same baseline state.
  std::vector<std::vector<Candidate>> trial_bundles;
  if (!options.forced_cells.empty()) {
    std::vector<Candidate> forced_bundle;
    for (const Candidate& candidate : candidates) {
      if (candidate.route_feedback_forced) {
        forced_bundle.push_back(candidate);
      }
    }
    if (!forced_bundle.empty()) {
      trial_bundles.push_back(std::move(forced_bundle));
    }
  } else {
    if (!migrations.empty()) {
      trial_bundles.push_back(migrations);
    }
    std::set<std::string> individual_keys;
    for (const Candidate& candidate : candidates) {
      if (static_cast<int>(trial_bundles.size())
              >= std::max(1, options.sta_verify_topk)
          || candidate.score.total >= 0.0) {
        break;
      }
      if (!individual_keys.insert(candidateKey(candidate.cells)).second) {
        continue;
      }
      trial_bundles.push_back({candidate});
    }
  }

  std::vector<VerifiedBundle> verified_bundles;
  for (const std::vector<Candidate>& bundle : trial_bundles) {
    StaTrialRecord trial_record;
    counterfactual_setup_waived_ = false;
    // A physical/preflight failure in this trial must not inherit timing
    // verification from an earlier trial that happened to reach STA.
    counterfactual_sta_verified_ = false;
    for (const Candidate& candidate : bundle) {
      trial_record.proxy_score += candidate.score.total;
      trial_record.transitions_before += candidate.transition_before;
      trial_record.transitions_after += candidate.transition_after;
      for (dbInst* inst : candidate.cells) {
        trial_record.cells.emplace_back(inst->getConstName());
      }
    }
    std::sort(trial_record.cells.begin(), trial_record.cells.end());
    trial_record.cells.erase(
        std::unique(trial_record.cells.begin(), trial_record.cells.end()),
        trial_record.cells.end());
    const size_t rejects_before_trial = rejects.size();
    hbt_created = 0;
    hbt_deleted = 0;
    hbt_flipped = 0;
    const int trial_hbt_before = count_hbt();
    dbDatabase::beginEco(design);
    bool trial_ok = true;
    groups = logicalGroups({});
    for (const Candidate& candidate : bundle) {
      const ApplyResult result = applyCandidate(candidate, options, groups);
      if (!result.ok) {
        trial_ok = false;
        rejects.emplace_back(candidateKey(candidate.cells), result.reason);
        break;
      }
      hbt_created += result.hbt_created;
      hbt_deleted += result.hbt_deleted;
      hbt_flipped += result.hbt_flipped;
      groups = logicalGroups({});
    }
    trial_record.applied = trial_ok;
    if (trial_ok) {
      std::string label;
      for (const Candidate& candidate : bundle) {
        label += candidateKey(candidate.cells);
      }
      trial_ok = guards_pass(trial_hbt_before, ":" + label);
    }
    trial_record.qualified = trial_ok;
    trial_record.setup_sta_waived = counterfactual_setup_waived_;
    trial_record.hbt_created = hbt_created;
    trial_record.hbt_deleted = hbt_deleted;
    trial_record.hbt_flipped = hbt_flipped;
    if (trial_ok
        || (rejects.size() > rejects_before_trial
            && rejects.back().second.rfind("COUNTERFACTUAL_", 0) == 0)) {
      trial_record.verified = counterfactual_sta_verified_;
      trial_record.wns = counterfactual_wns_after_;
      trial_record.tns = counterfactual_tns_after_;
      trial_record.hold = counterfactual_hold_after_;
    }
    if (!trial_ok) {
      trial_record.reject_reason
          = rejects.size() > rejects_before_trial
                ? rejects.back().second
                : std::string("TRIAL_REJECTED_WITHOUT_REASON");
    }
    if (trial_ok) {
      VerifiedBundle verified;
      verified.candidates = bundle;
      verified.wns = counterfactual_wns_after_;
      verified.tns = counterfactual_tns_after_;
      verified.hold = counterfactual_hold_after_;
      verified.hbt_created = hbt_created;
      verified.hbt_deleted = hbt_deleted;
      verified.hbt_flipped = hbt_flipped;
      verified.check = check_summary;
      for (const Candidate& candidate : bundle) {
        verified.proxy_score += candidate.score.total;
      }
      verified_bundles.push_back(std::move(verified));
    }
    sta_trials_.push_back(std::move(trial_record));
    dbDatabase::endEco(design);
    dbDatabase::undoEco(design);
    restore_timing_after_undo();
  }

  constexpr double kOnePs = 1.0e-12;
  // ``timing_priority`` is part of the STAR-3D experiment contract.  Keep
  // WNS-first as the historical/default policy, but allow a separate TNS
  // Pareto search to select the best verified bundle by aggregate setup
  // slack.  Both branches still use the same physical, hold, topology and
  // fresh-RC counterfactual guards; this only changes which already-qualified
  // bundle is selected for the current rank.
  const bool tns_first = lower(options.timing_priority) == "tns_then_wns";
  std::stable_sort(verified_bundles.begin(),
                   verified_bundles.end(),
                   [&](const VerifiedBundle& lhs, const VerifiedBundle& rhs) {
                     if (tns_first) {
                       if (lhs.tns != rhs.tns) {
                         return lhs.tns > rhs.tns;
                       }
                       if (std::abs(lhs.wns - rhs.wns) > kOnePs) {
                         return lhs.wns > rhs.wns;
                       }
                     } else {
                       if (std::abs(lhs.wns - rhs.wns) > kOnePs) {
                         return lhs.wns > rhs.wns;
                       }
                       if (lhs.tns != rhs.tns) {
                         return lhs.tns > rhs.tns;
                       }
                     }
                     if (lhs.hbt_created - lhs.hbt_deleted
                         != rhs.hbt_created - rhs.hbt_deleted) {
                       return lhs.hbt_created - lhs.hbt_deleted
                              < rhs.hbt_created - rhs.hbt_deleted;
                     }
                     return lhs.proxy_score < rhs.proxy_score;
                   });

  bool batch_ok = false;
  const int winner_index = options.forced_cells.empty()
                               ? std::max(0, options.candidate_rank_offset)
                               : 0;
  if (winner_index < static_cast<int>(verified_bundles.size())) {
    const VerifiedBundle winner = verified_bundles[winner_index];
    migrations = winner.candidates;
    std::vector<std::string> winner_cells;
    for (const Candidate& candidate : migrations) {
      for (dbInst* inst : candidate.cells) {
        winner_cells.emplace_back(inst->getConstName());
      }
    }
    std::sort(winner_cells.begin(), winner_cells.end());
    winner_cells.erase(std::unique(winner_cells.begin(), winner_cells.end()),
                       winner_cells.end());
    for (StaTrialRecord& trial : sta_trials_) {
      if (!trial.selected && trial.qualified && trial.cells == winner_cells) {
        trial.selected = true;
        break;
      }
    }
    hbt_created = 0;
    hbt_deleted = 0;
    hbt_flipped = 0;
    const int final_hbt_before = count_hbt();
    dbDatabase::beginEco(design);
    groups = logicalGroups({});
    batch_ok = true;
    for (const Candidate& candidate : migrations) {
      const ApplyResult result = applyCandidate(candidate, options, groups);
      if (!result.ok) {
        batch_ok = false;
        rejects.emplace_back(candidateKey(candidate.cells), result.reason);
        break;
      }
      hbt_created += result.hbt_created;
      hbt_deleted += result.hbt_deleted;
      hbt_flipped += result.hbt_flipped;
      groups = logicalGroups({});
    }
    if (batch_ok) {
      batch_ok = guards_pass(final_hbt_before, ":winner_replay");
    }
    if (batch_ok
        && (std::abs(counterfactual_wns_after_ - winner.wns) > 1.0e-13
            || std::abs(counterfactual_tns_after_ - winner.tns) > 1.0e-13
            || std::abs(counterfactual_hold_after_ - winner.hold) > 1.0e-13)) {
      rejects.emplace_back("<winner>", "COUNTERFACTUAL_REPLAY_MISMATCH");
      batch_ok = false;
    }
    dbDatabase::endEco(design);
    if (batch_ok) {
      dbDatabase::acceptEco(design);
      for (const Candidate& candidate : migrations) {
        moved_count += static_cast<int>(candidate.cells.size());
      }
    } else {
      dbDatabase::undoEco(design);
      restore_timing_after_undo();
      migrations.clear();
      hbt_created = 0;
      hbt_deleted = 0;
      hbt_flipped = 0;
    }
  } else {
    migrations.clear();
    hbt_created = 0;
    hbt_deleted = 0;
    hbt_flipped = 0;
  }
  if (!batch_ok) {
    check_summary = checkState(options);
  }
  const std::string after_hash = endpointHash();
  if (batch_ok) {
    annotate(options);
  }
  writeRefineReport(report_file,
                    options,
                    false,
                    before_hash,
                    after_hash,
                    eligible_count,
                    moved_count,
                    static_cast<int>(rejects.size()),
                    hbt_created,
                    hbt_deleted,
                    hbt_flipped,
                    migrations,
                    rejects,
                    check_summary);
  writeRejectReport(reject_file, rejects);
  (void) logger_;
}

void Runner::check(const std::string& report_file, const double hbt_spacing_um)
{
  LolRefinerOptions options;
  options.hbt_spacing_um = hbt_spacing_um;
  if (block() != nullptr) {
    core_ = block()->getCoreArea();
  }
  const CheckSummary summary = checkState(options);
  writeCheckReport(report_file, summary);
}

}  // namespace

LolRefiner::LolRefiner(odb::dbDatabase* db,
                       sta::dbSta* sta,
                       utl::Logger* logger)
    : db_(db), sta_(sta), logger_(logger)
{
}

void LolRefiner::refine(const LolRefinerOptions& options,
                        const std::string& report_file,
                        const std::string& reject_file,
                        const bool dry_run,
                        const std::function<void()>& refresh_placement_rc)
{
  Runner(db_, sta_, logger_, refresh_placement_rc)
      .refine(options, report_file, reject_file, dry_run);
}

void LolRefiner::checkPlacement3d(const std::string& report_file,
                                  const double hbt_spacing_um)
{
  Runner(db_, sta_, logger_).check(report_file, hbt_spacing_um);
}

}  // namespace dpl
