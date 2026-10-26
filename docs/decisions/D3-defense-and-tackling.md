# D3 — Defensive shape and tackling

**Status:** revised 2026-10-26 after the A/B below.
- **Shape: mid-block** (`DEFENSE = "midblock"`). The press is kept as variant `Agent1Press`.
- **Tackling: `tackle_probability ≥ 0.8` only**, with no foul gate (it was uninformative and blocked every tackle).

The original choice was high press with strict, foul-gated tackling.

## Options considered
- Shape: mid-block (v1), **high press** (chosen), deep compact
- Tackling: **strict + foul-gated** (chosen), aggressive (≥ 0.6), never

## Implementation
- **High press (`press_spot`)**: the chaser intercepts; the 2nd-fastest player covers 2.5 m goal-side of where
  the opponent will win the ball; the rest cut the lanes to the most dangerous receivers (60 % of the way from
  the ball), or mark goal-side when the ball is in our third. Greedy in uniform-number order, over shared state.
- **Mid-block (`midblock_spot`, variant `Agent1Mid`)**: one player blocks the ball-goal line, the rest mark goal-side.
- **Tackle**: if an opponent is on the ball and `tackle_probability ≥ 0.8`. Direction: toward their goal,
  clamped to ±90° of our body (a tackle at ±180° moves the ball 0 %; v1 often tackled at ±160–180°).
  Never `foul=True`.

## Finding: `foul_probability` is not a foul-risk signal
Across 35 tackles, `wm.self.foul_probability` was 0.93–1.00 on **every** tackle, fouled or not. It appears to be the
success chance of a *deliberate* foul tackle. A gate of "foul_probability ≤ 0.5" therefore **blocked every tackle**:
in effect, the chosen option became "never tackle".

## Evidence (vs HELIOS, 6 matches each)
| Variant | W-D-L | GF | GA | Our fouls |
|---|---|---|---|---|
| High press, gated (= no tackles) | 0-0-6 | 1 | 24 | 0 |
| Mid-block, gated (= no tackles) | 0-0-6 | 1 | 19 | 0 |
| Mid-block, **tackle_p ≥ 0.8 only** | **1-0-5** | 2 | **13** | 3 (9 % of 35 tackles) |
| *v1: mid-block, old tackle direction (3 matches)* | 0-0-3 | 1 | 7 | 5 (17 % of 30 tackles) |
