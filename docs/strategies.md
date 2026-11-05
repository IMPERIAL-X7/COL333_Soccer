# Attacking strategies log (goal: beat HELIOS)

How strategies fit the assignment: a strategy is **not** a script that overrides the bot. Each one either
(a) corrects the model so the search values a move correctly, or (b) **generates extra tactical options**, which
the depth-2 expectimax scores alongside everything else. The search always makes the decision, so this stays a
formal model plus search, as the brief requires.

Baseline (final D7 build), 64 matches vs HELIOS: **2 W, 4 D, 58 L, goals 19–141** (≈ 0.3 scored per match).

## What the data says about scoring against HELIOS (314 recorded matches)
- **We hardly shoot:** 156 on-target shots in 314 matches (0.5 per match).
- **When we do shoot, HELIOS's keeper is beatable:** 53 % of our on-target shots went in.
  - by distance: 8–12 m 89 % · 12–16 m 67 % · 16–20 m 47 % · 20–25 m 29 % · 25–35 m 13 %.
  - by the keeper's gap to where the ball crosses the line: < 1.5 m 17 % · 3–5 m 41 % · 5–8 m 67 % · > 8 m 77 %.
  - by speed: under 2.0 m/cycle only 8 %; 2.0–3.0 m/cycle 51–67 %.
- Our model rated every shot near 0 %, because it assumed a keeper who reacts instantly and perfectly. So shots
  lost to almost any pass or dribble.
- HELIOS scores against us the same way: from 8–18 m, hard, with our keeper drawn off his line.

**Football reading:** get the ball to a player 8–20 m from goal with a clear line, and shoot hard into the side
the keeper isn't covering.

## Strategies
| # | Strategy (football idea) | Kind | Status |
|---|---|---|---|
| S1 | **Calibrated shooting**: shoot when it's actually likely to score; aim at the corner away from the keeper | model fix + new shot target | **rejected** (no gain; switch `SHOT_MODEL`) |
| S2 | **Attack the box**: when we have the ball in their half, supporters take up scoring positions (near post, penalty spot, far post, edge of the box) instead of formation slots | off-ball positions | **kept** (with S3) |
| S3 | **Cut-backs and balls into the box**: pass to scoring spots, not only to where teammates stand now; the race model checks who gets there first | extra pass options | **kept** (with S2) |
| S4 | **Dribble into shooting range**: score a dribble by the shot it leads to (ply 2 for dribbles), so carrying the ball into the box is valued | search extension | **rejected** (goals 3 vs 7) |
| S5 | **Push up in possession**: while we build from our half, the supporters' anchors step forward (onside), so there are forward passing options instead of sideways ones | off-ball positions | **kept at 14 m** (20 m worse) |
| S6 | **Price a lost dribble where it is lost**: a failed dribble hands over the ball near its *start*, not its end; charging it at the end made risky dribbles look cheap | model fix | **rejected** (neutral twice) |
| S7 | **Close down the shooter**: within 25 m of our goal the blocking defender stands 2 m from the ball on the line to goal (from 2 m a body covers most of the goal mouth; from 8 m only its middle) | defensive positions | **rejected** (GA 48 vs 41) |
| S8 | **No risky dribbles where losing is dangerous**: outside their final third, drop dribbles rated below 50 % | risk-averse choice | **rejected** (−2.31 vs −2.00) |
| S10 | **Rest defence**: during the push-up the deepest field player stays at his slot, against counters | defensive positions | **rejected** (−2.12 vs −2.00) |
| S11 | **Guard the box**: while HELIOS has the ball short of our x = 20, one field player holds a zone 10 m out from our goal, on the line to the ball; the chaser presses and the rest mark | zonal defence | **kept (1 guard)** |
| S12 | **Tight marking of the danger zone**: mark threats within 30 m of goal first, 1 m goal-side; no lane blocker when the ball is 30 m+ out | defensive positions | **rejected** (−2.00 vs −1.75) |
| S13 | **Deny the long pass**: markers stand in the ball→man lane, 3/4 of the way to the man, where a pass can be cut out | defensive positions | **rejected** (pooled −1.69 vs −1.72: more goals both ways) |
| — | Attack the box earlier (S2 from x = −5) | tuning | **rejected** (−1.81) |
| S14 | **Dribble only with room**: a dribble must win its race by 2.5 cycles (was 1.5), so passing beats dribbling into traffic | risk model | **rejected** (−2.00 vs −1.69) |
| S15 | **Counter-press**: for 3 s after losing the ball in their half, the 2nd-nearest player presses too, before they organise | transition defence | **rejected** (−1.94 vs −1.69) |
| S16 | **High line / offside trap**: when defending, no defender drops deeper than 30 m (or 22 m) from goal unless the ball is deeper; HELIOS's runners behind our line become offside | defensive line | **rejected** (GA 43 / 40 vs 28) |
| S17 | **Think a pass further (depth-3 search)**: at ply 2 the receiver's 4 best passes are expanded again, so one-twos and pass→pass→shot moves are seen (same CPU and wall-clock limits) | search | **rejected** (−1.75 vs −1.38; wider ply 2: −2.19) |
| S18 | **Stretch the pitch**: in possession, supporters' anchors spread 30 % wider against HELIOS's compact defence | off-ball width | **kept (1.3×)**; 1.5× no better |
| S20 | **Realistic dribble speed**: the model assumed 0.75 m/cycle; 4,980 measured dribbles move at a median 0.48, so defenders get ~50 % more time than the model allowed | model calibration | **rejected** (0.75 kept) |
| S19 | **Go round the outside**: pass options into the wide channels near their byline, feeding the cut-backs (S3) | extra pass options | **rejected** (−2.12) |

### S1 — calibrated shooting
`P(beat keeper) = σ(2.255 − 0.227·distance + 0.323·keeper_gap)`, fitted (logistic regression) on 139 of our hard
on-target shots against HELIOS; well calibrated (predicted 0.8–1.0 → 91 % scored; 0.6–0.8 → 75 %).
`P(goal) = P(no field defender blocks it, from the race) × P(beat keeper)`; shots slower than 2.0 m/cycle × 0.15.
Extra shot target: the corner furthest from the keeper. Because ply 2 evaluates the receiver's best shot, this
also makes **passes to teammates in scoring positions** valuable.

| | Model value at 10 m | 14 m | 18 m | 22 m |
|---|---|---|---|---|
| keeper on the line of the shot (gap 0) | 0.50 | 0.28 | 0.14 | 0.06 |
| gap 4 m | 0.78 | 0.59 | 0.37 | 0.19 |
| gap 9 m | 0.95 | 0.88 | 0.75 | 0.54 |

**S1 result (interleaved, 16 + 16 matches vs HELIOS):** with S1 0-2-14, goals 0–36; control 0-0-16, goals 3–38.
Shots stayed at ≈ 0.5 per match, and the shots it rated 0.5–0.8 scored 0 of 4.
*Lesson:* the 156 shots were **selected** by the old pessimistic model, which only shot at near-open goals, so a
model fitted on them is optimistic for ordinary shots (selection bias). More importantly, shot volume didn't
change: **the bottleneck is chance creation, not finishing**. We reach their final third in ≈ 3 possessions per
match. Strategies S2–S4 target exactly that. S1 is off (`SHOT_MODEL = "race"`); the far-corner target stays.

## Possession picture vs HELIOS (32 matches, before S2/S3)
We have the ball **60 %** of the time, but while we have it, it's in their third only **9 %** of the time (62 % middle,
29 % our third). HELIOS has 40 %, and while it has the ball, it's in our third 39 % of the time. *Sterile possession:* we
circulate it in midfield, HELIOS waits, wins it, and attacks. → strategies that move the ball and players forward.

**S2 + S3 result (interleaved, 16 + 16 vs HELIOS):** with them **2-1-13, goals 8–37 (−1.81)**; control 0-1-15, goals 2–39
(−2.31). Goals scored ×4, and time with the ball in their third up from 9 % to 11.7 %. **Kept: on by default.**
Same data: dribbles the model rated below 50 % were chosen 94 times (succeeded 10 %), which led to S6.

**Round 2 (on S2+S3, 16 each, interleaved vs HELIOS):**
| Arm | W-D-L | Goals | GD/match | ball in their third (of our possession) |
|---|---|---|---|---|
| base S2+S3 | 0-1-15 | 3–43 | −2.50 | 12 % |
| **+S5 push up 8 m** | **1-3-12** | **10–38** | **−1.75** | **19 %** |
| +S6 dribble loss at start | 0-3-13 | 6–42 | −2.25 | 16 % |
S5 kept (more goals, more territory). The base arm's −2.50 vs −1.81 in round 1 is the same configuration, which is why
goals scored and territory are weighted more than single results. Round 3 tests S6, S4 and a 14 m push-up on S2+S3+S5.

**Round 3 (on S2+S3+S5 8 m, 16 each):** base 0-2-14, 7–36 (−1.81), their third 17 % · +S6 0-1-15, 7–37 · +S4 0-0-16,
3–38 · **push-up 14 m 0-3-13, 10–38 (−1.75), their third 22.5 %**. S4 and S6 rejected; push-up 14 m kept.
Where we stand: ≈ 0.6 goals scored per match (was ≈ 0.15), but ≈ 2.3 conceded. **Winning needs defence too.** HELIOS
scores with hard shots from 8–18 m that beat our framework keeper ~88 % of the time once on target → S7.

**Round 4 (on S2+S3+S5 14 m, 16 each):** **base 2-3-11, 12–41 (−1.81)**, their third 23.5 % · +S7 0-0-16, 5–48 (−2.69)
· push-up 20 m 0-4-12, 10–44 (−2.12). S7 rejected: pulling a second player onto the ball leaves one of theirs free.
**Current bot over 32 matches: 2-6-24, goals 22–79** (before S2–S5: 2-4-58, 19–141 over 64). Points/match 0.16 → 0.38.

**How HELIOS scores against the current bot (76 goals):** 25 follow our lost dribbles (20 of them in the middle or our
third); in 30, at most one of our field players was goal-side when they won the ball (counters against our push-up);
80 % of their scorers had none of our field players within 4 m. → S8 (no risky dribbles outside the final third),
S10 (rest defence).

**Round 5 (16 each):** base 1-1-14, 8–40 (−2.00) · +S8 1-2-13, 7–44 · +S10 1-1-14, 7–41. Both rejected.
**Current bot over 48 matches: 3-7-38, goals 30–119 (−1.85 per match).**

**How HELIOS's goals are built (118 goals vs the current bot):** 104 come from a **pass** (median 23 m) to a player who
shoots from ~13 m; at the shot, **none** of our field players is within 18 m of our goal in 59, and only one in 40.
Our box is empty when they attack: man-marking and the push-up leave the space in front of goal unguarded. → S11.

**Robustness check of the strategy build (S2+S3+S5):** vs our frozen press bot **10-3-3, goals 27–11** (old final: 10-4-2,
20–8); vs the starter **6-0-0, 22–1**. The attacking strategies cost nothing against other opponents.

**Round 6 (S11, 16 each):** base 1-2-13, 7–41 (−2.12) · 2 guards 0-1-15, 2–37 (−2.19) · **1 guard 0-2-14, 7–37 (−1.88)**.
Guards cut goals against (37 vs 41), confirming the empty-box diagnosis; two guards starve the attack, one doesn't.

**Round 7 (confirm S11, 16 + 16):** 1 guard 1-2-13, 9–31 (−1.38) · base 0-0-16, 7–41 (−2.12).
Pooled over rounds 6–7: **1 guard 1-4-27, 16–68 (−1.62)** vs base 1-2-29, 14–82 (−2.12). **Kept: `BOX_GUARDS = 1`.**

## Current bot (all submissions rebuilt on it)
S2 attack the box + S3 balls into the box + S5 push up 14 m + S11 one box guard, on top of D1–D7.
| vs HELIOS | W-D-L per 12 matches | goals per match | GD per match |
|---|---|---|---|
| before the strategies (64 matches) | 0.4 – 0.8 – 10.9 | 0.30 – 2.20 | −1.9 |
| S2+S3+S5 (80 matches) | 0.6 – 1.4 – 10.1 | 0.55 – 2.51 | −1.96 |
| **+ S11 (32 matches)** | **0.4 – 1.5 – 10.1** | **0.50 – 2.13** | **−1.62** |
Against other opponents the strategy build is at least as strong: vs our press bot 10-3-3 (27–11), vs the starter
6-0-0 (22–1).

**Round 8 (16 each):** base 1-2-13, 8–36 (−1.75) · S12 0-0-16, 7–39 (−2.00) · **S13 2-1-13, 11–37 (−1.62)** · attack from
x = −5 0-2-14, 7–36 (−1.81).

**What produces goals, both ways (208 matches of the strategy builds):** 97 of our 110 goals were assisted (median assist
14 m, shot from 13 m), and **35 % of our scoring moves started in their third** (high recoveries). HELIOS gets the ball 17
times a match; our possessions end through a dribble 5.1×, a framework-run touch (set plays, goalie kicks; outside our
control) 5.7×, a restart 3.3×, a pass 1.9×. → S14 (fewer dribble losses), S15 (more high recoveries).

**Round 9 (16 each):** base 1-1-14, 5–32 (−1.69) · S13 0-2-14, 9–37 (−1.75) · S14 1-0-15, 6–38 (−2.00) · S15 1-1-14, 3–34
(−1.94). All rejected: we're on a plateau around −1.7, so the next idea is a different kind.

**Offside trap rationale:** offside is judged against our second-last defender (usually our deepest field player). HELIOS
is caught offside 0–0.12 times per match: our line is deep, and the box guard 10 m out keeps every runner onside, so its
favourite weapon, the long ball to a runner in our box, is always legal. A high line makes those runners offside.

**Round 10 (16 each):** base 0-6-10, 10–28 (−1.12) · high line 30 m 0-2-14, 6–43 (−2.31) · 22 m 1-1-14, 11–40 (−1.81).
HELIOS was offside 0.12 times per match at most: it stops playing the pass and uses the space behind the line instead.
**S16 rejected.**

**Round 11 (16 each):** base 1-4-11, 9–31 (−1.38) · depth 3 1-1-14, 10–38 (−1.75) · ply 2 over 12 passes 0-0-16, 5–40 (−2.19).
More search makes it worse (the optimiser's curse: the more options compared, the more often the max picks one the model
over-rates). **The bottleneck is model accuracy, not search depth.**
**Current bot, 96 matches since S11: 4-17-75, goals 48–195 (−1.53); per 12 matches ≈ 0.5 W, 2.1 D, 9.4 L**
(before the strategies: 0.4 W, 0.8 D, 10.9 L).

**Round 12 (16 each):** base 0-0-16, 4–46 (−2.62, an unusually bad run) · **S18 width 1.3: 3-2-11, 13–35 (−1.38)** · S19
0-1-15, 5–39 (−2.12). Round 13 confirms S18 (1.3× and 1.5×) against a fresh base.

**Round 13 (16 each):** base 4-2-10, 9–29 (−1.25) · width 1.3× 0-4-12, 8–30 (−1.38) · 1.5× 0-4-12, 7–31 (−1.50).
Pooled over rounds 12–13, **width 1.3×: 3-6-23, 21–65 (−1.38), 15 points per 32** vs the base over 128 matches since S11:
8-19-101 (≈ −1.6, ≈ 10.75 points per 32). A modest gain, consistent in fewer goals conceded. **S18 kept at 1.3×; submissions
rebuilt.** (The laptop slept for ~2.5 h during this round; the matches either side of the pause are valid.)

**Round 14 (16 each):** base 0-3-13, 4–35 (−1.94) · 0.48 m/cycle 0-0-16, 4–39 (−2.19), dribbles 19.6 → 5.1 per match but the
remaining ones (desperate) lost 31 % · 0.60 1-2-13, 6–33 (−1.69). Correcting one parameter alone shifted which risky moves
were chosen without improving play. With the strategies, 0.75 over 48 matches: 3-9-36, 25–100 (−1.56) vs 0.60 (16): −1.69.
**S20 rejected; dribble speed stays 0.75.**

## Locked final bot (2026-10-27 14:30)
D1–D7 + S2 + S3 + S5 (14 m) + S11 (1 guard) + S18 (1.3×), far-corner shot target; everything else switched off.
Built into all `submissions/`; recommended file `submissions/balanced/agent.py`.

## Lessons from 4 matches against other students' bots (league replays, 2026-10-27)
Results for tejasvi_yash (v2) = our locked bot: lost 0–1 and 0–2 to Devansh_Hardik (v4), drew 1–1 with Krishanth_Naveen (V2),
lost 0–1 to mridul_harsh (v5). Goals 1–5. On-target shots **1 vs 11**, despite 55 % possession (ball in their third only 16 %).
- 3 of 5 goals against: **none** of our field players within 18 m of our goal at the shot; typical move = their winger
  dribbles 15 m down our flank and crosses to a free runner. 2 more came from set pieces near our box (run by the framework).
- Our own traces show why: the box guard (S11) is assigned 100 % of the time we defend in our half, but is a **median 25 m**
  from goal and within 18 m only **33 %** of the time. The push-up leaves it far upfield, and it runs back at
  stamina-saving pace (dash power drops below 100 when stamina < 70 %).

| # | Strategy | Kind | Status |
|---|---|---|---|
| S21 | **Sprint back to defend**: with the ball in our half and the opponent on it, defensive runs use full power | transition defence | **kept** |

**Round 15 (S21):** vs HELIOS: base 0-1-13, 7–38 (−2.21, 14 valid) · **S21 0-0-16, 4–34 (−1.88)**; vs our press bot: base 5-1-2,
8–3 · **S21 4-4-0, 9–2 (unbeaten)**. Fewer goals against in both; **kept, submissions rebuilt.**

## Learning from other teams (10 league replays, `tools/team_style.py`)
| Team | W-D-L | possession | in their third | shots/match | avg x in attack | turnovers/match |
|---|---|---|---|---|---|---|
| ABHINAV_TANAY | 3-0-0 | 70 % | 30 % | 3.0 | +3.4 | 14.7 |
| Devansh_Hardik | 3-0-0 | 70 % | 25 % | 3.7 | −2.4 | 15.3 |
| Soham_Shoubhit | 1-0-1 (4–0 twice) | 45 % | 53 % | 4.0 | +12.2 | 6.0 |
| **us** | 0-1-3 | 55 % | 16 % | **0.2** | **−7.0** | 16.8 |
Winners shoot 3–4 times a match from 13–15 m (their goals: a 12–17 m pass, then a shot from inside the box) and play
higher up the pitch. Our shot model (a perfect-keeper race) almost never shoots; that was right against HELIOS's own
keeper, but student teams all use the framework keeper, which on-target hard shots beat ~88 % of the time.
**Round 16** re-tests S1 (calibrated shooting), and S1 + push-up 22 m, against HELIOS, our press bot and the starter.

## League replay: us vs Devansh_Hardik (lost 0–1) and Devansh vs ABHINAV (1–1)
- **Our goal conceded was a back-pass.** Cycle 128: our #2 played the ball from (−31, 4) toward our own goal, almost
  certainly a pass to the box guard 10 m out; it ran past him, our keeper collected it (back_pass_l), and the indirect
  free kick inside our box was scored at cycle 156. The keeper couldn't legally handle it. → **own-box safety**: a kick
  from outside our box that would be received or stop inside it gets a large penalty (`OWN_BOX_RISK`).
- The first pass after our kick-off went out to the left touchline and was lost (seen, not yet fixed).
- **The two best teams defend high** (deepest outfield player ~10–14 m into their half) and score from ~13 m: Devansh
  from a quick counter (30 cycles after a midfield turnover), ABHINAV from a long ball over Devansh's high line to a
  runner. Our S3 box passes are clamped in front of the offside line, so we never play that ball. → **S22 through
  balls**: when their line is high, passes 5 and 10 m behind it in three channels, for teammates onside now.
- **Round 16:** calibrated shooting (S1) failed again, also against the press bot (1-3-4 vs 1-6-1): when we rarely
  reach shooting positions, shooting more often doesn't help; **chance creation** is the bottleneck.

| # | Strategy | Kind | Status |
|---|---|---|---|
| — | **Own-box safety** (`OWN_BOX_RISK = 1.0`) | risk model | **kept** (with S22) |
| S22 | **Through balls behind a high line** | extra pass options | **kept** |

**Round 16 (S1 again):** base vs HELIOS 1-0-11, 3–25 · press 1-6-1 · starter 4-0-0, 12–0; S1 0-0-12 / 1-3-4 / 4-0-0 (8–0);
S1 + push-up 22 m 1-2-9 / 2-2-4 / 3-1-0. Neither kept.
**Round 17:** base vs HELIOS 0-3-9, 5–26 (−1.75), press 1-4-3 (10 points in all) · own-box safety 0-0-12, 3–27 / 3-4-1, 6–4
(13) · **own-box safety + S22 2-1-9, 8–26 (−1.50) / 3-1-4, 5–6 (17 points)**. Most goals vs HELIOS and the most points.
**Both kept; submissions rebuilt.**

## vs ABHINAV_TANAY (lost 0–2, 0–2; ABHINAV 5-1-0 over 6 replays)
- **How ABHINAV scores against us:** 3 of 4 goals = a wing attack to our byline (e.g. its #3 at (47.6, −28.5)) and a
  **cut-back / low cross** to a runner finishing from 5–10 m; we had 2–3 players in the box but nobody in the passing lane.
  The 4th goal: an indirect free kick from **another back-pass**.
- **Back-passes, from our traces (round 17):** almost every one came from a **pass the model was sure of (p = 1.0)**, from
  10–35 m out toward a teammate, that ran past him all the way to our keeper. The own-box safety only checked the
  expected receive point (outside the box), so it never fired. → **path safety**: penalise a pass whose *path* runs into
  our box (`OWN_BOX_PATH`).
- **S23 block the cut-back** (`CUTBACK_BLOCK`): with the ball wide (|y| > 12) within 25 m of our goal line, the blocking
  defender stands 3 m from the ball on the line to our penalty spot, closing the pass ABHINAV scores with.
- Round 18 tests base vs path safety vs path safety + S23 (12 vs HELIOS + 8 vs press each).

**Round 18 (12 vs HELIOS + 8 vs press):** base 0-1-11 (2–25) / 2-3-3 (7–5), 3 back-passes, 10 points · path safety 0-1-11 (6–26) /
2-2-4, 1 back-pass, 9 · **path safety + S23 0-1-11 (3–24) / 2-4-2 (5–5), 1 back-pass, 11 points**. Path safety cuts back-passes
(each one an indirect free kick in our box); S23 targets ABHINAV's cut-back, which neither test opponent uses, and costs
nothing. **Both kept (`OWN_BOX_PATH`, `CUTBACK_BLOCK`); submissions rebuilt.**

## Piazza clarifications and the new starter (28 Oct)
- **Starter commit b990c80 "Keeper bugfix"**: the provided keeper now distributes with safe passes and stands at the
  near corner of the box at restarts. Copied into `src/decision_makers/` and the league engine (`league/src/...`).
- **kick() fallback runs (Piazza @32)**: when a kick can't meet `accept_late` it returns false and the proxy runs the
  next action. Our `execute()` ended with `Action.clear`, so a failed kick booted the ball away (the "ball thrown far
  away at kick-off" moment in league replays). Now: `hold` first, `clear` only as the last resort. Submissions rebuilt.
- **Back-pass catches are intended**: keep the back-pass penalty and own-box path safety.
- **Keepers can't dash backwards** (`min_dash_power` 0): an advanced keeper is slow to recover, so a long shot past him
  is a real chance. → **S24** (`GK_BACK_DELAY`, `KEEPER_OUT`): when their keeper is more than 6 m off his line, add
  cycles to his reach in the shot race and allow shots from up to 45 m.
- **Scoring is best-of-3 series per TA bot**: one bad match doesn't decide a series, so a draw-heavy, low-variance bot
  is fine; avoid pure gambles.
- **Tackles**: sideways at half force, backward none. Our tackle-direction search already scores directions by race.

**Round 19 (16 vs HELIOS each, interleaved):** base 0-1-15, 4–38 (−2.12) · **S24 1-1-14, 7–40 (−2.06)**. Close, but more goals and the attacking option: **S24 kept (`GK_BACK_DELAY = 2`); submissions rebuilt.**

## Good teams vs good teams (20 league replays, `tools/phases.py`)
New replays: Kanav vs Aradhya (1–3), Kanav vs ABHINAV (0–2, 2–0), Aradhya vs us (1–0). Per team, medians:

| | Devansh (+2.3 GD/m) | ABHINAV (+1.0) | Aradhya (+1.5) | **us (−1.2)** |
|---|---|---|---|---|
| ball wins per match: own / middle / their third | 4.0 / 7.2 / 7.0 | 4.4 / 5.8 / 5.2 | 5.0 / 3.5 / 3.5 | **7.3 / 5.7 / 1.6** |
| where they lose the ball (x, own frame) | +26.9 | +17.2 | +15.9 | **−13.2** (6.0 per match in our third, 2.9 in our box) |
| defending, ball in midfield: deepest / most advanced field player | −6 / +5 | −7 / +7 | −18 / +1 | **−24 / 0** (24 m long; theirs 11–13 m) |
| in possession, ball in midfield: team length | 13.6 m | 16.0 m | 21.6 m | **21.5 m** (42 m in their third) |
| gap from our front man to their last defender | 18.7 m | 9.8 m | 24.2 m | **3.1 m** (stands on their line) |
| spells reaching the box / ending in a shot | 45% / 18% | 38% / 15% | 19% / 19% | **6% / 1.4%** |
| median shot distance | 13.7 m | 13.2 m | 13.9 m | **28.6 m** |

- **How they defend good attacks:** a compact block (11–13 m) that **steps up with the ball** in midfield and wins it there;
  only in their own third do they drop everyone back. They do not press harder (nearest defender ~6–8 m, as ours).
- **How they score:** 10 of Devansh's 15 goals and 7 of ABHINAV's 12 start from **winning the ball in our half of the pitch**
  (their attacking half); a high win becomes a shot in a median 7 cycles (Devansh). Build-ups are short: 2–3 passes, a
  20–40 m forward ball from midfield to a forward at the box edge, a shot from 5–12 m.
- **How we concede:** 4 of the 8 goals against us here began with the ball won 7–17 m from our goal (passes out of
  defence intercepted, tackles lost in our box).
- → **S25 compact shape**: `COMPACT_ATT` (supporters' anchors within C m of the ball's x in possession) and `COMPACT_DEF`
  (defending outside our third, nobody but the box guard deeper than ball x − C). Round 20 tests base / attack 10 m /
  defence 12 m / both, 12 vs HELIOS + 8 vs press each.

## Learning from our own matches (rounds 19–20: 57 vs HELIOS, 38 vs the press bot)
- **How HELIOS scores:** 71 of its 121 goals start from winning the ball in our half; median 1 pass, 58 cycles. Of the
  104 goals that follow straight from one of our losses: 40 began in our third, 34 in midfield, 17 in our box, 13 in
  theirs. Half follow an **intercepted pass** (26 forward, 24 back/sideways), 23 a loose ball, 13 a tackle.
- **The framework keeper's restart kick** (new starter): 11 of those 104 are the same kick from (−34, ±19) at 2.5,
  cut out 30–37 m away. The keeper and set plays are framework code (identical for every team, not in `agent.py`), so
  this is not ours to fix.
- **Calibration of "sure" passes** (479 traced passes rated p ≥ 0.95): success 83% from our box, 94% from our third,
  97–98% elsewhere; 92% with an opponent within 4 m of the line. Over-confident exactly where a loss is a chance against
  us → **S26** (`OWN_THIRD_M`): extra race margin on kicks from our own third.
- **How we score against HELIOS (28 goals):** 9 from the **same kick-off move**: back to #2 at (−12, −5), HELIOS presses
  up, #2 plays a long ball into the left channel behind their midfield to #3 at about (+24, −22), #3 passes inside, #5
  scores from 35–41. Most of the others also go down a wing, or come from a cut-back from the byline, or from a win
  high up (7). Through balls behind a pressing line (S22) and width (S18) are what work.
- Low-p dribbles (p < 0.5, 10% success) happen with an opponent already within 0.6–1.9 m, when every option is bad.

**Round 20 (S25 compact shape; 12 vs HELIOS + 8 vs press per arm, interleaved, S24 on):**
base 1-1-10, 9–28 (−1.58) / 2-5-1, 7–5 → 15 points · attack 10 m 0-2-10, 5–27 (−1.83) / 4-3-1, 5–2 → 17 ·
defence 12 m 1-1-10, 4–23 (−1.58) / 2-3-3, 5–6 → 13 · **both 2-0-10, 9–24 (−1.25) / 3-2-3, 7–6 → 17**.
"Both" is best against HELIOS (same goals scored, 4 fewer conceded) but within noise: **re-tested in round 22** against
the base and with the round-21 winners before adopting.
Replays back it up (vs HELIOS, base → both): median ball-win x −25.0 → −7.4; wins in our third 9.2 → 5.2 and in theirs
1.1 → 2.2 per match; possessions 2.8 → 4.0 s with 1.72 → 2.67 passes; reaching the box 6% → 14%, ending in a shot
5.5% → 8.0%. The top teams' pattern, and the goal difference agrees: **S25 kept (`COMPACT_ATT = 10`, `COMPACT_DEF = 12`);
submissions rebuilt.** Round 22 still re-tests it with the round-21 winners.

**Round 21 (S26, S27; compact off in every arm; 12 vs HELIOS + 8 vs press):** base 0-1-11, 9–31 (−1.83) / 2-4-2 → 11 points ·
S26 0-1-11, 8–30 (−1.83) / 3-2-3 → 12 · S27 0-1-11, **1–30** (−2.42) / 1-5-2 → 9 · S26 + S27 0-0-12, 4–35 (−2.58) / 2-4-2 → 10.
**S27 rejected**: a supporter sent to the wing is a passing option lost near the ball (goals 9 → 1); the kick-off move
works because HELIOS has committed forward then, not in open play. **S26 no gain, left off.**

## What decides a finish (all local replays vs HELIOS, rounds 19–22)
Every attack whose ball gets within 20 m of goal, the ones that score vs the ones that are stopped:
- **HELIOS against us: 749 such attacks, about half scored.** What decides it is our nearest man to the final receiver
  **at the moment he receives**: < 1.5 m → 14% scored, 1.5–3 m → 33%, 3 m+ → 55–57%. Marking at the moment of the
  pass makes no difference (43–63%, no trend), so the goals are lost while the ball is in flight; long passes from
  30 m+ still score 48%. Our blocker, guard and markers all positioned from the ball's *current* position, chasing a
  ball in the air → **S28 anticipation** (`ANTICIPATE`): while they will win the ball, defend from the predicted
  reception point. Re-test S7 (close down within 25 m, 2 m from the ball) on top: arriving 2 m from the receiver as he
  receives is the 14% bucket.
- **Us against HELIOS: 198 attacks** (HELIOS gets 3.8× as many). What decides ours is **the receiver's run during the
  final pass**: standing (0–3 m, ball to feet) 12.5%, 3–8 m 41%, **8–15 m 73%**. Scoring passes are longer
  (18.6 vs 9.5 m) and from wider (|y| 18 vs 9). Our pass targets were receivers ± 3.5 m → **S29 lead passes**
  (`LEAD_PASSES`): in their half, also 7 and 12 m ahead of each receiver toward goal.
- Round 23 tests base / S28 / S28 + S7 / S29 (12 vs HELIOS + 8 vs press each).

## Calibrating the evaluation from results (rounds 19–22 vs HELIOS)
P(a team scores in a possession) by where the possession starts (that team's frame, 15 m bins, own goal → theirs):
HELIOS 9.4 / 8.2 / 9.9 / 14.9 / 13.7 / 17.0 / 17.0% — it scores from anywhere; us 0.4 / 1.3 / 0.8 / 4.3 / 2.0 / 5.1 / 10.8%.
At GOAL = 2, a turnover costs ≈ −0.19 near their goal, −0.3 in midfield, −0.34 near ours; `v_turn` said −0.02, −0.14,
−1.0. The model saw losing the ball high as nearly free (50× cheaper than near our goal; really < 2×), so it took risky
forward balls in their half that HELIOS counters from, and panicked near our goal. → **S30** (`W_TURN_BASE`): a flat
turnover cost; arm s30f also flattens the slope (`W_TURN_THREAT` 0.75 → 0.4). Added to round 23.

**Round 22 (S25 strength; 16 vs HELIOS + 8 vs press per arm):** off 1-1-14, 9–38 (−1.81) / 1-5-2 → 12 points ·
10/12 m 0-0-16, 1–39 (−2.38) / 3-2-3 → 11 · 7/9 m 0-1-15, 3–33 (−1.88) / 4-1-3 → 14. Pooled with round 20 vs HELIOS
(28 each): off 18–66 (−1.71), 10/12 m 10–63 (−1.89), and compact scores barely half the goals. Round 20's better
ball-winning numbers did not turn into results: **S25 rejected (reverted to off); submissions rebuilt.**

## League replays, 28 Oct evening (vs ABHINAV 0–2, vs Om 1–0 and 0–1): user-flagged frames
- **Stamina.** Our field players spent 18% (vs ABHINAV) and 32% (vs Om) of the match at the stamina floor (~2450),
  where the framework only lets them jog; HELIOS 0.1%, ABHINAV 1.7%. Below 2400 effort and recovery decay: our #2 ended
  the Om match at effort 0.6, recovery 0.56. Already at cycle 131 we were 2000 below ABHINAV. The user's frames 340,
  680, 1100 and the 0–1 goal vs Om (a 20 m dribble down our wing, two defenders jogging behind at stamina 2445) are
  all this. Cause: S21 sprints at full power whenever the ball is in our half, at any stamina → **S31 stamina
  reserve** (`STAMINA_RESERVE`, `STAMINA_FLOOR`): below the reserve, off-ball runs jog (~stamina_inc_max) unless the
  ball is within 30 m of our goal; never sprint below the floor.
- **Shots.** On-target shots (fast, heading inside the posts, < 30 m) score 73–93% against every keeper: ours vs
  HELIOS 96/132, HELIOS vs ours 517/627, ours vs the press bot 81/97, Devansh 14/15. All teams use the same framework
  keeper (our F1200/1310: it stood still at the near post while a cross-shot went in at the far post). We put 1.3
  shots per match on target vs HELIOS's 6.3: the race shot model (instant, perfect keeper) rates nearly every shot
  ~0. D10's keeper delay was rejected on 12 matches with an older bot → re-test `GK_DELAY` 3 and 5 in round 24.
- Frame 250: a 50/50 loose ball, both players kicked in the same cycle; frame 510: a 15-cycle hold let the press
  arrive; Om frame 250: the framework keeper's restart kick straight to an opponent (not our code).
**Adopted on the evidence above (28 Oct, user's call): `GK_DELAY = 3` (shoot more) and S31 `STAMINA_RESERVE = 5000`;
submissions rebuilt; smoke match vs the press bot 0–0, no cuts. Round 24 validates it: old build / new / keeper
delay 5 / new without the S21 defend sprint. Round 23's arms are pinned to the settings it started with.**

## Two more wins vs Om with the new build (28 Oct, late)
- New build vs old, vs Om (2 matches each): shots on target 3/match (was 1.5), stamina floor 2.0% of the time (was
  12–32%; Om now 10%), possession 60%, 27% of it in their third (was 14%).
- **Missed chances:** all 4 saved shots were aimed 0.3–3.7 m from where the keeper stood; both goals 10–11 m away from
  him. The keeper delay applied everywhere, so a shot straight at him looked as good as one into the far corner.
  **Fix (kept):** the delay only applies where the keeper has to move; a ball through his catch area + 1 m is saved at
  once. Smoke vs press 1-1-0, 2–1: shots aimed away from the keeper (y +7 with him at −4; −5 with him at +6.4).
- **"Om pins every player":** not in the numbers — with us on the ball, 0.53 of our 3 non-holders had an Om player
  within 3 m (ABHINAV 0.73, Devansh 0.70, mridul 0.97); median marking 8.5 m. No Om-specific counter (overfitting);
  the general answer to marking is passes into space for runners (S29, round 23).
- **"He sprinted at the end":** in loose-ball duels *we* ease off: speed over the last 4 cycles 0.90 → 0.59 m/cycle vs
  ABHINAV-v1 (them 0.80 → 0.72); 20% of 153 duels won vs HELIOS/press, 19% vs Devansh. `body_intercept` plans to
  arrive just in time. → **S32 duel sprint** (`DUEL_SPRINT`): in races within 2 cycles, run flat out at a point 2 m
  past the meeting point (not below the stamina floor). Used in ~10% of chase decisions; smoke 0-2-0, no errors.
  Added to round 24.

## Four more league matches (29 Oct, ~00:30): ABHINAV 0–2, Krishanth 2–0, tanay_rashi 1–1, Om 0–0
- **Our 3 goals** all began with winning the ball high (24–39 m into their half) — the counter works.
- **Goal against @185 (ABHINAV):** our #3 held the ball inside our box with their man 0.9 m away, both kicked at once,
  the loose ball fell to their #4 → goal 8 cycles later. 17 HELIOS goals also began with a loss in our box →
  **S33 box panic** (`BOX_PANIC`): within 20 m of our goal with an opponent in tackle range, no hold or dribble —
  the best kick, or clear. Smoke 0-2-0, no errors.
- **Goal against @485 (ABHINAV):** a lead pass to a runner who received 10 m out; our nearest three defenders were at
  stamina 2446–2714 (the floor) — fatigue again (possibly played on a build before S31).
- **0–0 vs Om with 86% possession and 0 shots:** Om's outfield sits ~30 m from its goal (1 man in the box), yet we got
  within 22 m only 5 times. Twice our #5 received ~20 m out, central, with Om's #2 2.7–2.9 m straight in front: not
  shooting was right, but the ball then went 27 m backwards. Our dribble fan is forward only (±60°, 5 m), so the
  "touch sideways, then shoot" move barely exists → re-test **S4** (`DRIBBLE_PLY2`: a dribble is worth the shot it
  sets up), rejected when shots were valued ~0; with the keeper model fixed it may pay.
- vs ABHINAV we took **0 shots** (they had 5, 58% of their possession in our third).
- Round 24 (running): old build / new (gk3 + keeper area + S31) / keeper delay 5 / no defend sprint / + S32 duel
  sprint / + S33 box panic / + S4 dribble-to-shoot; 12 vs HELIOS + 8 vs press + 4 vs the committed final each.

**Round 23 (12 vs HELIOS + 8 vs press per arm; GK_DELAY 0 / no stamina reserve, as it started):** base 0-4-8, 7–26 (−1.58) /
1-6-1 → 13 points · S28 1-2-9, 4–29 (−2.08) / 3-5-0 → 19 · S28 + S7 1-0-11, 7–27 (−1.67) / 2-4-2 → 13 · **S29 0-2-10, 6–21
(−1.25)** / 2-4-2 → 12 · S30 1-2-9, 3–21 (−1.50) / 2-5-1 → 16 · S30 flat 0-2-10, 4–22 (−1.50) / 4-3-1 → 17.
S28's mechanism did not move: our nearest man at reception 4.0 m (goals) / 3.8 m (stopped) vs base 5.4 / 3.2 m, and it
conceded most vs HELIOS → **S28 and S28 + S7 rejected.** S29 and S30 conceded ~5 fewer vs HELIOS but scored no more —
within noise; **S29 (the attacking one) goes into the final confirmation round** on top of round 24's winners.

**Round 24 (stopped at ~half by the user's call to test head to head; vs HELIOS 6–9 / press 4 / committed final 1–2 per arm):**
old 0-1-8, 4–18 (−1.56) / 1-1-2 / 0-0-2 · **new (GK_DELAY 3 + keeper area + S31) 2-2-5, 5–13 (−0.89) / 2-2-0, 4–1 / 1-1-0** ·
keeper delay 5 −1.50 · no defend sprint −1.83 · + S32 duel sprint −1.67 · + S33 box panic −1.00 · + S4 dribble-to-shot
−1.33. **"new" confirmed as the final build; none of the add-ons beat it.**

## Role-based attacking (user ideas, 29 Oct morning) and head-to-head testing
New replays: Rakshit_Keshav 0–0 (2 shots on target from 16–18 m, both saved: this keeper covered 3–6 m); two
harshit_vijeta matches are partial (241 and 66 frames) and were ignored.
- **Carrier in their third** (all league replays): free (no opponent within 4 m) → ball kept 71%, a free teammate
  ahead of the ball 30% of the time; pressed by one → kept 37%, free teammate ahead only 19%; 2+ → 0%. We rarely
  have a runner ahead when the carrier gets closed down.
- **S34 role stamina** (`ROLE_STAMINA`): defenders #2/#3 keep a 3000 reserve, attackers 5000 (energy for bursts).
- **S35 attack burst** (`ATTACK_BURST`): in their half the box runners sprint into their spots (spend the reserve);
  with **S29** lead passes the carrier can play into a runner's path.
- **S36 box space** (`BOX_SPACE`): box runners avoid scoring spots an opponent is standing on (rotate off markers).
- Testing is now head to head vs a frozen copy of the current build (`runlogs/frozen/cur_v1.py`), 9 matches per arm,
  with a control arm (current vs itself) to show the noise — round 25.

## Lost 0–1 to vedant_patel (29 Oct): user-flagged frames
- **F400 (cycle 363):** not our shot — their defender #4 cleared it wide (2.8 m/cycle toward the corner) a cycle
  before our #3, 0.6 m away, touched the passing ball; we lost the 50/50 at 16 m.
- **F600 (goal at 565):** their #5 dribbled 15 m at our goal (cycles 535–552) with none of ours within 11 m: #2
  (stamina 2849–2969, below the floor) marked a man without the ball, #3 stood still behind the play. Structurally,
  a chaser + box guard + blocker leave **one marker for three receivers**, so the pass finds a free man →
  **S38 man-marking** (`MAN_MARK`): with the ball > 30 m from our goal, no guard/blocker; the three non-chasers mark
  the three non-carriers one to one (minimum total running, identical in every process), ball-side and goal-side.
- **F100 and on:** attacking at ball x ~31 (median), our #2 stood at −13 to −23: near the ball they had 3.4 players to
  our 2.9 → **S37 high safety** (`HIGH_SAFETY`): attacking in their half, the safety stays within 25 m of the ball.
- Round 25 (head to head vs cur_v1, 9 each): S29, S29+S35, S36, S34, all, control. Round 26: S37, S38, both, control.
- **F380–400 (user's point, cycles 351–370):** a cross reached our #3 15.6 m out with their keeper at y +4.5 and the
  left half of the goal empty; their #4 was 0.9 m away. #3 took a set-up touch (0.48 m/cycle) for a 3-touch shot; on
  the next cycle their tackle met his kick and the ball flew +33° (right, wide). The race lets nobody touch the ball
  during a wind-up (D9 off) → **S40 quick kick** (`QUICK_KICK`): with an opponent within 2.5 m of the ball, only
  one-touch kicks. Round 27 (head to head, traced).

## All league replays together (20 full matches of ours; 29 Oct morning)
- **vs ABHINAV (4 matches, all 0–2):** 46–60% possession but the ball in their third only 1–12% of the time, 0 time
  in their box, 0 shots. With the ball deep in our half (x < −10), ABHINAV had **3.35 of 4 outfielders in our half**;
  their last outfielder at x −1.6 — ~50 m of empty space behind. Our passes from there: short (< 12 m) kept 61%,
  12–25 m 79%, only 16 long balls in 4 matches. Through balls were generated only for ball x > −10 → **S41 deep
  through balls** (`DEEP_THROUGH`): their line high (< x 10), balls 5–22 m behind it from anywhere.
- **Goals against (19):** 9 (47%) began with the ball won within ~35 m of our goal, scored in 5–53 cycles with 0–2
  passes; 9 from midfield regains after 65–259 cycles; 1 deep in their half. → S33, S40, S41.
- **Our attacks reaching their third (113):** 54% ended with the ball taken off us at once (within 3 m and 5
  cycles), 17% intercepted, 7% a goal. Of the instant losses: 31 slow touches (dribble/hold — 24 on the first or
  second touch after receiving) and 28 kicks blocked at once. The model prices a loss in their third at ~−0.02
  (v_turn) though opponents then score ~9% → S30 (flat turnover cost) re-tested head to head.
- Round 25 (head to head, 6 of 9 each; control +0.11 GD/match): S34 role stamina +0.67, S29 +0.33, S29+S35 +0.33,
  S36 −0.17, all four −0.83 (S36 suspected). Round 28 queued: S30, S41, S33.
**Round 25 final (9 each, head to head vs cur_v1):** control 4-2-3, 7–6 (+0.11) · **S34 role stamina 6-1-2, 12–5 (+0.78)** ·
S29 4-2-3, 6–5 (+0.11) · S29+S35 3-2-4, 4–4 (0.00) · S36 1-5-3, 3–5 (−0.22) · all four 1-4-4, 3–8 (−0.56).
**S34 goes into the candidate; S29, S35, S36 do not** (no better than the control).

## 22 random league matches between other teams (`rcg_files/randoms/`)
- Winners: ABHINAV 2-0 (6–0), garv_fenil 2-0 (5–0), Daksh_Fadeel 2-0 (3–0), Aradhya, mridul. Their goals: final ball
  13–27 m, the scorer keeps it 0–25 cycles, shots from 13–17 m.
- **26 goals by the strong teams: 16 from a ball from wide to a central attacker** (passer at |y| 15–30, x 18–47 →
  receiver at |y| < 13, x 31–47, a first-time or one-touch shot from 10–16 m), 5 solo goals right after a high win
  (x > 27), 4 through balls.
- **With the ball wide in their third**, the share moved into the middle (x > 30, |y| < 13) next: garv 19%, Daksh 13%,
  Devansh 9%, ABHINAV 7% — **us 5% (109 cases), and we lose it 42%**. Our box presence when the ball is in their
  third was 0.1 players (top teams 0.5–0.7): runners arrive late (they jog under the S31 reserve). S35 (sprint into
  the box) was neutral head to head; the cut-back targets already exist (S3 scoring spots).
**Round 26 (9 each, head to head vs cur_v1):** control 4-2-3, 5–5 (0.00) · S37 alone 2-4-3, 5–7 (−0.22) · S38 alone 3-1-5,
6–7 (−0.11) · **S37 + S38 6-2-1, 12–2 (+1.11)**. Only together: man-marking drops the guard and blocker, and the high
safety keeps the team close enough for the marking to hold. **Both go into the candidate** (checked again in the final
run vs the press bot and HELIOS).
**Round 27 (S40 quick kick, 9 head to head, traced):** 2-4-3, 6–7 (−0.11) — neutral. Mechanism as intended (13 of 14 shot
decisions one-touch), shots on target 15 v 15. Left out of the candidate.
**Round 28 (9 each, head to head vs cur_v1):** S41 deep through balls 4-3-2, 7–5 (+0.22) · S30 turnover cost 2-7-0, 5–3
(+0.22) · S33 box panic 2-5-2, 6–7 (−0.11). S41 targets high-pressing teams (rarely triggers vs our own bot) and S30
matches the calibration evidence: **both into the candidate**, checked as a whole; S33 out.
**Round 29 (S42 cut-back runs, 9 head to head):** 1-2-6, 4–10 (−0.67) — rejected (sprinting into the box from wide
left us open behind).

**Round 30 — final check of candidate v2** = current + S34 + S37 + S38 + S41 + S30: v2 vs cur_v1 (12), and v2 and the
current build each vs the press bot (6) and HELIOS (6), interleaved.
**Round 30 (final check of v2):** v2 vs cur_v1 4-5-3, 11–8 (+0.25); vs press v2 3-2-1 (+0.33) / current 2-3-1 (+0.17);
**vs HELIOS v2 0-0-6, 0–15 (−2.50) / current 1-0-5, 3–9 (−1.00)**. The head-to-head gains did not carry over: HELIOS
scores with passes into our box, and man-marking drops the box guard whenever the ball is 30 m+ out. Overfitting to
our own style — v2 rejected as is. Round 31: v3 = v2 without S37/S38; v4 = v2 with man-marking only 45 m+ out.
**Round 31:** v3 (no S37/S38) vs HELIOS 0-1-5, 3–12 (−1.50), press 3-0-1, head to head 1-1-2; v4 (man-marking 45 m+ only)
vs HELIOS 0-1-5, **1–17**, press 2-1-1, head to head 0-1-3. **S37/S38 rejected** (HELIOS punishes them at any distance).
Round 32: S34 alone vs the current build, both vs HELIOS, 9 each.
**Round 32:** S34 alone vs HELIOS 0-4-5, 5–14 (−1.00) / current 1-1-7, 6–17 (−1.22), 9 each. **S34 kept** — the only late
change that passed every check (head to head +0.78, HELIOS not worse, press fine in v3).

## FINAL BUILD (29 Oct, ~08:00): `submissions/balanced/agent.py`
Everything through round 18 + kick-fallback fix + new starter keeper + S24 (advanced keeper) + `GK_DELAY = 3` with the
keeper-area rule + S31 stamina reserve + **S34 role stamina**. All other late switches are in the code but off.
Smoke 6 vs the press bot 1-1-4 (in its usual range), no cuts or forfeits, max CPU 6%; tournament self-test PASS
(worst round trip 59 ms vs the 1000 ms deadline). `report.txt` updated (101 lines ≤ 86 chars, < 2 pages).

## Shot fix (29 Oct, ~16:15): plain keeper race + keeper-loss cost
League loss 0-1 / 0-1 vs yash_hardhik: all 8 times their keeper got the ball it came from our shot (13-28 m, aimed at
the posts). Replaying our exact shot race on 169 real shots on target (all league + random replays): keeper can't reach
in time -> 75/76 scored; keeper reaches -> 18/93, however early. GK_DELAY 0 Brier 0.110, 1: 0.152, 2: 0.200, 3: 0.229.
Our traces also showed low-p shots chosen because v_turn at their box is ~0: added KEEPER_LOSS 0.18 (HELIOS scored from
9% of possessions begun in its own box x GOAL 2) when the first opponent to reach the ball is their keeper.
| Arm (6 each, laptop loaded) | vs HELIOS | other |
|---|---|---|
| GK_DELAY 3 (old final) | 0-1-5, 0-12 | |
| GK_DELAY 0 | 1-0-5, 2-13 | h2h vs old 1-3-2, 4-5; vs press 3-1-0, 4-1 |
| GK_DELAY 0 + KEEPER_LOSS 0.18 | **1-2-3, 3-7** | **h2h vs old 4-0-2, 7-4** |
Adopted both; also replaced `c.__dict__.update` in Model.child (a friend's checker bans `__dict__`).
