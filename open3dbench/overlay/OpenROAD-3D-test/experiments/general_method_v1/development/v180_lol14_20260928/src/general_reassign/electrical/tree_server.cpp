// Host adapter for the existing native STT archive. No OpenDB or STA session.
#include "tree_abi.h"
#include <algorithm>
#include <array>
#include <iostream>
#include <stdexcept>

// Same rectangle test used by SteinerTreeBuilder::checkTree; diagnostics omitted.
static bool checkTree(const stt::Tree& tree) {
  if (tree.deg > 100) return true;
  using Rect = std::array<int, 4>;
  std::vector<Rect> boxes;
  for (const auto& p : tree.branch) {
    const auto& q = tree.branch.at(p.n);
    boxes.push_back({std::min(p.x,q.x), std::min(p.y,q.y),
                     std::max(p.x,q.x), std::max(p.y,q.y)});
  }
  for (size_t i=0; i<boxes.size(); ++i) {
    const auto& a = boxes[i];
    if (a[0]==a[2] && a[1]==a[3]) continue;
    for (size_t j=i+1; j<boxes.size(); ++j) {
      const auto& b = boxes[j];
      if (b[0]==b[2] && b[1]==b[3]) continue;
      const bool intersects = a[0]<=b[2] && b[0]<=a[2] && a[1]<=b[3] && b[1]<=a[3];
      const bool common_x = a[0]==b[0] || a[0]==b[2] || a[2]==b[0] || a[2]==b[2];
      const bool common_y = a[1]==b[1] || a[1]==b[3] || a[3]==b[1] || a[3]==b[3];
      if (intersects && !(common_x && common_y)) return false;
    }
  }
  return true;
}

int main() {
  std::ios::sync_with_stdio(false);
  int count, driver;
  while (std::cin >> count >> driver) {
    if (count<2 || driver<0 || driver>=count) return 2;
    std::vector<int> x(count), y(count);
    for (int i=0; i<count; ++i) if (!(std::cin >> x[i] >> y[i])) return 2;
    auto tree = pdr::primDijkstra(x,y,driver,0.3f,nullptr);
    bool fallback = !checkTree(tree);
    if (fallback) tree = stt::flt::flute(x,y,3);
    std::cout << tree.branch.size() << ' ' << fallback;
    for (const auto& p : tree.branch) std::cout << ' ' << p.x << ' ' << p.y << ' ' << p.n;
    std::cout << '\n' << std::flush;
  }
}
