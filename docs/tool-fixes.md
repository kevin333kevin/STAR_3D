# Tool integration

Install every release patch and overlay before creating baselines or running
cell reassignment. `scripts/install.py` applies them to the fixed upstream
commits.

| Component | Released implementation | Function |
| --- | --- | --- |
| Open3DBench upper inverter models | `open3dbench/patches/0001-complete-upper-inverters.patch` | Adds upper INV models with strengths 1, 2, 4, 8, 16, 32 |
| Open3DBench placement orientations | `open3dbench/overlay/OpenROAD-3D-test/experiments/full_repair_20260908/physical.py`, functions `seed_orientations` and `legal_orientations` | Applies row/site and macro symmetries while preserving ordinary-cell XY and master |
| TaiWei CTS sink identities | `taiwei/patches/openroad.patch`, `src/cts/src/HTreeBuilder.cpp` and `.h` | Preserves distinct logical sinks at coincident cross-tier XY during clustering and subnet construction |

The orientation correction runs before baseline B is fixed and preserves
ordinary-cell XY. HBT geometry repair is performed during baseline preparation.
The TaiWei correction preserves sink identities through clustering and subnet
construction.

Additional integration components:

- Open3DBench's `openroad.patch` and `openroad-overlay/` provide the retained
  cross-tier placement/repair APIs, physical transaction handling, and
  routing checkpoints. Modified flow files are provided in
  `open3dbench/overlay/OpenROAD-3D-test/flow/`.
- TaiWei's `openroad.patch` also includes the necessary top-layer pin-access
  support in `FlexPA_acc_point.cpp`. `flow.patch` and
  `input-parameters.patch` supply routing and measurement settings,
  environment setup, and explicit input overrides.
- Source overlays supply the algorithm controllers, pre-route observation,
  frozen candidate evaluation, selection, and native validity checks.

Overlay directories use the same relative paths as the target workspace.
See [installation](installation.md) for build commands and
[tests](validation.md) for regression and native CTS commands.
