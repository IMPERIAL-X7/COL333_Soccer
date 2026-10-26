# D4 — Spending the CPU: depth-2 search, then tuning

**Status:** decided 2026-10-26. The students chose option 1 (depth-2) followed by option 4 (tuning). Individual tuning
calls were made by the assistant while the students were away; the criterion was robust goal difference.

## Depth-2 expectimax (`on_ball`, `Model.child`, `best_followup`)
- Ply 1: every candidate kick (about 50) is evaluated in one numpy batch, as before.
- Ply 2: the top `DEPTH2_K = 8` passes by ply-1 value are expanded best-first, within the CPU allowance
  (`ON_BALL_SHARE = 6` × the fair per-cycle share). The **child state** puts the receiver on the ball at the
  predicted reception point, `t` cycles later. Every opponent has spent those cycles closing on that point
  (up to 0.8 × max speed × t, stopping 2 m short): the adversary's best case.
- The receiver's max node = best of {every kick (with 1 extra cycle to control the ball), 5 dribbles, keep it}.
  `V2 = GAMMA · max(...)`, and the pass's value becomes `p · V2 + (1 − p) · V_turn`.
- **Hold is a ply too**: the child is the same spot one cycle later, with the opponents a cycle closer. Before this,
  hold used a static value, which looked artificially good next to discounted passes: hold made up 60 % of on-ball
  decisions and there were 0 shots.

| vs HELIOS, 9 matches each | GF | GA | GD per match | On-ball mix |
|---|---|---|---|---|
| depth-1 (`ab9_d2`) | 1 | 22 | −2.33 | — |
| depth-2, static hold (`ab9_depth2`) | 1 | 14 | −1.44 | hold 60 %, dribble 25 %, pass 12 % |
| depth-2 + hold ply (`ab9_depth2hold` + `tune_base`, 18) | 5 | 35 | −1.67 | dribble 40 %, hold 37 %, pass 20 % |

CPU: about 20–35 % of the match budget. The slowest decision was about 115 ms (cap: 1000 ms).

## Tuning (`tools/tune.py`: subclass overrides, 9-match batches vs HELIOS)
One batch has a standard error of about ±0.45 GD per match, so only large effects count.
| Change (from the defaults) | GD per match | Verdict |
|---|---|---|
| defaults (M0 0.5, GOAL 2, GAMMA 0.9, W_PROG 0.3) | **−1.67** (18) | kept |
| M0 = 1.5 (more cautious passes) | −2.11 | worse |
| M0 = −0.5 (bolder passes) | −2.33 | worse |
| GOAL = 4.0 | −2.39 (18) | worse overall, despite more goals in the first 9 |
| GOAL = 4.0, W_PROG = 0.5 | −2.00 | worse |
| GOAL = 4.0, GAMMA = 0.97 | −3.33 | much worse (it over-trusts multi-step plans) |
| GOAL = 4.0, GAMMA = 0.8 | −2.50 (6) | worse |

Against the starter (`Baseline`), 6 matches: defaults **6-0-0, 19–2**; GOAL = 4: 6-0-0, 16–1.

**Decision:** keep the defaults. The tuning confirmed the hand-set values were already near a local optimum. The
next gains came from structural fixes (D5), not from weights.
