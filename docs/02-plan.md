# 02 — Execution Plan

Timeline: today Mon 26 Oct → Phase 1 due **Thu 29 Oct 17:00**. About 3 working days.
Each chunk ends with a **decision gate** (D#). Decisions are logged in `docs/decisions/`.

## Chunk 0 — Environment and baseline (Mon)
- Bring the starter into this repo, set up a venv on Python 3.12 (README needs ≥ 3.11),
  download the binaries, run `generate.sh` and `a3.py doctor`.
- Baselines: starter vs `Agent2` (passive), starter vs `full` (HELIOS). Record goals and cards.
- A small batch runner (outside `agent.py`) for N matches and a goals/cards summary.
- **D0**: repo layout, solo or pair.

## Chunk 1 — Formal model (Mon/Tue)
- **State** `s`: ball position and velocity, 10 players' positions and velocities, stamina. Exact (full state).
- **Our macro-actions (on ball)**: shoot(target ∈ sampled goal-mouth points), pass(receiver,
  point ∈ `points_around(teammate)`), dribble(dir ∈ k angles), hold, clear.
- **Opponent model**: a reach-time race. For a kick with a given speed, compute the earliest cycle at which
  each opponent and each teammate can reach the ball along its path (cheap pure-Python kinematics).
- **Transition**: the outcome is a probability that we keep possession, and the ball's new position.
- **D1**: search formulation (expectimax vs minimax vs MCTS), depth, and branching sizes.

## Chunk 2 — Evaluation function (Tue)
- V(s) = w1·shot-quality(s) + w2·ball-progress + w3·safety (opponent pressure) + w4·support options − danger near our goal.
- Weights tuned by self-play batches. Keep it a small number of interpretable features (for the report).
- **D2**: feature list and initial weights.

## Chunk 3 — On-ball search (Tue)
- Generate candidates → score each by an expectimax over {success, interception} → 2-ply lookahead
  from the receiver's position (what can they do next?) when the budget allows.
- Anytime and iterative deepening, governed by the budget manager (Chunk 5).
- Always end with a fallback: `hold` or `clear`.

## Chunk 4 — Off-ball coordination (Tue/Wed)
- Deterministic role assignment that every player computes identically:
  - **Chaser**: the minimum intercept reach-steps, tie-broken by uniform number. Exactly one player chases.
  - **When we have possession**: the others choose support spots from `points_around(home)` that maximize
    pass value to them (onside, open lane).
  - **When they have possession**: mark or block by greedy assignment of our players to dangerous opponents
    and passing lanes. Tackle only when `tackle_probability` is high and `foul=False`.
- Stamina-aware dash power.
- **D3**: defensive shape (press high vs drop deep), and how aggressive tackling is.

## Chunk 5 — Budget manager (Wed, in parallel)
- Per decision: `allow = clamp(remaining_ms / remaining_cycles · k, floor, cap)`, with an extra
  `decision_remaining_ms` guard. On-ball decisions get a larger share (rare and important).
  Off-ball stays cheap.
- Watch for any cut-offs in the `a3.py why --slow` output. Target zero.

## Chunk 6 — Test and tune (Wed)
- Batches vs `Agent2`, the starter, `full`, and our own older versions (keep classes `AgentV1`, `AgentV2` …).
- Metrics: goal difference, shots, possession, cards and fouls, cut-offs, CPU used.

## Chunk 7 — Submission hardening (Thu morning)
- Lint for forbidden imports, bare `except`, and non-interface access. Test with `SANDBOX=1`, `POLICY=raise`.
- Run with a simulated slower machine (lower `a3::budget_match_s` via a temporary conf copy) to prove
  the agent adapts to the budget.
- Write `report.txt` (line 1: names + entry numbers).
- Submit by Thursday noon, leaving a buffer.

## Phase 2 (early Nov)
- Read the fixed-evaluation results and fix the failure modes. Tune against a wider variety of opponents.
