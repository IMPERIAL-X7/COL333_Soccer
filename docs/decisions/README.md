# Decision Log

One file per decision: `D<n>-<slug>.md`, containing **Context → Options → Decision → Why → Consequences**.

| ID | Topic | Status |
|---|---|---|
| D0 | [Repo layout, team, workflow](D0-setup-and-workflow.md) | decided |
| D1 | [Search formulation: expectimax + race model](D1-search-formulation.md) | decided |
| D2 | [Evaluation features](D2-evaluation-features.md) | decided and confirmed by A/B; weights provisional |
| D3 | [Defensive shape and tackling](D3-defense-and-tackling.md) | revised: mid-block, tackle_p ≥ 0.8 |
| D4 | [Depth-2 search and tuning](D4-depth2-and-tuning.md) | decided: depth-2 with a hold ply; tuned defaults kept |
| D5 | [Foul and back-pass leaks](D5-foul-and-backpass-leaks.md) | decided: tackle within 135° of facing; back-pass hazard |
| D6 | [Submission variants](D6-submission-variants.md) | built: balanced, dense, sparse, adaptive, press |
| D7 | [Fixes from match analysis](D7-match-analysis-fixes.md) | decided: race-aimed tackles, flight-time margin |
| D8 | [Dynamic support](D8-dynamic-support.md) | rejected by A/B (kept behind a switch) |
| D9/D10 | [Tackle reach; keeper reaction delay](D9-D10-feet-reach-and-keeper.md) | both reverted by A/B; final = D7 behaviour |
