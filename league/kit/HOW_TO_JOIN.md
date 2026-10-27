# Joining the private league: what each team needs

> Using Claude (or another AI assistant)? Give it this folder and say: *"Follow README_FOR_CLAUDE.md to set up
> my bot for the league."* Then do the VS Code port forwarding and the site form when it asks.

The league host runs the simulator and this website. **Your bot runs on your own laptop** and answers the
host's requests over the internet, the same way as in the class tournament. Your code is never uploaded:
only your bot's decisions leave your machine.

## What you need to provide
| # | What | Example / where it comes from |
|---|---|---|
| 1 | **Team username**: two names joined by one underscore | `aditi_rahul`, or `aditi_solo` if you're alone. No other underscores. |
| 2 | **Version label** for this bot | `v1`, `v2-fast` (letters, digits, `.`, `_`, `-`; up to 24 characters) |
| 3 | **Public endpoint URL** of your bot server | the VS Code *Forwarded Address* for port 5000, e.g. `https://abcd-5000.inc1.devtunnels.ms` |
| 4 | **API token** of your bot server | printed by `tournament/server.py` when it starts, or whatever you passed with `--token` |
| 5 | Confirmation that `<your URL>/health` shows `"status":"ok"` | open it in a browser |
| 6 | Consent | your bot plays remotely from your machine, and results and replays are visible to league members |

You'll get the **site address and shared password** from the host privately.

## Setup (about 5 minutes)
From your assignment project root, in the environment you use for the assignment:

1. Copy this kit's `tournament/` and `tools/` folders into your project root (next to `src/`).
2. Install: `python -m pip install -r tournament/requirements.txt`
3. Start your bot, with a token you choose so that it survives restarts:
   ```
   python tournament/server.py --agent src/student/agent.py --class Agent1 --port 5000 --token <make-up-a-long-random-string>
   ```
4. In VS Code: **Ports** view → **Forward a Port** → `5000` → right-click → **Port Visibility → Public** →
   copy the **Forwarded Address**. Check `<address>/health`.
   Optional check: `python tools/tournament_selftest.py --url <address> --token <your token>` should print `PASS`.
5. Open the league site, sign in with your team username and the shared password, and use the **add your bot**
   form with items 2–4. The site health-checks your bot before accepting it. To update your bot later, submit the
   form again: your newest entry replaces the old one.

**Faster (strongly recommended): Tailscale.** VS Code tunnels add ~300-500 ms to every decision, so your bot misses
the 1 s deadline and its players freeze. Follow **`TAILSCALE.md`** (10 minutes, once): share your laptop with the host
over Tailscale and register `http://<your 100.x.y.z address>:5000` instead. No port forwarding needed.

Keep the server and the port forward running whenever you want to play. If VS Code restarts, the forwarded address
may change: submit the form again with the new one.

## Notes
- Keep your token private. With your URL and token, anyone can query your bot's decisions.
- Each decision has a 1 s deadline that **includes the internet round trip**, so a slow connection can cost you
  cut-offs. Test on the network you'll actually use.
- The shared password is a convenience gate, not real identity checking: anyone with it can sign in under any
  team name. Only give it to people you trust.
