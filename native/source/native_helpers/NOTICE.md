# Native helper sources

This directory provides the source dependencies for the V180 electrical tree
helper.

The Prim-Dijkstra alpha is 0.3, and the FLUTE fallback accuracy is 3. The build
script encodes the FLUTE tables using the MakeDatVar.tcl representation. LEMON
uses LEMON_ONLY_TEMPLATES.

The Linux C++ dependency headers include Boost 1.87, LEMON 1.3.1, and spdlog
1.15.0 with bundled fmt. License texts are preserved here and under the
repository's `licenses/` directory.
