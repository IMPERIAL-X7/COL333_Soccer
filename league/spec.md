# Football Engine Match Site Specification

**Status:** Product decisions complete for version 1.

## Purpose

Provide a local or hosted web match desk for the existing COL333 RoboCup football engine. Participants can register remote bots, request custom matches, watch automatically scheduled Elo matches, view standings, and download match replay files. The site runs through the same simulator and remote-agent bridge used by the existing round-robin runner.

## Product decisions

- The site has two match tracks: **Custom match** and **Elo match**, each running at most one match at a time.
- Each track has its own server-side worker. Custom and Elo matches can run concurrently provided they share no bots. Atomic queued-to-running claims enforce this exclusion.
- Custom requests enter a persistent first-in, first-out queue with up to 100 waiting matches. Busy bots can be queued, but cannot run on both tracks simultaneously. New Elo pairings skip all queued or running Custom bots.
- The Elo slot automatically chooses two random eligible bots and queues their match. Bot owners do not join a queue or approve individual matches.
- Matches are bounded by a configurable wall-clock duration. The default maximum is 420 seconds.
- Custom matches do not affect ratings. Completed, validated Elo matches update both teams' ratings.
- Replays are server-stored `.rcg` files linked to the selected teams, match timestamp, mode, score, and status. Participants download the file and watch it in a compatible RoboCup replay viewer; the site does not play it in-page.
- The match engine is the existing `tournament.run.run_match` implementation from the round-robin assignment. No substitute or sample engine is used.

## Sign-in and access

The site uses a deliberately simple shared-password sign-in for the demonstration deployment; it does not verify a participant's identity or password ownership.

- Username format: `name1_name2`, matching the participant pair in the Sheet's `NAME1_NAME2` column. Each name may contain spaces; the underscore separates the two names.
- Password: `iitd`.
- A successful sign-in creates a server session. The dashboard, custom match requests, entry submission, and replay downloads require that session. Automatic ranked scheduling runs on the server and does not depend on a signed-in user.
- The browser displays the shared password as a demo credential. This is not suitable for a public production deployment without replacing it with real authentication.
- Sign-out clears the session. The session cookie is HTTP-only and SameSite Lax; the host should set a stable `FLASK_SECRET_KEY` so sessions remain valid through process restarts.

## Bot catalog and entry submission

The private participant Google Sheet remains the source of truth for bots. There are no sample bots and the site does not accept executable uploads. A bot record contains a display key, submission/version identifier, public endpoint, API token, health confirmation, and replay-sharing consent.

The **Submit bot** form is available after sign-in. Names are taken from the signed-in username and cannot be changed in the form. The participant enters a version label, endpoint, and API token, confirms the endpoint health and replay-sharing terms, then submits. The server checks the endpoint before appending a row to the same Sheet.

For every participant-name pair, the latest Sheet response is the only active bot endpoint. Pair order is normalized, so `name1_name2` and `name2_name1` refer to the same pair. The newest response timestamp determines the active row; if timestamps are unavailable or cannot be parsed consistently, sheet row order is used. An ineligible latest row is not replaced by an older endpoint. Existing participant-name rows remain keyed by their normalized names.

The participant Sheet is reread automatically every minute, independently of bot checks and match execution; manual refresh also rereads it immediately. Failures retain the last known roster with a visible stale-catalog warning and retry automatically. Background refresh exceptions must not permanently stop subsequent refreshes, and dead refresh threads are restarted on dashboard requests.

The site reads and appends Sheet rows with a Google service account. Share the private Sheet with that account as an **Editor**. Keep its JSON key outside the repository and set `GOOGLE_APPLICATION_CREDENTIALS` on the site host. The API token and endpoint remain server-side and are never included in dashboard JSON.

### Bot endpoint checks

- A bot's base endpoint must serve `GET /health` with JSON `status: "ok"` and `protocol_version: 1`.
- Every reachability check sends the bot's bearer token to `GET /health` and `POST /v1/check`. Both endpoints must return HTTP 200 with JSON `status: "ok"` and `protocol_version: 1`; redirects are not followed.
- The site shows **checking**, **reachable**, **unreachable**, or **incompatible** beside bots in the selectors and leaderboard. Checks run when the catalog is loaded, at least once per minute, on manual refresh, before storing a new entry, and before selecting a bot for a match.
- **Reachable** means both authenticated checks passed. Missing/rejected tokens and invalid protocol responses are **incompatible**; connection failures are **unreachable**. Custom requests also show an actionable error. Changing an endpoint or token resets its cached status to **checking** until the new credentials are verified.
- An unreachable or incompatible bot cannot be selected for a match. Endpoint addresses, tokens, and raw server errors are not returned to the browser.

## Match slots and queue

### Custom slot

- A signed-in participant selects two different reachable bots and adds a Custom match to the queue. Busy, reachable bots remain selectable with a “Busy · will wait” label. Submission verifies both bots' authenticated readiness.
- Accepted requests receive HTTP 202 with a match ID and waiting position. Up to 100 matches may wait; a full queue returns HTTP 409, including under concurrent submissions. The currently running match does not count toward that cap.
- Requests run in acceptance order. The queue head waits for any overlapping Elo match; later requests do not overtake it. Repeated bots can appear in sequential Custom requests.
- The dashboard shows the current Custom match and an ordered waiting list. The queue persists in SQLite, so closing the browser or restarting the site does not discard waiting matches.
- Before launch, the worker checks the current catalog and authenticated readiness again. Removed/unavailable bots cause that match to fail and the queue to advance.
- A valid result and replay are recorded, but ratings and leaderboard records are unchanged.

### Elo slot

- Whenever the Elo slot is free, its worker randomly selects two different eligible bots from the current catalog and queues their match, independently of Custom matches.
- Eligible bots must be reachable, pass the authenticated protocol check, and not already appear in a queued or running match.
- Pairing is automatic and non-consensual: bot owners do not opt in, choose an opponent, or need to be signed in for their bot to be selected.
- If fewer than two eligible bots are available, the Elo slot waits and tries again when catalog or match state changes.
- The browser shows the selected pair and whether the match is queued or running. It has no ranked bot selectors or join/leave controls.
- Each bot starts at rating 1000. Use K=32 and the standard Elo expected score formula. Calculate both rating changes from the pre-match ratings after a completed match with a valid score and replay.
- Invalid, failed, interrupted, or timed-out matches do not change ratings.

### Shared execution

- Queue admission and execution claims are atomic, with match records written to SQLite. Elo admission excludes all queued/running bot reservations; Custom admission may wait for an already accepted Elo match.
- Each worker claims only its own track's queued matches, in acceptance order. A visitor can leave the page without cancelling a match.
- Each track runs no more than one match at a time, for a maximum of two simultaneous matches. An atomic queued-to-running transition prevents shared bots from running on both tracks, including when admissions or claims race. Each match has a unique ID and retains its terminal state and error summary.
- Tracks use non-overlapping simulator port ranges, separate subprocesses, and match-ID-specific logs and replays. Completing or failing one match releases only its own slot and bots.
- A match that exceeds the configured wall-clock limit is stopped and marked timed out. Its partial engine log may be kept for operator diagnosis; it is not a completed replay.
- The visitor's Team 1 and Team 2 selection is retained in site records even if the engine changes its internal side assignment.

## Engine integration and configuration

The site adapter passes the selected bots' endpoints and tokens to `tournament.run.run_match` through server-side environment values. It uses the same engine checkout, simulator binaries, remote-agent bridge, replay validation, and result parsing as the round-robin assignment. Engine credentials and arguments are not exposed to the browser.

Local defaults are five players per team, 75 cycles per half, and a 420-second wall-clock cap. The host can configure `FOOTBALL_ENGINE_ROOT`, `FOOTBALL_ENGINE_PYTHON`, `FOOTBALL_ENGINE_CONF`, `MATCH_TEAM_SIZE`, `MATCH_HALF_TIME`, `MATCH_MAX_SECONDS`, `MATCH_PORT`, `MATCH_CUSTOM_PORT`, `MATCH_ELO_PORT`, `HOST`, and `PORT`. `MATCH_PORT` defaults to 6200; Custom defaults to this base and Elo to base + 10. Each track uses its configured port and the next two UDP ports, and overlapping or out-of-range configurations are rejected.

## Leaderboard, history, and replay files

- The leaderboard shows bot rank, display name, reachability, win-draw-loss record, and Elo rating.
- Recent accepted matches show their mode, selected teams, score when available, status, timestamp, and replay download when a valid replay exists.
- Every accepted match has a persistent server record, including unsuccessful matches. Completed replay files are copied into the site's managed replay directory and named by match ID.
- The replay archive defaults to **My replays**: completed matches involving either side of the normalized signed-in pair, plus Custom fixtures requested by that pair. Requester identity is recorded from the server session for new requests; historical matches without it remain discoverable by participating team or in the shared archive.
- **All shared replays** shows the consented participant archive. Both views are paginated with 20 records per page and Previous/Next controls, independent of the 12-match recent dashboard feed.
- Replay downloads are served as attachments through a controlled route and require sign-in. Only completed matches with an existing file inside the managed replay directory receive download links; missing files are shown as unavailable. Non-completed matches and external paths are not downloadable.
- My replays is a convenience filter, not an ownership restriction. All signed-in participants retain access to shared replay files; the shared-password login does not establish real identity.
- Match records and replay files survive browser refreshes and site process restarts. A match found running at process startup is marked interrupted and does not affect Elo.

## Screens and interactions

1. **Sign-in:** username and shared password form with input guidance.
2. **Match desk:** the Custom card has two bot selectors; the Elo card shows the server-selected random pair and its queue or running state, with no participant controls. Both show independent slot state, pending matches, and engine readiness.
3. **Bot catalog:** rating and reachability in the leaderboard, with manual status refresh and last catalog refresh time.
4. **Submit bot:** version, endpoint, token, health confirmation, and consent form for the signed-in entry pair.
5. **Replay archive:** paginated My replays and All shared replays views with `.rcg` attachment downloads.

## Operational and security requirements

- The host needs outbound access to Google Sheets API and participant bot endpoints, plus access to the round-robin engine checkout and simulator binaries.
- Run both in-process track workers in a single site process. Configure `HOST=0.0.0.0` only behind an appropriate host firewall or reverse proxy; terminate public traffic with HTTPS.
- Use a stable, private `FLASK_SECRET_KEY`. Never commit Google credentials, API tokens, private logs, or the SQLite database.
- Validate selected bot IDs against the server's current catalog. Do not accept browser-supplied commands or executable paths.
- Show actionable setup and match errors without returning secrets or internal paths to participants.

## Acceptance criteria

1. The home page requires the specified demo sign-in and accepts a pair of distinct names separated by an underscore.
2. A signed-in participant can append a new bot entry to the private Sheet, and the site verifies health and authenticated protocol compatibility before storing it.
3. For the same normalized participant-name pair, only the latest submitted endpoint is exposed as the active bot.
4. The site displays live reachability state for registered bots and prevents selection of bots that fail the required checks.
5. Custom accepts up to 100 waiting manually selected pairs, including busy bots, and executes them in FIFO order. Elo randomly selects two eligible, unreserved bots without owner opt-in. Both tracks can run concurrently on separate simulator ports, but no bot runs on both tracks simultaneously; racing requests cannot bypass this exclusion.
6. Custom results do not affect Elo. Valid Elo results update ratings with K=32; failed results do not.
7. Matches use the existing round-robin simulator integration, stop at the configured maximum runtime, and record terminal status.
8. A completed match record maps the selected Team 1, Team 2, timestamp, mode, score, and status to a downloadable `.rcg` file. Participants can page through My replays (participated in or newly requested) and All shared replays, including matches older than the recent dashboard feed.
9. Catalog endpoint URLs and API tokens remain server-side, and the site starts with no sample bots.
10. Match history and replay files persist across browser refreshes and application restarts.
