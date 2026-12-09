#include "dpl/LolRefinerTestSupport.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <limits>
#include <tuple>

namespace dpl {
namespace lol {

namespace {

std::string lower(std::string value)
{
  std::transform(
      value.begin(), value.end(), value.begin(), [](unsigned char c) {
        return static_cast<char>(std::tolower(c));
      });
  return value;
}

}  // namespace

bool isExcludedMasterName(const std::string& master_name)
{
  const std::string name = lower(master_name);
  for (const char* token : {"flop",
                            "dff",
                            "latch",
                            "scan",
                            "reset",
                            "clock",
                            "tap",
                            "fill",
                            "endcap",
                            "macro",
                            "hbt"}) {
    if (name.find(token) != std::string::npos) {
      return true;
    }
  }
  return false;
}

bool isMovableDataRegisterMasterName(const std::string& master_name)
{
  const std::string name = lower(master_name);
  const bool is_dff = name.find("dff") != std::string::npos
                      || name.find("flop") != std::string::npos;
  if (!is_dff) {
    return false;
  }
  for (const char* token : {"sdff",
                            "scan",
                            "latch",
                            "clock",
                            "tap",
                            "fill",
                            "endcap",
                            "macro",
                            "hbt"}) {
    if (name.find(token) != std::string::npos) {
      return false;
    }
  }
  return true;
}

bool singleDriverAllowed(const int driver_count)
{
  return driver_count <= 1;
}

int migrationLimit(const int eligible_cells, const double percent)
{
  if (eligible_cells <= 0 || percent <= 0.0) {
    return 0;
  }
  return static_cast<int>(
      std::floor(static_cast<double>(eligible_cells) * percent / 100.0));
}

int hbtIncreaseLimit(const int eligible_cells, const double guard_percent)
{
  return std::max(2,
                  static_cast<int>(std::ceil(
                      std::max(0.0, static_cast<double>(eligible_cells))
                      * std::max(0.0, guard_percent) / 100.0)));
}

bool gridAligned(const int coordinate, const int origin, const int grid)
{
  return grid > 0 && (coordinate - origin) % grid == 0;
}

bool boxesOverlap(const GeometryBox& lhs, const GeometryBox& rhs)
{
  return lhs.x1 < rhs.x2 && rhs.x1 < lhs.x2 && lhs.y1 < rhs.y2
         && rhs.y1 < lhs.y2;
}

std::pair<int64_t, int64_t> boxEdgeGaps(const GeometryBox& lhs,
                                        const GeometryBox& rhs)
{
  return {std::max(int64_t{lhs.x1} - rhs.x2, int64_t{rhs.x1} - lhs.x2),
          std::max(int64_t{lhs.y1} - rhs.y2, int64_t{rhs.y1} - lhs.y2)};
}

bool boxesViolateSpacing(const GeometryBox& lhs,
                         const GeometryBox& rhs,
                         const int spacing)
{
  const auto [gap_x, gap_y] = boxEdgeGaps(lhs, rhs);
  return gap_x < spacing && gap_y < spacing;
}

bool nearestLegalHbtLocation(const GeometryBox& bounds,
                             const int width,
                             const int height,
                             const int spacing,
                             const int quantum,
                             const int desired_x,
                             const int desired_y,
                             const std::vector<GeometryBox>& obstacles,
                             int& result_x,
                             int& result_y)
{
  if (width <= 0 || height <= 0 || spacing < 0 || quantum <= 0) {
    return false;
  }
  // Work in quantum indices, with floor/ceil defined for negative origins.
  const auto floor_index = [quantum](const int64_t coordinate) {
    const int64_t quotient = coordinate / quantum;
    return quotient - (coordinate % quantum < 0 ? 1 : 0);
  };
  const auto ceil_index
      = [&](const int64_t coordinate) { return -floor_index(-coordinate); };
  const int64_t min_x = ceil_index(bounds.x1);
  const int64_t min_y = ceil_index(bounds.y1);
  const int64_t max_x = floor_index(int64_t{bounds.x2} - width);
  const int64_t max_y = floor_index(int64_t{bounds.y2} - height);
  if (min_x > max_x || min_y > max_y) {
    return false;
  }
  struct ForbiddenOrigins
  {
    int64_t x1;
    int64_t y1;
    int64_t x2;
    int64_t y2;
  };
  std::vector<ForbiddenOrigins> forbidden;
  std::vector<int64_t> candidate_y{
      min_y,
      max_y,
      std::clamp(floor_index(desired_y), min_y, max_y),
      std::clamp(ceil_index(desired_y), min_y, max_y)};
  forbidden.reserve(obstacles.size());
  candidate_y.reserve(2 * obstacles.size() + candidate_y.size());
  for (const GeometryBox& box : obstacles) {
    // The forbidden origin rectangle is OPEN on its continuous boundary:
    // x == box.x2 + spacing is legal, including zero spacing.
    const ForbiddenOrigins item{
        std::max(min_x, floor_index(int64_t{box.x1} - width - spacing) + 1),
        std::max(min_y, floor_index(int64_t{box.y1} - height - spacing) + 1),
        std::min(max_x, ceil_index(int64_t{box.x2} + spacing) - 1),
        std::min(max_y, ceil_index(int64_t{box.y2} + spacing) - 1)};
    if (item.x1 > item.x2 || item.y1 > item.y2) {
      continue;
    }
    forbidden.push_back(item);
    if (item.y1 > min_y) {
      candidate_y.push_back(item.y1 - 1);
    }
    if (item.y2 < max_y) {
      candidate_y.push_back(item.y2 + 1);
    }
  }
  std::sort(candidate_y.begin(), candidate_y.end());
  candidate_y.erase(std::unique(candidate_y.begin(), candidate_y.end()),
                    candidate_y.end());
  std::sort(candidate_y.begin(), candidate_y.end(), [&](auto lhs, auto rhs) {
    return std::make_pair(std::abs(lhs * quantum - desired_y), lhs)
           < std::make_pair(std::abs(rhs * quantum - desired_y), rhs);
  });

  // The active x-interval union changes only at obstacle y boundaries.
  // Therefore an L1 optimum occurs at the desired y or one of those
  // boundaries; there is no need to scan every 0.01-um lattice point.
  bool found = false;
  int64_t best_distance = std::numeric_limits<int64_t>::max();
  int64_t best_x = 0;
  int64_t best_y = 0;
  std::vector<std::pair<int64_t, int64_t>> intervals;
  intervals.reserve(forbidden.size());
  for (const int64_t y : candidate_y) {
    const int64_t distance_y = std::abs(y * quantum - desired_y);
    if (distance_y > best_distance) {
      break;
    }
    intervals.clear();
    for (const auto& item : forbidden) {
      if (item.y1 <= y && y <= item.y2) {
        intervals.emplace_back(item.x1, item.x2);
      }
    }
    std::sort(intervals.begin(), intervals.end());
    const auto consider_interval = [&](const int64_t left,
                                       const int64_t right) {
      if (left > right) {
        return;
      }
      for (const int64_t x : {std::clamp(floor_index(desired_x), left, right),
                              std::clamp(ceil_index(desired_x), left, right)}) {
        const int64_t distance = std::abs(x * quantum - desired_x) + distance_y;
        if (!found
            || std::make_tuple(distance, y, x)
                   < std::make_tuple(best_distance, best_y, best_x)) {
          found = true;
          best_distance = distance;
          best_x = x;
          best_y = y;
        }
      }
    };
    int64_t cursor = min_x;
    for (const auto& [left, right] : intervals) {
      consider_interval(cursor, left - 1);
      cursor = std::max(cursor, right + 1);
    }
    consider_interval(cursor, max_x);
  }
  if (found) {
    result_x = static_cast<int>(best_x * quantum);
    result_y = static_cast<int>(best_y * quantum);
  }
  return found;
}

bool geometryNotWorse(const GeometryViolations& before,
                      const GeometryViolations& after)
{
  for (const auto& [identity, deficit] : after) {
    const auto old = before.find(identity);
    if (old == before.end() || deficit.first > old->second.first
        || deficit.second > old->second.second) {
      return false;
    }
  }
  return true;
}

TopologyTransition classifyTopology(const bool before_cross_die,
                                    const bool after_cross_die,
                                    const bool driver_changed)
{
  if (driver_changed && after_cross_die) {
    return TopologyTransition::DriverFlip;
  }
  if (!before_cross_die && after_cross_die) {
    return TopologyTransition::ToCrossDie;
  }
  if (before_cross_die && !after_cross_die) {
    return TopologyTransition::ToSameDie;
  }
  return TopologyTransition::SameTier;
}

bool clockCrossingIncreases(const bool before_bottom,
                            const bool before_upper,
                            const bool after_bottom,
                            const bool after_upper)
{
  const bool before_cross_die = before_bottom && before_upper;
  const bool after_cross_die = after_bottom && after_upper;
  return !before_cross_die && after_cross_die;
}

}  // namespace lol
}  // namespace dpl
