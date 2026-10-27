# Live peer client — Linux x86_64

This is the public trusted engine + upgraded participant wrapper. Peer Custom
results are UNVERIFIED and UNRATED. No private student bot is included; agent.py
is an intentionally inert example. Keep your own agent and registered token.

Use Python 3.11 on Linux x86_64 with glibc (Debian 12/Ubuntu 22.04 or newer).
Create a virtual environment and explicitly install requirements.txt with pip.
Then run `python tournament/server.py --help` for the retained normal flags and
`--peer --team NAME1_NAME2`. Add your existing `--agent /path/to/agent.py` and
class, host, port and token settings. The wrapper reads engine_sha256 from the
local public client-manifest.json and persists identity under its state directory.
Never share the owner-only state directory or tokens. Enrollment requires the
actual existing registered token, not a username login cookie. Nothing here
silently downloads code, runs installer scripts or opens an inbound runner port.
The bot's existing public HTTPS tunnel still exposes normal and peer SDK routes.

The runner checks file bytes against engine-manifest.json and repairs a missing
or extra executable bit before enrollment, so a normal unzip is enough. Do not
edit bundled files: a byte change is still rejected. SHA256(canonical engine-manifest.json) is the engine
identity; client-manifest.json pins that digest locally. It is not a replacement
for verifying the ZIP via the tournament's trusted distribution channel. The
allowlist is recorded in engine-manifest.json, including each binary's SHA256.

macOS / Windows: native engines are not supplied. Docker Desktop with Linux
amd64 emulation can use the included Dockerfile (build locally after review).
Mount your agent directory read-only and a private persistent state directory,
forward only your configured bot HTTP port, and supply existing CLI flags.
Example: `docker build --platform linux/amd64 -t football-peer .`
Then `docker run --init --platform linux/amd64 -p 5000:5000
-v "$PWD/my-agent:/agent:ro" -v "$PWD/peer-state:/state" football-peer
--peer --team NAME1_NAME2 --agent /agent/agent.py --state-dir /state --host 0.0.0.0`.
Docker requires explicit image/package downloads; the client itself never fetches
or executes remote scripts. No Docker image or live simulator match was tested
as part of this distribution build. Ports for simulators stay container-local.

Runtime provenance: RoboCup rcssserver 19.0.0 and CLSFramework soccer-simulation-
proxy 1.1.3, from the already installed extracted public release artifacts.
https://github.com/CLSFramework/rcssserver/releases/tag/19.0.0
https://github.com/CLSFramework/soccer-simulation-proxy/releases/tag/1.1.3
Sources are the public assignment harness/framework, not student submissions.
Only sample_player/sample_coach ELF binaries and their named shared libraries,
fixed proxy configuration, formation data, public Python modules and wrapper
are included. No FUSE/AppImage extraction, private bot, credentials, logs, browser
viewer, downloads, central app, database, .env or service configuration is shipped.
The host supplies glibc, libgcc_s, libm and libpthread (Docker base has them).

New local state and new central enrollments default to THREE concurrent matches.
Set `--local-max-matches N` (1..16) to your own final ceiling, e.g. 1 on a small
machine. Effective admission is min(server policy, your local ceiling): no remote
setting can raise your ceiling. Your choice is persisted privately and reused on
later starts. V1 did not persist this flag: repeat any explicit v1 choice when
upgrading. Drain/stop before restarting to change your local choice. Existing
explicit central policies are retained, not silently raised.

Several disjoint Custom games may run at once, including other teams' fixtures.
The dashboard shows every active pair, preparing/running phase and UNVERIFIED /
UNRATED identity separately from waiting requests. The oldest available fixture
starts next, not strict FIFO: offline/unenrolled or occupied bots and offline/full
runners do not prevent later eligible pairs from starting. Blocked requests stay
queued. Both actual SDKs must be reachable/current; no bot plays overlapping games.

Control polling remains independent while running/uploading/draining. Lower caps
drain; fencing, lost control freshness and fixed deadlines cancel contained process
groups and reap children. Completed workspace payloads are removed; a small
non-secret tombstone prevents replaying an old assignment after restart. Proof
counters are capability-wide SQLite allocations, not per-player counters. Exact
network retries keep the same signed body/sequence for the SDK response cache.
