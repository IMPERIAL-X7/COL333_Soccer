# D1 — Search formulation

**Status:** decided 2026-10-26 (details refined in Chunk 1)

## Context
Per decision we have about 50 ms of CPU on average, in pure Python. The state is fully observable, except
for kick noise (`kick_rand = 0.1`). The opponent's joint action space (5 players × continuous moves) is far
too large to enumerate.

## Options considered
1. **Expectimax + reach-time race model** (chosen)
2. Minimax / alpha-beta with explicit opponent moves: the branching factor explodes, and it needs an
   arbitrary opponent move set.
3. MCTS / UCT with a forward model: pure-Python rollouts are too expensive for the budget, and the
   estimates are noisy.

## Decision
A depth-limited **expectimax** over our macro-actions:
- **Max node (us):** candidate actions: shots at sampled goal points, passes to `points_around(teammate)`,
  dribbles in k directions, hold, clear.
- **Chance node (environment + opponent):** the probability that the action succeeds. Computed by a
  **race model**: for the ball's trajectory, compare the earliest cycle each opponent (and the goalie, for
  shots) can reach it against the earliest cycle our receiver can, plus a noise margin. The opponent is
  modelled as *adversarial but reactive*: every opponent takes its best interception path (a worst-case
  ingredient inside the expectation).
- **Leaf:** the heuristic evaluation V(s') of the resulting state (D2), or −V for a turnover at that spot.
- **Depth 2 when the budget allows:** after a successful pass, run the receiver's best action (a second
  max layer) from the predicted reception point.
- **Anytime:** candidates are ordered by a cheap prior. Deepening stops on the budget manager's per-decision
  allowance.

## Why
It follows course material (expectimax, depth-limited search, heuristic evaluation). It's cheap enough
for the budget. Kick noise and interception make outcomes stochastic, which is exactly what expectimax
models. The worst-case race also captures the adversarial part without enumerating opponent moves.
