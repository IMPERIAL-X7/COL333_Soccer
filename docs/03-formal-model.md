# 03 — Formal Model and Agent v1

The implementation is `src/student/agent.py`, class `Agent1`. This file describes what the code does.

## State
Full state, exact: ball position b and velocity v_b; for each of the 10 players, position, velocity
and body angle. For the hot loops each player becomes a `Mover` of floats. Its **inertia point**
`pos + vel / (1 − player_decay)` is where it would drift to without dashing.

## Physics, read from `server_params` (`Physics`)
- Ball: `x(t+1) = x(t) + v(t)`, `v(t+1) = 0.94·v(t)`, speed ≤ 3.0. A kick at full power travels at most 50 m.
- Player: the **dash table** is the distance covered after n full-power dashes from rest
  (0.6, 1.44, 2.38, … then about 1.0 m/cycle). Turning costs 0, 1 or 2 cycles; the turn rate is
  `max_moment / (1 + inertia_moment · speed)`, so a running player turns only ~30° per cycle.
- Control radius: the kickable area (1.085 m). For their goalie inside its penalty box, the catchable area.
- One-touch kick speed: the float version of `calc_max_velocity`, used to decide between 1 touch and
  a 3-touch wind-up (delay = 2 cycles, during which the ball sits at our feet and can be tackled).

## Reach-time race (the chance node)
For a kick (speed, angle, delay) we roll the ball trajectory forward cycle by cycle (`Model.trajectory`)
until it stops, leaves the pitch, or crosses the goal line. For each side we find the **first cycle**
at which any player of that side can be within its control radius of the ball (`first_reach`).
Opponents get the optimistic version (at most 1 turn), so the model is adversarial: each opponent
takes its best interception path.

    margin = t_opp − t_us        p(success) = σ((margin − 0.5) / 1.0)

The sigmoid absorbs kick noise (`kick_rand = 0.1`) and model error.

Outcomes of a kick:
| Event | Value |
|---|---|
| The ball crosses the goal mouth before anyone touches it | `p·GOAL + (1 − p)·V_turn(save point)`, with p from the race against their goalie and defenders |
| The ball goes out first | `V_turn(out point)` (their throw-in or goal kick) |
| Otherwise | `p·V_own(our receive point) + (1 − p)·V_turn(their intercept point)` |

## Evaluation V(s), provisional and to be fixed at D2
- `V_own(x, y) = 0.35·progress + 0.65·threat_to_them + 0.15·space`
- `V_turn(x, y) = −(0.25·(1 − progress) + 0.75·threat_to_us)`
- `progress = (x + 52.5) / 105`
- `threat = exp(−max(0, d_goal − 8) / 12)`
- `space` = min(opponent reach cycles, 10) / 10
- `GOAL = 2.0`

## Max node: our candidate actions (`candidates`, `on_ball`)
| Action | Sampling | Count |
|---|---|---|
| Shot | 5 points across the goal mouth × {one touch, wind-up}, if within 35 m | ≤ 10 |
| Pass | each legal receiver (not the goalie, not offside) × {its position + `points_around(r = 3.5, n = 6)`} × {fast, soft} | ≤ 42 |
| Long ball | 5 angles in the forward ±40° cone at full speed | 5 |
| Dribble | 5 m in 5 directions (goal direction ±60°); success from a race at 4 path points | 5 |
| Hold | p(keep) from the nearest opponent's reach time; small time penalty | 1 |

We take the argmax of the expected value. The loop is anytime: it stops when the decision's CPU allowance is spent.

## Budget (`allowance_ms`)
`allowance = share × remaining_ms / cycles_left`, capped at `decision_remaining_ms − 250`.
On-ball share = 6, because on-ball decisions are rare and matter most.

## Off the ball (provisional, to be fixed at D3)
1. Tackle if an opponent is on the ball and `tackle_probability ≥ 0.8` (never `foul=True`).
2. **Chaser**: every process computes every field player's interception time with the same race code,
   from the same full state. The minimum wins, with ties broken by uniform number. So exactly one player chases.
3. Attacking (we're on the ball, or we reach it first): pick a support spot around the formation
   home that maximizes `V_own(spot) × lane-openness − crowding − travel`, staying onside.
4. Defending: the player nearest the ball-goal line blocks it; the others mark the most dangerous
   opponents goal-side (greedy, in uniform-number order).

## v1 results
| Opponent | Starter | v1 |
|---|---|---|
| Passive `Agent2` (1 match) | 1–0 | **9–0** |
| HELIOS `full` (3 matches) | 0–22 | **1–7** |

v1 used 4 % of its CPU budget, so there is a lot left for deeper search. Against HELIOS the decision mix was
defend 40 %, support 35 %, chase 22 %, on-ball under 4 %. We had **5 fouls** across 3 matches (all from tackles).

## v2 (current `Agent1`)
- The race and the evaluation are **vectorized with numpy**: one (kicks × cycles × players) reach grid per decision. All
  ~50 candidates are evaluated in a single batch, at about 5–6 % of the CPU budget, and no decision took over 20 ms.
- Evaluation = the D2 feature set. Defence = mid-block. Tackling = `tackle_probability ≥ 0.8`, direction clamped to ±90° (D3).
- Against HELIOS (15 matches): **GF 3, GA 35 (2.3 per match), 1 win**. The Starter conceded 7.3 per match.
- Main weakness: **attack**. We score about 0.2 goals per match, and on-ball decisions are under 4 % of all decisions.
