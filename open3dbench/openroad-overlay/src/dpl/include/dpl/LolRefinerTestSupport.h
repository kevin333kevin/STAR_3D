// Pure policy helpers shared by the tier-aware refiner and its unit tests.
#pragma once

#include <cstdint>
#include <map>
#include <string>
#include <utility>
#include <vector>

namespace dpl {
namespace lol {

struct GeometryBox
{
  int x1;
  int y1;
  int x2;
  int y2;
};

enum class TopologyTransition
{
  SameTier,
  ToCrossDie,
  ToSameDie,
  DriverFlip
};

bool isExcludedMasterName(const std::string& master_name);
bool isMovableDataRegisterMasterName(const std::string& master_name);
bool singleDriverAllowed(int driver_count);
int migrationLimit(int eligible_cells, double percent);
int hbtIncreaseLimit(int eligible_cells, double guard_percent = 0.5);
bool gridAligned(int coordinate, int origin, int grid);
bool boxesOverlap(const GeometryBox& lhs, const GeometryBox& rhs);
// TerminalSpacing is a rectangular edge-to-edge keepout, not a placement
// pitch.  Equality in either axis is legal; overlap remains illegal at zero
// spacing.  Wide arithmetic protects DBU subtraction near integer limits.
std::pair<int64_t, int64_t> boxEdgeGaps(const GeometryBox& lhs,
                                        const GeometryBox& rhs);
bool boxesViolateSpacing(const GeometryBox& lhs,
                         const GeometryBox& rhs,
                         int spacing);
// Find the closest legal lower-left corner in L1 distance.  quantum is only
// coordinate quantization (origin 0), not a fixed manufacturing HBT site map.
// Existing boxes are immutable obstacles.  The output is untouched on failure.
bool nearestLegalHbtLocation(const GeometryBox& bounds,
                             int width,
                             int height,
                             int spacing,
                             int quantum,
                             int desired_x,
                             int desired_y,
                             const std::vector<GeometryBox>& obstacles,
                             int& result_x,
                             int& result_y);
using GeometryViolations = std::map<std::string, std::pair<int64_t, int64_t>>;
// Unlike a count-only guard this cannot exchange one old violating pair for
// a new one, or worsen either axis of an existing pair's spacing deficit.
bool geometryNotWorse(const GeometryViolations& before,
                      const GeometryViolations& after);
TopologyTransition classifyTopology(bool before_cross_die,
                                    bool after_cross_die,
                                    bool driver_changed);
bool clockCrossingIncreases(bool before_bottom,
                            bool before_upper,
                            bool after_bottom,
                            bool after_upper);

}  // namespace lol
}  // namespace dpl
