# Installation from pinned upstream sources

Run these commands from the STAR-3D repository using a new workspace.
The installer verifies upstream and overlay file identities.
The installer copies each overlay relative to its upstream project root.

Install Git, GNU Make, CMake, a C++17 compiler, GNU tar, and `zstd`. Archive
installation streams decompression and needs no temporary uncompressed tar.

## Fixed repositories

| Repository | Commit |
| --- | --- |
| [Open3DBench](https://github.com/lamda-bbo/Open3DBench) | `e6d23148beed101b7741960f8aa967544259b0df` |
| [OpenROAD](https://github.com/The-OpenROAD-Project/OpenROAD) | `8396d08669f418279c89b5bbd4d7e3f5204d3288` |
| [TaiWei-Pin-3D](https://github.com/CODA-Team/TaiWei-Pin-3D) | `c85b79352eefc31a588da3ef873e4fd68a3df3f2` |
| [ORFS-Research](https://github.com/ieee-ceda-datc/ORFS-Research) | `568eb04da9173695d6bfc1b10ba868e0b6b8a9fa` |
| [OpenROAD-Research](https://github.com/ieee-ceda-datc/OpenROAD-Research) | `305d3ba2ddfd00591924cc586ad408179f566afe` |

The LS-benchmark source revision is retained in the lock for dataset attribution;
the supplied input archives contain the selected RTL and headers.

## Open3DBench

```bash
"$PYTHON_BIN" -B scripts/fetch_upstreams.py --flow open3dbench --workspace "$WORKSPACE"
"$PYTHON_BIN" -B scripts/install.py --flow open3dbench --workspace "$WORKSPACE" --check
"$PYTHON_BIN" -B scripts/install.py --flow open3dbench --workspace "$WORKSPACE" --apply
"$PYTHON_BIN" -B scripts/build_native.py --flow open3dbench --workspace "$WORKSPACE"
"$PYTHON_BIN" -B scripts/build_openroad.py --flow open3dbench --workspace "$WORKSPACE" --image star3d/open3dbench:8396d086 --jobs 4
```

The installer creates an independent `OpenROAD-3D-test/flow` from the pinned
upstream `OpenROAD-3D/flow`, applies the Liberty patch, and overlays only the
modified flow files and algorithm sources. OpenROAD changes are applied to
`OpenROAD-3D-test/openroad-src`. The Docker build uses the pinned base image
digest and exports the new tool as `OpenROAD-3D-test/release-tools/openroad`.
It also builds Yosys at commit `77005b69a2f693425294dab62c49164edb15bf10`
under `/opt/star3d-yosys` for RTL synthesis.

For source-to-placement runs, follow the pinned Place-LoL README to install the
converter and its Torch/C++ ABI dependencies. Its upstream assets are
[benchmarks_lol.tar.gz](https://drive.google.com/file/d/1wVYCgee2k7_1JdmV4o6Q4sIgDpoCkAcn/view)
and [binaries.tar.gz](https://drive.google.com/file/d/1HHbYQmv12SQ_xUKSnKMVI6RVyX3Z8hPf/view).
Extract them under `Place-LoL`; rename `benchmarks_lol` to `benchmarks`.

Build the converter with the same host CPython 3.9 interpreter used by
`scripts/run.py`, including its development headers, OpenMP, Boost, and Zlib.
The converter environment uses Torch 2.2.1. Compute the C++ ABI flag from the
installed Torch and use the same Python interpreter for CMake and runtime:

```bash
"$PYTHON_BIN" -m pip install -r requirements-frontend.txt
STAR3D_TORCH_ABI=$("$PYTHON_BIN" -c 'import torch; print(int(torch.compiled_with_cxx11_abi()))')
cmake -S "$WORKSPACE/Open3DBench/Place-LoL" \
  -B "$WORKSPACE/Open3DBench/Place-LoL/build_convert_only" \
  -DPLACELOL_CONVERT_ONLY=ON -DPython_EXECUTABLE="$PYTHON_BIN" \
  -DPYTHON_EXECUTABLE="$PYTHON_BIN" -DCMAKE_CXX_ABI="$STAR3D_TORCH_ABI"
cmake --build "$WORKSPACE/Open3DBench/Place-LoL/build_convert_only" --parallel 4
cmake --install "$WORKSPACE/Open3DBench/Place-LoL/build_convert_only"
```

This converter is only needed for the fresh RTL/placement entry. The archived
unrouted checkpoint entry does not need Torch or a placer.

Install the selected contest placers through the upstream Place-LoL
distribution. RTL runs invoke the installed placer through the driver
interface described in [reproduction](reproduction.md).

## TaiWei

Install the fixed upstream toolchain dependencies, Yosys, and GCC 12 as described
by the pinned TaiWei and ORFS repositories. Then run:

```bash
"$PYTHON_BIN" -B scripts/fetch_upstreams.py --flow taiwei --workspace "$WORKSPACE"
"$PYTHON_BIN" -B scripts/install.py --flow taiwei --workspace "$WORKSPACE" --check
"$PYTHON_BIN" -B scripts/install.py --flow taiwei --workspace "$WORKSPACE" --apply
"$PYTHON_BIN" -B scripts/build_native.py --flow taiwei --workspace "$WORKSPACE"
"$PYTHON_BIN" -B scripts/build_openroad.py --flow taiwei --workspace "$WORKSPACE" --jobs 4
```

The overlay is relative to `$WORKSPACE/TaiWei`, with sibling directories
`TaiWei-pin-3d`, `ORFS-Research`, and `v003_budget4`. The modified OpenROAD is
built separately as `TaiWei-pin-3d/cell_reassignment/tools/openroad-cts-sinks`.
For custom dependency prefixes pass `--cmake-arg=-DCMAKE_PREFIX_PATH=/path`.

## Required integration components

1. Open3DBench's Liberty patch supplies six upper inverter models,
   `INV_X1_upper`, `INV_X2_upper`, `INV_X4_upper`, `INV_X8_upper`,
   `INV_X16_upper`, and `INV_X32_upper`.
2. Open3DBench's `full_repair_20260908/physical.py` restores legal
   row/site orientations while preserving ordinary-cell XY. HBT geometry
   repair completes baseline preparation before B is fixed.
3. TaiWei's OpenROAD patch preserves sink identity in `HTreeBuilder.cpp/.h` when
   different logical sinks share cross-tier XY. It preserves identities during
   clustering and final subnet construction.

The remaining OpenROAD/flow changes provide tier-safe repair, physical
transactions, routing checkpoints, and top-layer pin access. Apply all modifications
before creating baseline or candidate results.
