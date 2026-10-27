# Football Engine Match Site

Local preview and hosting notes for [`spec.md`](spec.md). The site uses the same simulator and remote-agent bridge as the COL333 round-robin assignment.

## What the host needs

- Python 3.10 or newer and outbound HTTPS access to Google Sheets API and registered bot endpoints.
- This repository contains the round-robin runner and its Python source dependencies. The host needs compatible simulator and proxy binaries; install these into `scripts/` before starting the site.
- A Google Cloud service account with the Sheets API enabled and **Editor** access to the private participant Sheet. The form appends new submissions.
- A persistent writable directory for `instance/` (SQLite state and replay files).
- A stable private `FLASK_SECRET_KEY` and, for public hosting, HTTPS through a reverse proxy.

## Google Sheets API setup

1. In Google Cloud Console, create or select a project and enable **Google Sheets API**.
2. Create a service account and download a JSON key. Store the key outside the repository with restricted file permissions.
3. Share the private spreadsheet with the service account's email address as an **Editor**. Viewer access is not enough because the bot submission form appends rows.
4. Configure the Sheet URL, including its tab `gid`, and credential path on the site host:

```bash
export GOOGLE_APPLICATION_CREDENTIALS="/secure/path/football-engine-service-account.json"
export BOT_SHEET_URL="https://docs.google.com/spreadsheets/d/SPREADSHEET_ID/edit?gid=TAB_ID#gid=TAB_ID"
```

The first row must contain the existing form headers for timestamp, participant name/pair, submission identifier, health confirmation, consent, public endpoint, and API token. The site reads the private Sheet and appends form submissions through the Sheets API. The sign-in username uses `name1_name2` from the Sheet's `NAME1_NAME2` column; for each normalized name pair, the newest response is the active endpoint. Do not put the service-account key or API tokens in this repository.

## Connect the match engine

The runner source is included in this repository. On a Linux x86-64 host, install the compatible simulator and proxy binaries from the `scripts/` directory:

```bash
cd scripts
./download-rcssserver.sh
chmod +x rcssserver/rcssserver
./download-proxy.sh
cd ..
```

The proxy downloader also installs the included formation files. Then point the app at this repository and its virtual environment:

```bash
export FOOTBALL_ENGINE_ROOT="$PWD"
export FOOTBALL_ENGINE_PYTHON="$PWD/.venv/bin/python"
```

The top-level `requirements.txt` includes the tournament runner's Python dependencies. Optional settings are `FOOTBALL_ENGINE_CONF`, `MATCH_TEAM_SIZE` (default `5`), `MATCH_HALF_TIME` (default `75` cycles), and `MATCH_MAX_SECONDS` (default `420`). The app calls `tournament.run.run_match`, validates the result, and copies the `.rcg` replay into its managed replay directory.

Custom and Elo have independent in-process workers and can run simultaneously, one running match per track, as long as they use different bots. Custom requests enter a persistent FIFO queue (up to 100 waiting matches), even while the track or selected bots are busy. The dashboard shows the current match and ordered waiting list; accepted requests return their queue position. Busy, reachable bots remain selectable and are labelled “Busy · will wait.” The queue head waits for any overlapping Elo match to finish, and new automatic Elo pairings skip every bot in the Custom queue. Atomic database transactions prevent either track from running a shared bot simultaneously. Queued matches recheck the current catalog and authenticated readiness before launch; failed checks mark that match failed and advance the queue. Run exactly one app process so startup recovery and worker ownership remain correct.

`MATCH_PORT` (default `6200`) is the base simulator port: Custom defaults to that port and Elo to base + 10 (`6210`). Override either with `MATCH_CUSTOM_PORT` or `MATCH_ELO_PORT`. Each simulator uses its base port and the following two UDP ports, so the two three-port ranges must not overlap; invalid configurations make the engine unavailable. Match IDs isolate replay and log filenames, and the runtime assigns separate local RPC ports to agents.

## Run locally

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cd scripts
./download-rcssserver.sh
chmod +x rcssserver/rcssserver
./download-proxy.sh
cd ..
export FOOTBALL_ENGINE_ROOT="$PWD"
export FOOTBALL_ENGINE_PYTHON="$PWD/.venv/bin/python"
export FLASK_SECRET_KEY="replace-with-a-long-random-secret"
python app.py
```

Open <http://127.0.0.1:5000>. If that port is occupied, set `PORT=5050` and open <http://127.0.0.1:5050>.

Demo sign-in: username `name1_name2` matching the Sheet's `NAME1_NAME2` column, password `iitd`. Names can include spaces; keep the underscore between the two names. The Custom slot lets you select both bots. The server automatically selects two random reachable bots for rated Elo matches; bot owners do not need to join a queue or approve each pairing. This shared-password sign-in is a convenience gate, not identity verification; anyone who knows it can sign in as any name pair.

## Replay downloads

After signing in, open **Replays**. **My replays** lists completed matches involving your normalized team pair and Custom fixtures requested by your session, even if you selected two other teams. Use **All shared replays** for the consented participant archive. Both views have Previous/Next pagination with 20 records per page, including older matches beyond the dashboard's recent feed. Click **DOWNLOAD .RCG** and open the file in a RoboCup replay viewer. Missing files are labelled unavailable rather than offering broken download links.

Requester identities are stored for newly queued Custom matches. Older matches still appear under My replays when your team participated, but historical requests made for two other teams have no saved requester identity; find those in All shared replays. These views are convenience filters, not private access controls: all signed-in participants can download shared replays, and the demo login does not verify identity.

## Host the site

On a Linux host, install requirements and run one Gunicorn worker behind the host's HTTPS reverse proxy:

```bash
gunicorn --workers 1 --threads 8 --bind 127.0.0.1:8000 app:app
```

Set `HOST=0.0.0.0` only when using `python app.py` directly behind the host firewall or reverse proxy. Set a stable `FLASK_SECRET_KEY`, mount `instance/` on persistent storage, and run one app process with one match worker per track. Keep the Sheet credential file outside the checkout and configure `GOOGLE_APPLICATION_CREDENTIALS`, `BOT_SHEET_URL`, `FOOTBALL_ENGINE_ROOT`, and `FOOTBALL_ENGINE_PYTHON` in the host's secret/environment settings. The simulator and proxy downloads are platform-specific; for a different platform, provide compatible binaries at the paths checked by `support/runtime/a3.py`.

No sample bots are inserted. The participant Sheet is reread automatically every minute, independently of bot health checks and matches. New registrations appear on the next successful refresh without restarting the site. The **Refresh bots** button also rereads the Sheet immediately. If Sheet access fails, the site retains the last known roster, shows a visible stale-catalog warning, and retries automatically; restore the service account's Editor access if Google denies permission. If no roster has loaded yet, the catalog stays empty and shows a setup error. Match controls remain unavailable until the engine is configured and both selected bots pass health and authenticated compatibility checks.

A bot is marked reachable only after both `/health` and `/v1/check` accept its bearer token and return `status: "ok"` with `protocol_version: 1`. Missing/rejected tokens and invalid protocol responses are marked incompatible; connection failures are unreachable. Redirects are not followed. If the token is rejected, update that team's latest Sheet entry with the token currently printed/configured by its running bot server, then refresh bot status. Restarting a bot server may generate a new token unless the same token is configured explicitly. Changed endpoints or tokens are rechecked rather than reusing cached reachability.
