// Copyright (c) 2026, Open3DBench contributors
// SPDX-License-Identifier: BSD-3-Clause

#include <iostream>
#include <utility>

#include "TierSafety.hh"

// Standalone because the production checkpoint image does not have GoogleTest.
// Explicit checks remain active in release builds (unlike assert()).
int main()
{
  using namespace rsz::tier;
  const std::pair<bool, const char*> cases[] = {
      {masterTier("AND2_X1_bottom") == bottom, "bottom master"},
      {masterTier("AND2_X4_upper") == upper, "upper master"},
      {masterTier("DFF_X1") == none, "conventional 2D master"},
      {masterTier("bottom_logic") == none, "suffix, not substring"},
      {masterTier("A") == none, "short master name"},
      {masterTier("") == none, "empty master name"},
      {swappable("AND2_X1_bottom", "AND2_X4_bottom"), "same-bottom sizing"},
      {swappable("BUF_X1_upper", "BUF_X8_upper"), "same-upper sizing"},
      {!swappable("AND2_X1_bottom", "AND2_X4_upper"),
       "reject cross-tier sizing"},
      {!swappable("BUF_X1_upper", "BUF_X1"), "reject losing tier"},
      {!swappable("BUF_X1", "BUF_X1_bottom"), "reject gaining a tier"},
      {swappable("AND2_X1", "AND2_X4"), "preserve 2D gate sizing"},
      {swappable("BUF_X1", "BUF_X8"), "preserve 2D buffer sizing"},
      {pinTier("DFF_X1", "D") == none, "2D pin"},
      {isHbt("HBT_BOTIN"), "identify bottom-input HBT"},
      {isHbt("HBT_TOPIN"), "identify upper-input HBT"},
      {!isHbt("HBT"), "HBT prefix requires separator"},
      {!swappable("HBT_BOTIN", "BUF_X1_bottom"), "HBT is not a logic buffer"},
      {!swappable("BUF_X1_upper", "HBT_TOPIN"), "logic buffer is not an HBT"},
      {!swappable("HBT_BOTIN", "HBT_TOPIN"), "reject unmanaged HBT flip"},
      {!swappable("HBT_TOPIN", "HBT_TOPIN"), "reject HBT sizing transaction"},
      {pinTier("HBT_BOTIN", "BOT") == bottom, "bottom-input BOT side"},
      {pinTier("HBT_TOPIN", "BOT") == bottom, "upper-input BOT side"},
      {pinTier("HBT_BOTIN", "TOP") == upper, "bottom-input TOP side"},
      {pinTier("HBT_TOPIN", "TOP") == upper, "upper-input TOP side"},
      {pinTier("HBT_OTHER", "A") == mixed, "fail closed for unknown HBT pin"},
      {(pinTier("HBT_BOTIN", "BOT") | pinTier("AND2_X1_bottom", "A1"))
           == bottom,
       "valid bottom physical net includes HBT pin"},
      {(pinTier("HBT_TOPIN", "TOP") | pinTier("AND2_X1_upper", "ZN")) == upper,
       "valid upper physical net includes HBT pin"},
      {(pinTier("HBT_BOTIN", "TOP") | pinTier("AND2_X1_bottom", "A1")) == mixed,
       "wrong-side HBT connection is a mixed physical net"},
  };
  int count = 0;
  int failures = 0;
  for (const auto& [passed, name] : cases) {
    ++count;
    if (!passed) {
      ++failures;
      std::cerr << "FAIL: " << name << '\n';
    }
  }
  std::cout << "tier safety policy: " << count - failures << "/" << count
            << " checks passed\n";
  return failures == 0 ? 0 : 1;
}
