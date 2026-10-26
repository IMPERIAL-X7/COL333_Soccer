# D6 — Submission variants

**Status:** built 2026-10-26 at the students' request: several complete submissions, so that the best one can be
chosen on a friend's checker as well as on our own tests.

## How they're built
`src/student/agent.py` is the single source. `Agent1` has a marked `VARIANT CONFIG` block holding every sampling
parameter. `tools/make_submissions.py` writes `submissions/<variant>/agent.py` for each variant: that config block,
with the DEV ONLY classes (A/B variants, `Baseline`, `Agent2`) stripped, so **`Agent1` is the only agent class in
each file**. Every output is linted (`tools/lint_submission.py`) and compiled. All variants share the same model,
race, evaluation, depth-2 search, mid-block defence (except `press`) and tackle rules (D5).

`Agent1.params(m)` returns the sampling parameters for a state. For `adaptive` it overrides them by the ball's third.
This also applies inside ply 2, where the child state's ball position picks the zone. The race margin `M0` is set
per decision at the root.

## The variants
| Variant | Idea | Shots | Passes per receiver | Long balls | Dribbles | Depth-2 |
|---|---|---|---|---|---|---|
| `balanced` | the reference | 5 targets | position + ring (3.5 m × 6) × {fast, soft} = 14 | 5 | 5 angles × 5 m | best 8 |
| `dense` | many parameters per action | 9 | position + rings 3 m × 8 and 6 m × 8, × {fast, medium, soft} = 51 | 9 | 9 angles × {3, 6} m | best 12 |
| `sparse` | only the single best parameter | 1 (widest gap from their keeper) | position, fast = 1 | 1 (straight) | 1 (at goal) | every pass (≤ 20) |
| `adaptive` | parameters by ball zone | own third: none · final: 9 within 38 m | own: fast only, M0 = 1.5 · final: rings 2.5 m × 8 + 5 m × 6, M0 = 0 | own: 5 wide · final: none | own: 3 × 4 m · final: 7 × {3, 5} m | final: 12 |
| `press` | balanced + D3 high press | as balanced | as balanced | as balanced | as balanced | best 8 |

## Results
See `submissions/README.md` (9 matches vs HELIOS and 6 vs the starter per variant).
