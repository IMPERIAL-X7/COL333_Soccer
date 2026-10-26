# D5 — Closing the foul and back-pass leaks

**Status:** decided 2026-10-26 by the assistant (the students delegated decisions while away; the criterion is
robustness for competitive evaluation).

## Evidence: where conceded goals come from (`tools/goals.py`, 36 matches vs HELIOS, 70 goals)
| Restart chain before the goal | Goals |
|---|---|
| **our foul → their free kick** | **18** (26 %) |
| their throw-in | 6 + 3 + 2 |
| our kick-off after a goal (immediate counter) | 6 |
| **our back-pass → their indirect free kick** | **4** |
| other | rest |

48 of the 70 goals followed our last touch in our own third.

## Finding 1: fouls come from tackling from behind (`runlogs/tackle_study.py`)
We joined 104 traced tackles with the replay geometry at that cycle. "Behind" = the angle between the
ball carrier's body direction and the direction from the carrier to the tackler.

| Tackler relative to the carrier | Tackles | Fouls |
|---|---|---|
| in front or to the side (0–90°) | 20 | **0** |
| behind-diagonal (90–135°) | 12 | 2 |
| behind (135–180°) | 72 | **17** (24 %) |

`tackle_probability` (0.91 vs 0.90 median) and tackle direction did not separate fouls from clean tackles.
A foul costs about 0.5 goals against HELIOS (18 goals from ~36 fouls), more than a won ball is worth.

**Decision:** tackle only when `tackle_probability ≥ 0.8` **and** the tackler is less than 90° off the carrier's
facing (front or side). Otherwise, intercept or keep the block or marking position.

## Finding 2: back-passes
Our goalie is excluded as a receiver, but the race model treated "our goalie gets to the ball in our box" as
neutral. The framework goalie then catches it, which is a back-pass and gives them an indirect free kick in our box
(4 of 4 led to goals).

**Decision:** in `eval_kicks`, our goalie is a hazard inside our penalty area. If it would reach the ball first,
the kick's value is `BACKPASS = −0.8 × GOAL`.
