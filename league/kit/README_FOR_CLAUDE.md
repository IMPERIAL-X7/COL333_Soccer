# Setup guide for an AI coding assistant: join a private COL333 A3 bot league

You're helping a student connect their COL333 Assignment 3 soccer agent to a private league run by a friend.
The league host runs the simulator and a website. The student's **bot stays on the student's machine** and answers
the host's decision requests over HTTPS. Nothing is uploaded: no code, no files.

The student will give you two things from the host: the **league site URL** and the **shared password**. If
you don't have them yet, ask the student (they're only needed in step 7).

## Rules for you
- **Don't modify the student's agent** (`src/student/agent.py`) or any starter file. This kit only *adds*
  `tournament/server.py`, `tournament/requirements.txt` and `tools/tournament_selftest.py`.
- If the project already has `tournament/server.py`, compare it with the kit's copy (`diff`) and keep the kit's.
- The bot server must run for hours. Start it in **the student's own VS Code terminal**, not a background
  shell of yours that dies when your session ends. Give the student the exact command to paste.
- The port forwarding (step 5) and the site form (step 7) are done by the **student** in VS Code and in a
  browser. Walk them through it; you can't click VS Code's Ports panel.
- Treat the API token as a secret. Show it to the student once; never put it in a committed file.

## Steps

### 1. Find the project and its environment
- The project root is the folder that contains `src/student/agent.py`, `a3.py` and `idl/service.proto`.
- Use the same Python environment as the assignment (often `.venv/` or a conda env named `ai-a3`).
  Check: `python -c "import grpc, pyrusgeom; print('ok')"` in that environment.
- Generated gRPC stubs must exist at the root: `service_pb2.py` and `service_pb2_grpc.py`. If they're
  missing, run `./generate.sh` from the root.

### 2. Copy the kit in
From the unzipped kit folder, copy into the project root, keeping the paths:
```
tournament/server.py
tournament/requirements.txt
tools/tournament_selftest.py
```

### 3. Install the two extra packages
```
python -m pip install -r tournament/requirements.txt      # Flask and requests
```
If the venv has no pip (venvs made by `uv`), use `uv pip install --python <venv>/bin/python -r tournament/requirements.txt`.

### 4. Choose a token and test locally
Generate a token: `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
Start a **test** server on a spare port, then run the self-test against it:
```
python tournament/server.py --agent src/student/agent.py --class Agent1 --host 127.0.0.1 --port 5055 --token <TOKEN> &
python tools/tournament_selftest.py --url http://127.0.0.1:5055 --token <TOKEN>
```
The self-test must end with `RESULT : PASS`. It checks `/health`, token rejection, an on-ball and an off-ball
decision, and 4 players deciding at once. Report the "worst round trip". It should be well under 1000 ms;
the internet adds more on top. If it fails with an exception, show the student the server's output: usually the
agent raised an error, or a stub or package is missing. Then stop the test server (`kill %1`, or by PID).

### 5. Start the real server (in the student's terminal) and make it public
Have the student run this in a VS Code terminal, from the project root, with the venv active, and leave it running:
```
python tournament/server.py --agent src/student/agent.py --class Agent1 --port 5000 --token <TOKEN>
```
Then the student, in VS Code: **Ports** panel → **Forward a Port** → `5000` → right-click it →
**Port Visibility → Public** → copy the **Forwarded Address** (like `https://xxxx-5000.inc1.devtunnels.ms`).
Port 5000 taken? Use another port in both the command and the forward.

### 5b. Faster alternative (recommended): a direct P2P link with Tailscale
(Full step-by-step for the student, including sharing the laptop with the host: `TAILSCALE.md`.)
A VS Code tunnel relays every request through Microsoft's servers. That's ~300-500 ms per decision, so a match takes
~10 minutes and the bot gets cut off. If the league host has invited the student to their **Tailscale** network
(tailnet), use that instead: it's a direct, encrypted laptop-to-laptop link of a few ms.
1. The student installs Tailscale (https://tailscale.com/download) and signs in with the host's invite link.
2. Find the student's Tailscale IP: `tailscale ip -4` (it looks like `100.x.y.z`).
3. Run the bot server as in step 5 (it already listens on all interfaces); no port forwarding is needed.
4. In step 7, register the endpoint `http://100.x.y.z:5000` instead of the tunnel address.
If a firewall blocks it (e.g. `ufw` on Linux), allow port 5000 on the `tailscale0` interface only.
Test from the host's side: the host can open `http://100.x.y.z:5000/health`.

### 6. Verify the public URL
Open `<forwarded address>/health`. It must show `"status":"ok"` and `"protocol_version":1`. You can also run
the self-test against the public URL: `python tools/tournament_selftest.py --url <forwarded address> --token <TOKEN>`.
This shows the real round trip over the tunnel.

### 7. Register on the league site
The student opens the league site URL and signs in:
- **username:** their two names joined by one underscore, e.g. `aditi_rahul` (exactly one `_`)
- **password:** the shared password from the host

Then they fill in the **add your bot** form: the names, a version label (`v1`), the forwarded address
(without `/health`), the token, and the two confirmations. The site health-checks the bot before accepting it,
and the bot should then appear as *reachable*. To update the bot later (new agent version, or a new forwarded
address after a VS Code restart), restart the server if needed and submit the form again: the newest entry
replaces the old one.

## Troubleshooting
| Symptom | Fix |
|---|---|
| `ModuleNotFoundError: service_pb2` | run `./generate.sh` in the project root |
| `ModuleNotFoundError: flask` | step 3 in the *assignment* environment |
| `/health` works locally but not publicly | port visibility isn't **Public**, or the forward points to a different port |
| site says the token was rejected | the token in the form ≠ the `--token` the server is running with |
| bot shows unreachable later | the server stopped, or VS Code restarted and the forwarded address changed: resubmit the form |
| many cut-offs, very slow matches | the 1 s deadline includes the network round trip; switch from the VS Code tunnel to Tailscale (step 5b) |
