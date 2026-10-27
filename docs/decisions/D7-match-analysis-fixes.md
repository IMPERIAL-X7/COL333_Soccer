# D7 — Fixes from match analysis (tackle direction, calibrated race margin)

**Status:** in progress 2026-10-26. The students asked for a heavy improvement of the bot (especially `dense`) from
replay evidence: players not engaging, getting tackled, passes that don't reach teammates.

## Tool: `tools/analyze.py`
It joins the replays with our decision traces. It reports what each on-ball choice led to (a teammate or an opponent
touches the ball next, or play stops), how we're dispossessed, what preceded each goal against, how far possessions
get, per-player idleness, distance to the ball in each phase (with the opponent as a benchmark), and the
**calibration** of the race model: the predicted success p of each chosen action against what happened.

## Findings: dense vs HELIOS, 9 matches each
| Measure | Before | After race-aimed tackles |
|---|---|---|
| tackles: next touch ours / theirs | 8 % / 85 % | **25 % / 62 %** |
| dribbles lost to an opponent | 18 % (lost at median x = −20.5) | 11 % (median x ≈ 0) |
| dispossessed per match | 1.2 | 0.7 |
| result | 0-0-9, GF 0, GA 28 | **1-0-8**, GF 2, GA 22 |

"Not engaging" did **not** show up as distance: we are closer to the ball than HELIOS in both phases, and our players
stand idle (20 m+ from the ball, not moving) 4–10 % of the time against HELIOS's 4–15 %.

**Calibration** (after the tackle fix): passes predicted ≥ 95 % succeeded 89 % of the time, and those predicted 80–95 %
succeeded 75 %. Long balls predicted ≥ 95 % succeeded only **77 %**. The error grows with flight time.

## Changes
1. **Tackle direction from the race model** (`tackle_direction`): 13 directions within ±90° of the body, ball speed
   `max_tackle_power × tackle_power_rate × (1 − |rel|/180)`, scored with `eval_kicks` like any kick; the tackler counts as
   a receiver. Before, tackles always pushed toward their goal, which mostly handed the ball to their players.
2. **Flight-time margin** (`M_T = 0.1`): `p = σ((t_opp − t_us − M0 − M_T·t) / S)`, where t is the ball's flight time, so a
   30-cycle long ball must win its race by 3 extra cycles. The same applies to shots.
3. Every on-ball note now carries the chosen option's `p`, so calibration can be re-measured after each change.

## Result with the flight-time margin (6 valid matches each vs HELIOS; 3 per batch were voided by machine overload)
| | W-D-L | GF | GA | GD per match | reach final third |
|---|---|---|---|---|---|
| dense, original (`sub_dense_vs_full`, 9) | 0-0-9 | 0 | 28 | −3.11 | 36 % |
| dense + race-aimed tackles (`d7_dense_vs_full`, 9) | 1-0-8 | 2 | 22 | −2.22 | 29 % |
| **dense + tackles + flight-time margin** (`d7b`, 6) | 0-2-4 | 1 | 10 | **−1.50** | **42 %** |
| balanced + both (`d7b`, 6) | 0-0-6 | 0 | 14 | −2.33 | 42 % |

Calibration afterwards: passes predicted ≥ 95 % succeed 90–91 % (was 89 %); dense's long balls predicted ≥ 95 % are still 76 %.
Kept: both changes. Next: dynamic support (D8), tested as an A/B on the same code.
