// Standalone tests use the same pure geometry routines as LolRefiner.  They
// intentionally need neither an OpenDB database nor a full OpenROAD build.
#include <algorithm>
#include <cmath>
#include <iostream>
#include <limits>
#include <random>
#include <stdexcept>
#include <string>
#include <tuple>
#include <vector>

#include "dpl/LolRefinerTestSupport.h"

namespace {

using dpl::lol::boxesViolateSpacing;
using dpl::lol::GeometryBox;
using dpl::lol::nearestLegalHbtLocation;

void require(const bool condition, const std::string& message)
{
  if (!condition) {
    throw std::runtime_error(message);
  }
}

bool bruteForce(const GeometryBox& bounds,
                const int width,
                const int height,
                const int spacing,
                const int quantum,
                const int desired_x,
                const int desired_y,
                const std::vector<GeometryBox>& obstacles,
                int& out_x,
                int& out_y)
{
  bool found = false;
  int best = std::numeric_limits<int>::max();
  for (int y = bounds.y1; y + height <= bounds.y2; y++) {
    for (int x = bounds.x1; x + width <= bounds.x2; x++) {
      if (x % quantum != 0 || y % quantum != 0) {
        continue;
      }
      const GeometryBox candidate{x, y, x + width, y + height};
      if (std::any_of(obstacles.begin(), obstacles.end(), [&](auto obstacle) {
            return boxesViolateSpacing(candidate, obstacle, spacing);
          })) {
        continue;
      }
      const int distance = std::abs(x - desired_x) + std::abs(y - desired_y);
      if (!found
          || std::make_tuple(distance, y, x)
                 < std::make_tuple(best, out_y, out_x)) {
        found = true;
        best = distance;
        out_x = x;
        out_y = y;
      }
    }
  }
  return found;
}

void checkKeepout()
{
  // Actual AES audit example, expressed in 0.01 um units.  The legacy
  // overlap-only implementation accepted this non-overlapping pair.
  const GeometryBox aes_new{2465, 6720, 2565, 6820};
  const GeometryBox aes_old{2350, 6550, 2450, 6650};
  require(!dpl::lol::boxesOverlap(aes_new, aes_old),
          "AES boxes must not overlap");
  require(boxesViolateSpacing(aes_new, aes_old, 100),
          "AES 1 um keepout missed");
  require(!boxesViolateSpacing({0, 0, 100, 100}, {200, 0, 300, 100}, 100),
          "exact x spacing must be legal");
  require(!boxesViolateSpacing({0, 0, 100, 100}, {0, 200, 100, 300}, 100),
          "exact y spacing must be legal");
  require(boxesViolateSpacing({0, 0, 100, 100}, {199, 199, 299, 299}, 100),
          "diagonal rectangular keepout missed");
  require(!boxesViolateSpacing({0, 0, 100, 100}, {100, 0, 200, 100}, 0),
          "touching boxes must be legal at zero spacing");
  require(boxesViolateSpacing({0, 0, 100, 100}, {99, 0, 199, 100}, 0),
          "overlap must remain illegal at zero spacing");
  require(!boxesViolateSpacing({-2100000000, 0, -2099999900, 100},
                               {2099999900, 0, 2100000000, 100},
                               100),
          "DBU gap arithmetic overflowed");
}

void checkNearestAndFailure()
{
  int x = -99;
  int y = -98;
  const std::vector<GeometryBox> fixed{{0, 0, 100, 100}};
  require(nearestLegalHbtLocation(
              {0, 0, 500, 500}, 100, 100, 100, 1, 100, 0, fixed, x, y),
          "nearby legal HBT location not found");
  require(x == 200 && y == 0,
          "expected minimum displacement to exact keepout edge");
  const GeometryBox legal{x, y, x + 100, y + 100};
  require(!boxesViolateSpacing(legal, fixed.front(), 100),
          "new HBT is illegal");
  x = -99;
  y = -98;
  require(!nearestLegalHbtLocation(
              {0, 0, 100, 100}, 100, 100, 100, 1, 0, 0, fixed, x, y),
          "fully occupied die must fail");
  require(x == -99 && y == -98, "failed search mutated its output");
  require(fixed.front().x1 == 0 && fixed.front().x2 == 100,
          "search moved a fixed HBT");
  require(!nearestLegalHbtLocation(
              {0, 0, 99, 100}, 100, 100, 100, 1, 0, 0, {}, x, y),
          "undersized die must fail");
  require(nearestLegalHbtLocation(
              {-17, -13, 43, 47}, 9, 11, 4, 3, -16, -12, {}, x, y),
          "nonzero/negative die origin not supported");
  require(x == -15 && y == -12, "quantization was incorrectly core-relative");
}

void checkSequentialCapacity()
{
  std::vector<GeometryBox> placed;
  // Exactly nine 1x1 terminals with spacing 1 fit on this 5x5 die.
  for (int index = 0; index < 9; index++) {
    int x = -1;
    int y = -1;
    require(
        nearestLegalHbtLocation({0, 0, 5, 5}, 1, 1, 1, 1, 0, 0, placed, x, y),
        "sequential insertion missed available capacity");
    const GeometryBox candidate{x, y, x + 1, y + 1};
    for (const auto& existing : placed) {
      require(!boxesViolateSpacing(candidate, existing, 1),
              "new HBT ignored another new HBT in same transaction");
    }
    placed.push_back(candidate);
  }
  int x = -1;
  int y = -1;
  require(
      !nearestLegalHbtLocation({0, 0, 5, 5}, 1, 1, 1, 1, 0, 0, placed, x, y),
      "over-capacity insertion must fail for transaction rollback");
}

void checkViolationIdentity()
{
  using dpl::lol::geometryNotWorse;
  using dpl::lol::GeometryViolations;
  const GeometryViolations before{{"HBT_A:HBT_B", {15, 20}},
                                  {"HBT_C:HBT_D", {10, 10}}};
  require(geometryNotWorse(before, {}), "complete repair rejected");
  require(geometryNotWorse(before, {{"HBT_A:HBT_B", {10, 20}}}),
          "existing pair improvement rejected");
  require(!geometryNotWorse(before, {{"HBT_E:HBT_F", {1, 1}}}),
          "fewer counts must not authorize a new violating pair");
  require(!geometryNotWorse(before, {{"HBT_A:HBT_B", {16, 1}}}),
          "worse x deficit hidden by a better y deficit");
}

void checkAgainstExhaustiveOracle()
{
  std::mt19937 rng(20260906);
  for (int trial = 0; trial < 5000; trial++) {
    const int width = 1 + rng() % 6;
    const int height = 1 + rng() % 6;
    const int spacing = rng() % 5;
    const int quantum = 1 + rng() % 5;
    const int desired_x = static_cast<int>(rng() % 61) - 30;
    const int desired_y = static_cast<int>(rng() % 61) - 30;
    std::vector<GeometryBox> obstacles;
    const int count = rng() % 10;
    for (int index = 0; index < count; index++) {
      const int x = static_cast<int>(rng() % 41) - 20;
      const int y = static_cast<int>(rng() % 41) - 20;
      obstacles.push_back({x,
                           y,
                           x + 1 + static_cast<int>(rng() % 8),
                           y + 1 + static_cast<int>(rng() % 8)});
    }
    const GeometryBox bounds{-13, -11, 17, 19};
    int search_x = -999;
    int search_y = -999;
    int oracle_x = -999;
    int oracle_y = -999;
    const bool search = nearestLegalHbtLocation(bounds,
                                                width,
                                                height,
                                                spacing,
                                                quantum,
                                                desired_x,
                                                desired_y,
                                                obstacles,
                                                search_x,
                                                search_y);
    const bool oracle = bruteForce(bounds,
                                   width,
                                   height,
                                   spacing,
                                   quantum,
                                   desired_x,
                                   desired_y,
                                   obstacles,
                                   oracle_x,
                                   oracle_y);
    require(search == oracle
                && (!search || (search_x == oracle_x && search_y == oracle_y)),
            "nearest search differs from exhaustive oracle, trial "
                + std::to_string(trial));
  }
}

}  // namespace

int main()
{
  try {
    checkKeepout();
    checkNearestAndFailure();
    checkSequentialCapacity();
    checkViolationIdentity();
    checkAgainstExhaustiveOracle();
    std::cout
        << "PASS: HBT edge keepout, nearest placement, immutable obstacles, "
           "capacity failure, violation identity, 5000 exhaustive-oracle "
           "cases\n";
  } catch (const std::exception& error) {
    std::cerr << "FAIL: " << error.what() << '\n';
    return 1;
  }
  return 0;
}
