# COL333 A3 — Soccer Agent

Working repo for COL333 Assignment III (game-playing AI, 5-a-side RoboCup 2D).
The submission is `src/student/agent.py` (class `Agent1`) and `report.txt`.

## Design docs
- [docs/00-assignment-brief.md](docs/00-assignment-brief.md): rules, deliverables, deadlines, constraints
- [docs/01-traps-and-gotchas.md](docs/01-traps-and-gotchas.md): doc/code mismatches and things that lose marks
- [docs/02-plan.md](docs/02-plan.md): the chunked execution plan with decision gates
- [docs/03-formal-model.md](docs/03-formal-model.md): the state, the race model, the evaluation and agent v1 results
- [docs/decisions/](docs/decisions/): one file per design decision (what we chose, the alternatives, why)

## Tools
- `tools/batch.py`: run N matches in parallel and summarise W-D-L, goals, cards, fouls, CPU and cut-offs.
  Example: `.venv/bin/python tools/batch.py --left :Agent1 --right full -n 6 -j 3`
