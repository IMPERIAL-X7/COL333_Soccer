# D2 — Evaluation features

**Status:** decided 2026-10-26 ("add more features"), **confirmed by a 9-match A/B**. Weights are still provisional.

## Options considered
1. A depth-2 shot lookahead in place of the hand-made threat term
2. Tune the v1 weights only
3. **Add more features** (chosen)

## Decision
`V_own(x, y)` (all features vectorized with numpy over candidate points):
| Feature | Definition | Weight |
|---|---|---|
| progress | (x + 52.5) / 105 | 0.30 |
| threat | exp(−max(0, d_goal − 8) / 12) | 0.30 |
| shot openness | threat / (1 + #opponents inside the triangle (point, both posts)) | 0.30 |
| space | min(opponent reach cycles, 10) / 10 | 0.12 |
| depth | σ((x − their_defense_line_x) / 2): behind their last line | 0.10 |
| options | #teammates 4–30 m away with an open lane, ÷ 3, capped at 1 | 0.10 |

`V_turn` is unchanged: −(0.25·(1 − progress) + 0.75·threat_to_us).

## Evidence so far (vs HELIOS, 6 matches each, mid-block defence, foul gate on)
| Features | GF | GA |
|---|---|---|
| v1 (progress, threat, space) | 1 | 16 |
| D2 set | 1 | 19 |

The difference (0.5 goals per match) is within noise for 6 matches. Weight tuning is pending.

## Bigger A/B (decided at the D2/D3 review: mid-block, tackle_p ≥ 0.8, 9 matches each vs HELIOS)
| Features | W-D-L | GF | GA | GA per match | Our fouls |
|---|---|---|---|---|---|
| **D2 set** (`Agent1`) | 0-0-9 | 1 | **22** | **2.4** | 10 |
| v1 (`Agent1F1`) | 0-0-9 | 1 | 28 | 3.1 | 17 |

The D2 set is kept. The 6-match result had the order reversed, so don't trust samples under ~9 matches.
