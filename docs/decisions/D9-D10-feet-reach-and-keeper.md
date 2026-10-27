# D9 — Tackle reach on a ball at our feet (tried, switched off)
# D10 — Keeper reaction delay in the shot race

**Status:** 2026-10-27. Both reverted: D9 is off (`FEET_REACH = "none"`) and D10 is off (`GK_DELAY = 0`).
The final code behaves exactly like the D7 build, which won the final benchmark below.

## D9: tackle reach
**Why it was tried:** against our `press` variant, dense lost 30 % of its dribbles, and the median interception came
4.3 m from the kick. Our race assumed an opponent must reach the ball (1.085 m), but a ball at a player's feet can
be **tackled from up to 2 m** (`tackle_dist`).
**Change:** opponents get tackle reach on dribble paths, during kick wind-ups, and when holding.

| Test | Without | With |
|---|---|---|
| dense vs press (8 matches) | 1-5-2, 4–7 | **1-6-1, 5–5** |
| dense vs HELIOS (12, clean machine) | 0-4-8, 3–21 (−1.50) | 0-0-12, 0–26 (−2.17) |
| dense vs HELIOS (12, repeat; reach "none" vs "dribble only") | 0-1-11, 1–27 (−2.17) | 0-2-10, 1–33 (−2.67) |

**Lesson about noise:** the "without" setting scored −1.50 once and −2.17 in a repeat; same logic, 12 matches each.
Differences under about 0.7 goals per match vs HELIOS are not measurable with 12 matches. Tackle reach showed no
gain against HELIOS, so it's **off**; the switch stays in the code.

## D10: the keeper reacts late
**Evidence (72 matches, 165 HELIOS goals against our built-in keeper, which is the same keeper every team has):**
- HELIOS scores from 8.5–18 m (median 13 m), with hard shots (≈2.7 m/cycle), while our keeper is ≈5.6 m off his line.
- **HELIOS's on-target hard shots convert at 87 % (5–10 m), 91 % (10–15 m), 88 % (15–20 m) and 81 % (20–25 m).**
- Our shot model gave every shot we could take a goal probability of **median 0.00** (90th percentile 0.11), because it
  assumes an instant, perfect keeper. So we shot 3 times in 12 matches.

**Change:** in the shot race only, the keeper's reach time gets `GK_DELAY` extra cycles (field defenders still block
normally, and passes still race the keeper normally). The A/B compares `GK_DELAY` 5 vs 3 on dense, 12 matches each;
the analyser now scores a shot's calibration as goal / no goal.

## D10 result: reverted
The key correction: the 165 goals above were HELIOS shooting at **our** (framework) keeper. HELIOS itself plays with
its **own** HELIOS keeper, which does not react late. A keeper delay therefore made us shoot into saves against HELIOS:
| dense vs HELIOS, 12 matches | GF | GA |
|---|---|---|
| `GK_DELAY` 5 | 0 | 28 |
| `GK_DELAY` 3 | 2 | 31 |

## Final selection benchmark (2026-10-27 03:25, clean machine, 3 at a time)
| Candidate | vs HELIOS (16) | GF–GA | GD/match | vs frozen press (8) |
|---|---|---|---|---|
| **balanced, D7 build** (no tackle reach, no keeper delay) | **1-3-12** | **10–30** | **−1.25** | **3-3-2, 9–8** |
| balanced, with `GK_DELAY` 3 | 0-1-15 | 2–36 | −2.12 | 2-3-3, 4–4 |
| dense, with `GK_DELAY` 3 | 0-0-16 | 2–38 | −2.25 | 2-3-3, 5–6 |

A diff of the builds showed that the keeper delay was the only behavioural difference left (tackle reach was already
off). **Decision: `GK_DELAY = 0`.** The submissions are rebuilt on it and confirmed in a 16-match run.
