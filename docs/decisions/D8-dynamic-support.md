# D8 — Dynamic (ball-relative) support: tried, rejected

**Status:** rejected 2026-10-26 by A/B. The code stays behind `SUPPORT = "dynamic"` (default `"home"`).

## Idea
In attack, every process scores the same ball-relative spots: passing angles 10 m and 18 m from where we'll have the
ball, plus runs onto their last line in four channels. The spots are assigned greedily to the supporters, so the
choices agree without communication. The supporter deepest in our half stays home as the safety against counters.
The goal was to raise how often we reach their final third (29–42 %) and to give dense more forward options.

## A/B (dense sampling, same code, 8 matches each vs HELIOS, 2 at a time)
| Support | W-D-L | GF | GA | reach final third | dribbles lost | passes to a teammate |
|---|---|---|---|---|---|---|
| **home (ring round the formation slot)** | 0-0-8 | 1 | **20** | 31 % | 13 % | 85 % |
| dynamic | 0-0-8 | 2 | 24 | 33 % | 17 % | 87 % |

No gain in territory, more dribbles lost, and more goals against. The formation's slots already give a reasonable
shape against HELIOS; the ball-relative spots pulled supporters toward the ball and made the carrier's options more
crowded. **Kept: `home`.**
