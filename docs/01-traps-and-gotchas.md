# 01 — Traps, Gotchas and Doc/Code Mismatches

An audit of the brief and the starter repo for things that look designed to catch careless
or AI-generated solutions, plus places where the docs disagree with the code.

**Result of the hidden-text scan:** no prompt-injection text, zero-width or bidi Unicode, or
LLM-addressed strings were found in the Notion page or the repo. The traps are in the
*semantics*, not in hidden text.

## A. Things that work locally but lose marks
| # | Trap | Evidence | Rule we follow |
|---|---|---|---|
| A1 | `AgentView.__getattr__` passes everything through to the raw framework agent, so `agent.add_action(PlayerAction(dash=…))`, `agent.strategy`, `agent.actions` and raw protobuf all *work*. `policy.py` allows raw `dash/turn/kick` and any `body_*`. | `framework/world.py:AgentView`, `framework/policy.py:_RAW` | Use only `Action.*` and `Tools.*` from `interface.py`. The manual review rejects anything else. |
| A2 | numpy is installed (scipy pulls it in), and the sandbox message says "plain Python and numpy only". The brief says "only standard Python". | `runtime.py:BLOCKED_IMPORTS["scipy"]` vs Notion | **Decided (D0): numpy is allowed** (the students' call). Caveat: a long numpy call can't be interrupted by the watchdog, so keep each call small and only start one with plenty of `decision_remaining_ms` left. |
| A3 | `BudgetExceeded` is a `BaseException`. Catching it is "heavily penalized". A **bare `except:`** also catches it. | `runtime.py:36` | Never write `except:` or `except BaseException`. Only `except Exception` (or narrower). |
| A4 | The sandbox blocklist "does not need to be exhaustive", and the code is also read manually. Blocked: threading, multiprocessing, inspect, traceback, gc, importlib, pickle, ctypes, file writes, network, `src.*` internals, `service_pb2`. | `runtime.py:325` | Imports: `math`, `random`, `time`, `functools`/`itertools`/`collections`/`heapq`, `numpy`, pyrusgeom, interface. |
| A5 | `foul=True` tackles always give a free kick, and yellow cards (p = 0.5 of being spotted) are **tiebreaker #3**. Fouls are tiebreaker #4. Two yellows = a sent-off player. | `interface.py:tackle` | Never call `foul=True`. Gate tackles on `tackle_probability`. |

## B. Docs that disagree with the code (a crash means a lost cycle)
| # | Mismatch | Truth |
|---|---|---|
| B1 | `interface.py` documents `Tools.predict_opponent_reach_step(agent, opp, ball_pos, ball_vel, max_cycle)`. | The real signature has **8 args**: `(agent, opponent, first_ball_pos, first_ball_vel, ball_move_angle, receive_point, max_cycle, description)`. Calling it as documented raises `TypeError`, the framework swallows it, and the player **does nothing that cycle**. It is also a slow per-cycle loop. |
| B2 | `agent.memory` is documented as a "dict". | It is a `Memory` object (`agent.memory["k"]` → TypeError). It **is** part of the documented API (interface.py, HELPERS → Framework), so using it is allowed, as attributes (`agent.memory.foo = …`). Never touch its `dash_distance_tables`, which `Tools.cycles_to_reach_distance` relies on. We default to `self` for per-player state, which the docs also endorse. |
| B3 | The Notion table says kick is "parameterised by direction and power". | `Action.kick` takes `target` + `arrive_in` (cycles). Power is derived. Dribble takes a target point, not a direction. |
| B4 | `base.conf` lines like `# a3::budget_match_s = 75` and `# a3::team_size = 5` **look commented out**. | `a3.py:A3_LINE` parses `# a3::key = value` as live config. The 75 s budget **is** enforced locally. Don't "uncomment" these lines or assume there is no limit. |
| B5 | `Tools.exist_opponent_in` | Counts **all** opponents, including their goalie. Fine for lanes, but remember it. |

## C. Conventions that are easy to get backwards
- **Coordinates are always ours.** Our goal is at x = −52.5, we attack +x, on either side of the pitch.
- **+y is RIGHT, and angles turn clockwise** (0 = ahead, 90 = right, −90 = left). This is the opposite
  of the usual math convention. `points_around` also goes clockwise.
- `Vector2D.x()` is a **method**: `p.x()`, not `p.x`.
- The first body action emitted wins. If every action fails, nothing is sent and the player coasts.
  `kick()` shields the ball when it can't reach the target in time, so a fallback after it never runs.
  `stop_ball()` is the only on-ball action that fails silently (its fallback does run).
- `print` doesn't work. Use `note(agent, "label", k=v)` and `python3 a3.py why`.
- Every player runs in its **own process**. There is no communication and no shared state.
  Coordination = every teammate running the **same deterministic computation** on the same full state.
- `kick_rand = 0.1`: passes and shots have noise. The world model is otherwise exact.
- Our goalie runs automatically. A **back-pass** to it gives an indirect free kick, so never pass to our goalie.
- The budget is CPU time for the **rest of the match**, not this cycle. `decision_remaining_ms` is the
  wall-clock time left in this decision's 1 s cap.

## D. Loader edge case
`runtime.load_student()` with `STUDENT_FILE` set and **no** `STUDENT_AGENT` requires *exactly one*
class with both `on_ball` and `off_ball`. `a3.py` always sets `STUDENT_AGENT=Agent1`, so this should
be safe. As a precaution, the final submission will contain only `Agent1` (plus helper classes
without both methods).

## E. Process risks
- The silent period starts Wed 28 Oct. **Any Piazza question must go out by Tue 27 Oct.**
- Phase 2 has no late days.
