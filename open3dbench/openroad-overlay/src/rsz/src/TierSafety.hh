// Copyright (c) 2026, Open3DBench contributors
// SPDX-License-Identifier: BSD-3-Clause

#pragma once

#include <string_view>

namespace rsz::tier {

// The merged Open3DBench LoL library encodes physical tiers in master names.
// Keep this policy independent of Liberty's Boolean equivalence classes:
// an electrically equivalent cell on the other die is not a sizing option.
constexpr int none = 0;
constexpr int bottom = 1;
constexpr int upper = 2;
constexpr int mixed = bottom | upper;

inline bool isHbt(std::string_view master)
{
  return master.substr(0, 4) == "HBT_";
}

inline int masterTier(std::string_view master)
{
  if (master.size() >= 7 && master.substr(master.size() - 7) == "_bottom") {
    return bottom;
  }
  if (master.size() >= 6 && master.substr(master.size() - 6) == "_upper") {
    return upper;
  }
  return none;
}

inline int pinTier(std::string_view master, std::string_view pin)
{
  if (isHbt(master)) {
    // Pin names denote physical sides, independently of HBT direction.
    if (pin == "BOT") {
      return bottom;
    }
    if (pin == "TOP") {
      return upper;
    }
    // Unknown HBT pins must not silently become ordinary 2D pins.
    return mixed;
  }
  return masterTier(master);
}

inline bool swappable(std::string_view source, std::string_view replacement)
{
  return !isHbt(source) && !isHbt(replacement)
         && masterTier(source) == masterTier(replacement);
}

}  // namespace rsz::tier
