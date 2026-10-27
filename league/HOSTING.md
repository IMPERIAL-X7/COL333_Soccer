# Hosting the private league (for us)

`league/` is a copy of the friend's "Football Engine Match Site", changed for a private league:
- **Local registry instead of Google Sheets**: `BOT_REGISTRY_CSV=league/instance/registry.csv`. The site's
  add-your-bot form appends to it, and the newest row per team wins. You can also edit the CSV by hand.
  (Without `BOT_REGISTRY_CSV` the original Sheets code path is unchanged.)
- **Shared password from `SITE_PASSWORD`**: no more hardcoded `iitd`, and the login page no longer displays it.
- Engine binaries are symlinks to our extracted `scripts/rcssserver` and `scripts/proxy`.

## Start
```
cd league
../.venv/bin/python start_league.py
```
It prints the site address (`http://127.0.0.1:5050`) and the password. Secrets are kept in
`league/instance/secrets.json` (gitignored, mode 600), so they stay the same across restarts. The launcher
also starts our 5 submission variants as bots `imperial_<variant>` on ports 5101–5105 and registers them.

To let friends in: VS Code **Ports** → forward `5050` → **Port Visibility → Public** → send them the
Forwarded Address and the password privately, along with `FRIENDS.md` and the two `tournament/` files.

## What the site does
- **Custom**: anyone signed in picks two bots. Requests wait in a FIFO queue (max 100).
- **Elo** (off by default): with `ELO_ENABLED=1` the site also plays rated matches by itself, pairing two random idle
  bots non-stop, and shows an Elo leaderboard. Off, the page shows a plain "Registered bots" list instead.
- **Replays** page: **WATCH ▶** plays a match in the browser (converted on first view); **DOWNLOAD .RCG** saves it.
  Matches that overran `MATCH_MAX_SECONDS` (1800 s by default in the launcher) keep a partial replay, marked TIMED OUT.
- **Parallel matches:** up to `CUSTOM_LANES` (default 3) Custom matches run at once. Each lane takes the earliest
  queued match whose two bots are both idle, so **a bot never plays two matches at once**, and a busy bot doesn't block
  matches between other teams. The lanes use simulator ports 6200, 6250, 6300 (50 apart, because each match's proxies
  also open a debug port at +32). Each match needs 2–3 CPU cores, so 3 lanes suits a 12-core laptop; set
  `CUSTOM_LANES=2 ../.venv/bin/python start_league.py` on a smaller machine.

## Load and security
- Each match uses 2–3 CPU cores on this laptop. Stop the league (Ctrl-C) before running our own timing-sensitive
  batches.
- The site makes HTTP requests to whatever endpoint URLs are registered (including `localhost` ones; that's how
  our own bots work). That's fine with trusted friends; don't open it to strangers.
- The shared password doesn't verify who someone is. Treat the league as trusted-friends-only.
