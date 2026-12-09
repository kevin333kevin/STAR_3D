# Discover a cell reassignment algorithm for two-tier 3D ICs

## Start the Codex session

Run the following in Bash from the root of the STAR-3D checkout, with CPython
3.9 active. Both agents will work in `star3d-discovery`, a sibling of the
checkout. The native-tool installation uses `WORKSPACE` for the directory
containing Open3DBench and TaiWei.

```bash
export RELEASE="$(pwd -P)"
export STUDY="$(dirname "$RELEASE")/star3d-discovery"
export WORKSPACE="$STUDY/tools"
export DATA_ROOT="$STUDY/data"
export PYTHON_BIN="$(command -v python3.9)"
mkdir -p "$WORKSPACE" "$DATA_ROOT" "$STUDY"/{archives,baselines,optimizer,config,research,rounds,transfer}
declare -p RELEASE STUDY WORKSPACE DATA_ROOT PYTHON_BIN > "$STUDY/paths.env"
"$PYTHON_BIN" -m pip install -r "$RELEASE/requirements-test.txt"
```

Install the native tools in `$WORKSPACE` using those variables. This includes
the upper-tier inverter models and placement orientation handling for
Open3DBench, and the CTS sink identity correction for TaiWei. Download
`star3d-open3dbench-inputs-v1.tar.zst` and `star3d-taiwei-inputs-v1.tar.zst`
to `$STUDY/archives` from the dataset linked in the repository README.
[Installation](../docs/installation.md) and [dataset download](../README.md#star-3d).

```bash
for flow in open3dbench taiwei; do
  tar --zstd -xf "$STUDY/archives/star3d-${flow}-inputs-v1.tar.zst" -C "$DATA_ROOT"
done
```

The command below gives the **Discovery task** to the main Codex session.
It selects GPT-6.1 Sol at `xhigh` and enables subagent calls in Codex CLI
0.166.0. Run it on the Linux host with access to Docker and the native EDA
tools. [Codex subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents).

```bash
codex --cd "$STUDY" --model gpt-6.1-sol -c 'model_reasoning_effort="xhigh"' \
  -c agents.enabled=true --enable multi_agent_v2 --sandbox workspace-write --search \
  "$(sed -n '/^## Discovery task$/,$p' "$RELEASE/prompts/README.md")"
```

## Discovery task

You are the implementation agent. Develop a timing-driven cell reassignment
algorithm from scratch for a legal, timing-optimized two-tier placement. Your
program will decide which combinational cells to move to the opposite die
after detailed placement and before global routing. Optimize extracted
post-routing setup worst negative slack (WNS) and total negative slack (TNS).
Implement the ideas, run the native tools, and use the measurements to decide
what to try next.

### Workspace and baseline

Start in the directory containing `paths.env`. Source it in Bash to recover
the absolute paths in each new shell. Use the checkout for baseline
preparation, tool interfaces, technology files, and design constraints. Begin
the optimizer in the empty `$STUDY/optimizer` directory. Use these locations
throughout the study.

| Location | Contents |
| --- | --- |
| `$DATA_ROOT/<flow>/<design>/inputs/` | RTL, constraints, technology and flow inputs |
| `$STUDY/baselines/<flow>/<design>/baseline/` | Physical input or its binding, and reference timing for a design |
| `$STUDY/optimizer/`, `$STUDY/config/` | Shared optimizer source, native adapters, and shared search settings |
| `$STUDY/research/` | Research agent's ideas, pseudocode, and proposed comparisons |
| `$STUDY/rounds/r001/`, `r002/`, ... | Revision under test, native runs by flow and design, and measurements returned to the agents |
| `$STUDY/transfer/` | Runs of the frozen optimizer on additional designs |

Develop the algorithm on the five Open3DBench designs `aes`, `dynamic_node`,
`ibex`, `jpeg`, and `swerv_wrapper`. For each design,
`B` is its fixed `Baseline_opt` after timing repair and legalization.
On Open3DBench the input geometry and timing constraints are
`$DATA_ROOT/open3dbench/<design>/checkpoint/B.odb` and `approved.sdc`.
The Liberty views, routing settings and extraction rules are in
`inputs/evaluation_models/` for that design.

Prepare and measure the five baselines once. Start each output in a new
directory. Reuse it for every subsequent revision. The baseline command
stops before reassignment.

```bash
source ./paths.env
for design in aes dynamic_node ibex jpeg swerv_wrapper; do
  "$PYTHON_BIN" -B "$RELEASE/scripts/run.py" --flow open3dbench --design "$design" \
    --start checkpoint --baseline-only --workspace "$WORKSPACE" --data-root "$DATA_ROOT" \
    --openroad "$WORKSPACE/Open3DBench/OpenROAD-3D-test/release-tools/openroad" \
    --image star3d/open3dbench:8396d086 --out "$STUDY/baselines/open3dbench/$design"
done
```

In each baseline directory, `search_inputs.json` binds the unrouted design
and technology. `evaluation_inputs.json` and `B_final/metrics.json` supply
the evaluator's routed reference. Read `max_wns_ns` and `max_tns_ns` as
setup WNS and TNS. Use the baseline at the same analysis stage as the
candidate whenever you calculate a change. For the early reference, load
the baseline GRT checkpoint, estimate global-routing parasitics, and measure
setup slack with the same SDC and Liberty views used for a candidate's GRT.

If building an Open3DBench baseline from RTL, fill
`$STUDY/config/placers.json` from `$RELEASE/configs/placers.example.json`
with the installed contest placer commands. Use the same baseline command
with `--start rtl --placer-config "$STUDY/config/placers.json"` and a fresh
output directory. This runs synthesis, placement, timing repair and
legalization before fixing `B`. Use the same choice of baseline for every
revision of a design.

### Call the research agent

On your first turn, call `spawn_agent` with `task_name="algorithm_research"`.
In the `message` argument, supply the five design names, the absolute values
of `STUDY`, `WORKSPACE`, and `DATA_ROOT`, and the timing objective and
physical rules below. Use the session's model and reasoning effort for both
agents. Save the returned child ID and include this assignment in the message.

> Read the relevant timing-driven 3D physical-design literature and examine
> the five circuits' pre-route placements, constraints and timing paths.
> Propose at least ten original algorithms for deciding which cells to
> reassign. For each, identify the physical mechanism, the information it
> needs, an observable timing prediction, and its expected cost. Rank the
> ideas by implementation feasibility. For your first choice, give me
> pseudocode and the smallest native experiment that could distinguish its
> prediction from the baseline. Write the ranked ideas to
> `research/ideas.md` and return your recommendation.

While the researcher works, prepare the baselines and the interface that
applies a proposed tier assignment. Use `send_message` to give the active
researcher the paths to the baseline measurements as they become available.
Wait for its proposal with `wait_agent` before choosing the first algorithm.
The main agent owns the shared source and launches all native runs. The
research agent can develop prototypes under `research/`. Reuse the same
child with `followup_task` after each completed round.

### Realize and measure a proposal

1. Give the search algorithm the current design's netlist, unrouted
   placement, tier masters, geometry constraints, and timing observations
   available up to the current global-routing trial. Have it return instance
   names and intended destination tiers. Express decisions as functions of
   circuit data so the same code can choose moves on a new netlist.
2. Build each physical candidate `M` independently from `B`. Map moved
   combinational cells to functionally equivalent masters with compatible
   pins. Preserve logical drivers and sinks. Keep sequential cells, macros,
   I/O, fixed instances, and clock-tree objects in place. Update the affected
   tier crossings. Open3DBench represents them with hybrid bonding terminals
   (HBTs) and split nets. TaiWei represents them with signal nets and
   vertical vias.
3. Meet each die's capacity and use the design's row, site, orientation,
   displacement and vertical-interconnect rules. Include any compensating
   moves and legalization displacements in the candidate. Check connectivity
   and placement legality, then recompute parasitics and run whole-design
   static timing analysis (STA). Measure hold timing, power in W, cell area
   in square micrometers, and the native DRC violation count alongside setup.
4. Use global routing (GRT) and STA for early feedback. Fix an ordered
   shortlist of distinct legal placements before the first candidate detailed
   route (DRT). Use only the current run's early observations to choose this
shortlist. Save each shortlisted placement, its moved cells and its GRT
   checkpoint. A completed round's extracted timing informs the agents'
   *next code revision*.

Use these evaluation budgets per design and per invocation of an optimizer
revision. Charge an early attempt on dispatch, including a duplicate or a
trial that cannot be realized. The fixed baseline is a separate reference.
Use the thread count in the design's native settings. Schedule concurrent
EDA jobs within an aggregate memory budget of 128,000,000,000 bytes.

| Flow | Maximum GRT attempts for one proposed method | Maximum GRT attempts in total | Maximum distinct candidates sent to DRT |
| --- | ---: | ---: | ---: |
| Open3DBench | 8 | 32 | 8 |
| TaiWei | 4 | 16 | 8 |

Use the same SDC, libraries, RC rules, routing layers and native flow settings
for a candidate and its baseline. For fast DRT use `-droute_end_iter 1`,
`-or_seed 0`, and `-or_k 0`. On Open3DBench, run end iteration 0 and end
iteration 1 independently from the same candidate GRT checkpoint, and
extract the iteration-1 result. On TaiWei, run DRT once from each frozen
GRT checkpoint through end iteration 1. Extract parasitics with OpenRCX
and read the resulting SPEF into an independent STA run for final scoring.

### Compute gains and decide which placement to return

For each constrained endpoint `e`, use its worst setup slack `s_e` in ns
under the design's timing constraints. Count an endpoint once even if several
reported paths reach it. Use native timing at full precision for the decision.

```text
W(P) = min(0, min_e s_e(P))
T(P) = sum_e min(0, s_e(P))

delta_X(M) = X(M) - X(B)                          for X in {W, T}
g_X(M)     = 100 * delta_X(M) / abs(X(B))          when X(B) < 0
J(M)       = g_W(M) + g_T(M)                      when both are defined
```

Score legal, routed candidates with extracted timing and finite setup
measurements over a nonempty set of constrained endpoints. A candidate
qualifies when it satisfies all three setup comparisons below.

```text
W(M) >= W(B)
T(M) >= T(B)
W(M) > W(B) or T(M) > T(B)
```

Among accepted candidates, return the one with the largest `J`. For an
exact score tie, choose the first in the shortlist order fixed before DRT.
If no candidate qualifies, return `B` and its measured PPA. When a baseline
metric is zero it is already closed. Require that metric to stay at zero,
record its delta in ns, report its percentage as `N/A`, and sum only defined
gains. If both setup metrics are closed, return `B`.

For example, take a routed baseline with WNS = -0.80 ns and TNS = -100.00 ns.
Assume the placements below all pass physical evaluation.

| Candidate | WNS (ns) | TNS (ns) | WNS gain | TNS gain | Decision |
| --- | ---: | ---: | ---: | ---: | --- |
| A | -0.60 | -90.00 | +25% | +10% | Accept. Score 35, the highest eligible score here. |
| B1 | -0.80 | -75.00 | 0% | +25% | Accept. WNS holds and TNS improves. |
| C | -0.64 | -100.00 | +20% | 0% | Accept. TNS holds and WNS improves. |
| D | -0.84 | -50.00 | -5% | +50% | Reject. WNS regresses even though the gain sum is 45. |
| E | -0.80 | -100.00 | 0% | 0% | Keep the baseline if this is the best alternative. |

As a development target, also count designs with a gain **strictly greater
than 20%** in either setup metric while the other holds or improves. Include
smaller accepted improvements in the results. Track this count separately
from candidate eligibility and the summed score.

### Evolve the algorithm

Treat the fixed baselines as revision `r000`. Store their measurements in
`rounds/r000/measurements.csv`. For `r001`, implement the first proposal in
`optimizer/`. Use one implementation and one shared set of search parameters
for all five designs.
Keep the code and settings used by each round in a version-control commit or
a round-local copy. Run the round on the five baselines and put each design's
native results under `rounds/r001/open3dbench/<design>/`.

At the end of each round put one row per design, candidate and measured stage
in `rounds/<round>/measurements.csv`, including baseline rows. Include the
revision, candidate ID, physical status, WNS/TNS in ns, routed gains, power,
area, DRC, and the selected candidate or baseline. In each design directory,
write `moves.csv` with the intended and realized tier changes and
`endpoints.csv` with the baseline and candidate slack in ns, keyed by stage
and endpoint. Give the researcher the relevant timing paths and the counts
of dispatched GRT trials and detailed-routed candidates.

Call `followup_task` with the saved child ID as `target`. Fill in both
absolute directories and revision names in the `message` argument.

> Compare revision `{revision}` in `{round_dir}` with `{parent_revision}` in
> `{parent_dir}`. Read both `measurements.csv` files and inspect the moved
> cells and timing paths under the same evaluation budget.
> Which physical change explains the observed WNS and TNS responses? Where
> did your prediction hold, and which observation would change your next
> design decision? Propose a transferable code change or a different idea.
> Give me the required inputs, pseudocode, one prediction and a comparison
> that isolates the effect. Save the proposal to `{round_dir}/next.md` and
> send me its path.

Call `wait_agent` for the reply. Implement the proposed change and test it
against the previous revision on the same baselines and budgets. Return the
paired measurements to the same researcher. If an idea fails its prediction,
test the researcher's revised hypothesis or the next feasible idea. Continue
until the development target is met on the five designs or the researcher
has exhausted the proposals it can test within the routing budgets.

For each shared revision, compute the mean of the five selected per-design
scores, the separate mean WNS and TNS gains, and the number reaching the
development target. For each percentage mean, average the defined gains and
give the number of designs contributing. A baseline fallback contributes zero
improvement to the revision score. Keep the shared revision with the highest
mean score, retaining the earlier version on an exact tie. Freeze its move
generation, controller, ranking, and parameters together before evaluating
the transfer designs.

### Transfer and deliver

Apply the frozen search code to the remaining seven Open3DBench designs and
all 42 TaiWei implementations listed in `$RELEASE/designs.json`. Use the
same Open3DBench baseline command for each new design. On TaiWei, build the
baseline from the supplied RTL and SDC. This command prepares `aes`.

```bash
source ./paths.env
design=aes
"$PYTHON_BIN" -B "$RELEASE/scripts/run.py" --flow taiwei --design "$design" \
  --start rtl --baseline-only --workspace "$WORKSPACE" --data-root "$DATA_ROOT" \
  --openroad "$WORKSPACE/TaiWei/TaiWei-pin-3d/cell_reassignment/tools/openroad-cts-sinks" \
  --out "$STUDY/baselines/taiwei/$design"
```

The native TaiWei flow performs synthesis, partitioning, placement,
legalization and clock-tree synthesis. Use the resulting
`baseline/B_postcts/4_cts.odb`, `4_cts.sdc`, and split manifest as the
physical handoff before candidate GRT. Read the routed baseline's
`setup_wns_ns` and `setup_tns_ns` from `baseline/B_final/metrics.json`.
Adapt tier mapping, vertical connections, and native timing I/O to that flow.
Run each transfer design
with the frozen search code and its flow's evaluation budget.

Implement the standalone entry point `optimizer/reassign.py` and store its
shared parameters in `config/search.json`. Use this interface for development
and transfer. For the frozen TaiWei run on `aes`, the invocation should be

```bash
source ./paths.env
"$PYTHON_BIN" "$STUDY/optimizer/reassign.py" --flow taiwei --design aes \
  --workspace "$WORKSPACE" --data-root "$DATA_ROOT" \
  --baseline-dir "$STUDY/baselines/taiwei/aes/baseline" \
  --config "$STUDY/config/search.json" --out "$STUDY/transfer/taiwei/aes"
```

For a development run, use `--flow open3dbench`, the corresponding Open3DBench
baseline directory, and the round's design output directory. Return the
selected routed ODB, DEF, netlist, SDC, SPEF and PPA, including baseline and
selected WNS/TNS and their gains. The delivered optimizer makes its decisions
using native EDA feedback without runtime LLM calls.
