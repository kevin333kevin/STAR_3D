# Tests

Run the following commands from the repository root:

```bash
"$PYTHON_BIN" -B scripts/verify_release.py
"$PYTHON_BIN" -B scripts/verify_selection.py
"$PYTHON_BIN" -B -m unittest discover -s tests -v
"$PYTHON_BIN" -B scripts/test_release.py --out /absolute/path/to/local-test-results
```

Build the native helper with `scripts/build_native.py` before running the
source suite. Pass its executable with
`scripts/test_release.py --native-helper /absolute/path/to/tree_server`.

## Native CTS fixtures

After installing TaiWei, run:

```bash
source "$WORKSPACE/TaiWei/TaiWei-pin-3d/env.sh"
"$PYTHON_BIN" -B "$WORKSPACE/TaiWei/TaiWei-pin-3d/cell_reassignment/tests/cts_collision/run_native.py" \
  --openroad "$WORKSPACE/TaiWei/TaiWei-pin-3d/cell_reassignment/tools/openroad-cts-sinks" \
  --platform-dir "$WORKSPACE/TaiWei/TaiWei-pin-3d/platforms/nangate45_3D" \
  --threads 2 --out /absolute/path/to/new/cts-checks \
  --case small --case no_clustering --case normal_clustering \
  --case mixed_singleton_clustering --case second_level
```

Test output is written to the directory specified by `--out`.
