# 00 — Assignment Brief (COL333 A3: Game Playing AI)

Source: the course Notion page "Assignment III: Game Playing AI" and the starter repo
`TheAbry/COL333-Assignment-3-py2d-fork` (commit `b48f4c2`). Read on 2026-10-26.

## The task
- 5-a-side RoboCup 2D football (rcssserver 19, full state, synchronous mode).
- We control **4 field players**; the goalie is automatic. The opponent is another AI.
- We implement `on_ball(agent)` (we have the ball) and `off_ball(agent)` (we don't) in
  `src/student/agent.py`, class **`Agent1`**.
- We're only called in **PlayOn**. Kick-offs, free kicks, corners, throw-ins and goal kicks
  are handled automatically.

## Deliverables
| File | Content |
|---|---|
| `agent.py` | The only code file. `Agent1` = final submission. Other classes are allowed for experiments. |
| `report.txt` | ≤ 2 pages (11 pt Arial equivalent). **Line 1: names + entry numbers.** Core ideas of the algorithm. |

Submitted on Gradescope. Don't modify any other repo file (it would be ignored, and the brief warns of a deduction).

## Deadlines (2026)
| Event | When |
|---|---|
| Phase 1 (fixed evaluation vs TA agents) | **Thu 29 Oct, 5:00 pm** |
| Silent period: Piazza won't answer basic questions | from **Wed 28 Oct** |
| Phase 1 late window | +2 days, −10 %/day |
| Phase 2 (tournament) | early Nov, TBA, **no late days** |

## Grading
- **Fixed (≈70 %)**: k head-to-head matches vs each TA agent. One TA agent is provided: `--right full` (HELIOS).
- **Tournament (≈30 %)**: group round-robin (3/1/0 points), then a 32-team knockout. Every match is best-of-3.
- Tiebreakers, in order: goal difference → goals scored → fewest yellow cards (direct red = 2.5) → fewest fouls → random.
- Weight: about 9 % of the course.

## Hard constraints
- **Time**: about 1500 decisions per match. **75 s of CPU per player per match**, about 50 ms per decision
  on average. Import time, module-level code and `__init__` count against it.
  - Wall-clock cap of 1 s per decision. Cut off 5 times → that player is benched.
  - A single decision over 1.5 s (a blocking C call) → that player is disconnected.
  - The grading machine differs from ours: **adapt to `agent.budget`, never hardcode loop counts.**
- **Libraries**: "standard Python" plus what the starter environment provides. **scipy is banned**, even though it is installed.
- **API**: only what `src/student/interface.py` exposes (`Action.*`, `Tools.*`, `note`, pyrusgeom geometry).
  Anything else is rejected at runtime or by manual review.
- **Method**: must be built on course material (adversarial search / minimax / expectimax / MCTS-style
  variants, heuristic evaluation). Approaches with a "fundamentally different mathematical underpinning"
  (e.g. RL or neural nets) are excluded. Purely hardcoded rule systems are discouraged: "develop a formal
  model, then solve it efficiently."
- **Integrity**: original code; plagiarism detection is used. The brief asks students not to offload
  thinking to GenAI tools, and says the learning may be examined in other course components.

## The action space (interface.py)
On ball: `kick(target, arrive_in, accept_late)`, `kick_one_step(target)`, `dribble(target)`, `hold`,
`clear`, `advance_ball`, `stop_ball`.
Off ball: `go_to_point(target, max_dash_power, distance_threshold, dodge)`, `intercept`,
`tackle(direction, foul)`.
Either: `turn_to_point`, `turn_to_angle`, `turn_to_ball`.
The **first** body action emitted counts. Positioning helpers: `Tools.home_position`, `Tools.points_around`.
