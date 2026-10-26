# D0 — Repo layout, team, workflow

**Status:** decided 2026-10-26

## Decision
- **Layout:** the starter (commit `b48f4c2`) is imported into this repo. Left out: `.github/workflows`
  (it pushes the README to CLSFramework) and the starter README (moved to `docs/starter-README.md`).
  Binaries, the venv, generated stubs and logs are gitignored.
- **Team:** pair. Names and entry numbers go on line 1 of `report.txt`. Partner details: TBD.
- **Workflow:** at each gate the AI assistant lays out options and trade-offs, the students decide,
  and the assistant implements and explains. Every design choice is recorded here so both partners can
  explain it.

## Environment
- `.venv` = **Python 3.11.17** (installed with `uv`), matching what `a3.py doctor` expects (the grader's version).
  `doctor` reports *all good*.
- rcssserver 19.0.0 and soccer-simulation-proxy 1.1.3 AppImages, extracted (no FUSE needed).

## Baselines (5-a-side, 2 × 75 s halves)
| Match | Result | CPU used |
|---|---|---|
| Starter vs `full` (HELIOS, the provided TA agent) | 0–5 | ~1 % of 75 s |
| Starter vs `Agent2` (passive) | 1–0 | ~0 % |

The starter uses almost none of its budget, so there's a lot of thinking time available.

## Libraries and API (decided 2026-10-26)
- **numpy: allowed.** Use it only where it vectorizes a real hot loop, and keep each call short (the watchdog can't interrupt C code).
- **`agent.memory`: allowed.** It's documented in interface.py's HELPERS → Framework section. Use it as an attribute bag; never touch `dash_distance_tables`.
- scipy stays banned (explicitly blocked by the sandbox and by the brief).

## Tooling
- `tools/batch.py`: runs N matches in parallel (separate server ports), parses the replay for the tiebreak stats
  (yellow/red cards from the player-state flags, fouls/offsides/back-passes from playmodes), and appends to `runlogs/batch/<tag>.csv`.
- A 3-match smoke batch, Starter vs HELIOS: **0–22** in total (0–6, 0–8, 0–8); HELIOS committed 2 fouls and got 1 yellow.
