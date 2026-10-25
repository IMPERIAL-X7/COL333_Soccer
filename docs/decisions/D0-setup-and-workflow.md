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
- Python 3.12.3 venv (`.venv`). `a3.py doctor` expects **3.11** (the grader's version). Pure-Python agent code
  is unaffected, but timings may differ slightly. A 3.11 env is planned before final timing checks.
- rcssserver 19.0.0 and soccer-simulation-proxy 1.1.3 AppImages, extracted (no FUSE needed).

## Baselines (5-a-side, 2 × 75 s halves)
| Match | Result | CPU used |
|---|---|---|
| Starter vs `full` (HELIOS, the provided TA agent) | 0–5 | ~1 % of 75 s |
| Starter vs `Agent2` (passive) | 1–0 | ~0 % |

The starter uses almost none of its budget, so there's a lot of thinking time available.
