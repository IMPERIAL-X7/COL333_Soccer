# Faster league matches with Tailscale (≈ 10 minutes, once)

**Why:** every decision your bot makes must reach the league host and come back within **1 second**. A VS Code
tunnel routes each one through a relay server (300–500 ms each way), so bots miss the deadline, their players
freeze, and matches crawl. Tailscale connects the host's laptop **directly** to yours (a few ms), so your bot
gets nearly the whole second to think.

You'll **share your own laptop with the host**. Each player keeps their own free Tailscale account; nobody
joins anyone else's network, and the host can reach **only** your shared laptop.

---

## For each player (you)

### 1. Install Tailscale and sign in
- **Linux:** `curl -fsSL https://tailscale.com/install.sh | sh` then `sudo tailscale up`, and open the printed link.
- **Mac / Windows:** install from https://tailscale.com/download, open it, and sign in.

Sign in with any account (Google, GitHub, Microsoft). It's free.

### 2. Find your Tailscale address
- Linux / Mac terminal: `tailscale ip -4`
- Or the Tailscale app / https://login.tailscale.com/admin/machines → your laptop → the address `100.x.y.z`.

### 3. Share your laptop with the host
1. Open https://login.tailscale.com/admin/machines.
2. Find **your laptop** → click the **⋯** menu → **Share…**.
3. Enter the **host's email** (ask the host which address they signed in to Tailscale with) → **Share**.
   (Or choose *copy share link* and send the link to the host privately.)
4. The host accepts the invite. After that, your laptop appears in the host's Tailscale too, with the same `100.x.y.z`.

### 4. Run your bot (as before)
From your assignment folder, with the kit's `tournament/server.py`:
```
python tournament/server.py --agent src/student/agent.py --class Agent1 --port 5000 --token <your-token>
```
It already listens on all network interfaces, so Tailscale reaches it. **No VS Code port forwarding is needed.**

If you have a firewall (`ufw` on Linux), allow the port **on Tailscale only**:
`sudo ufw allow in on tailscale0 to any port 5000 proto tcp`
On Mac/Windows, click **Allow** if the system asks about Python accepting connections.

### 5. Register the new address on the league site
Sign in to the league site → **add your bot** → endpoint **`http://100.x.y.z:5000`** (your Tailscale address from
step 2, with `http://`), the same token, a new version label (e.g. `v2-ts`) → submit.
The site checks your bot right away; it should show as **reachable**.

Keep the bot running and the laptop awake while you want to play. Your `100.x` address stays the same, so you
only do steps 1–3 and 5 once.

### Quick check
Ask the host to open `http://100.x.y.z:5000/health` (it should say `"status":"ok"`). If it doesn't:
the share wasn't accepted yet, the bot isn't running, or a firewall is blocking port 5000.

---

## For the host (the person running the league site)

1. **Install Tailscale** and sign in, the same as step 1 above (`curl -fsSL https://tailscale.com/install.sh | sh`,
   then `sudo tailscale up`).
2. **Tell your friends the email** you signed in to Tailscale with, so they can share their laptops with it.
3. **Accept each share invite.** It arrives by email, or open the share link a friend sends you. Their laptops then
   appear at https://login.tailscale.com/admin/machines under **Shared with you**.
4. **Check a friend's bot:** `curl http://100.x.y.z:5000/health` should print `"status":"ok"`.
5. Nothing else changes. The league site itself can stay on the VS Code tunnel (only bot traffic needs to be
   fast), and the league engine connects to `http://100.x.y.z:5000` over Tailscale automatically.

Matches against a bot on Tailscale should then take ~2–3 minutes, with no frozen players.
