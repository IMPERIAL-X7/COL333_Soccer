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
