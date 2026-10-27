const stateUrl = "/api/state";
let latestState = null;
let replayPage = 1;
let replayHasMore = false;
let replayRequest = 0;

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, character => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;"
  })[character]);
}

function statusLabel(status) {
  if (status === "reachable") return "Reachable";
  if (status === "unreachable") return "Unreachable";
  if (status === "incompatible") return "Incompatible";
  return "Checking";
}

function statusClass(status) {
  if (status === "reachable") return "green";
  if (status === "unreachable" || status === "incompatible") return "red";
  return "amber";
}

function initials(name) {
  return name.split(/\s+/).slice(0, 2).map(part => part[0] || "").join("").toUpperCase();
}

function renderSelectOptions(bots, selectedId) {
  if (!bots.length) return '<option value="">No registered bots found</option>';
  const placeholder = '<option value="">Select a bot</option>';
  return placeholder + bots.map(bot => {
    const disabled = bot.status !== "reachable" ? " disabled" : "";
    const selected = bot.id === selectedId ? " selected" : "";
    const label = `${bot.name} · ${bot.rating} Elo · ${bot.busy ? "Busy · will wait" : statusLabel(bot.status)}`;
    return `<option value="${escapeHtml(bot.id)}"${selected}${disabled}>${escapeHtml(label)}</option>`;
  }).join("");
}

function renderBotRows(bots) {
  const body = document.getElementById("leaderboard-body");
  if (!bots.length) {
    body.innerHTML = '<tr><td colspan="5" class="empty-row">No eligible bots are available in the participant sheet.</td></tr>';
    return;
  }
  body.innerHTML = bots.slice(0, 8).map((bot, index) => {
    const status = escapeHtml(bot.status);
    return `<tr>
      <td class="rank-cell">${String(index + 1).padStart(2, "0")}</td>
      <td><span class="bot-cell"><span class="bot-avatar">${escapeHtml(initials(bot.name))}</span>${escapeHtml(bot.name)}</span></td>
      <td><span class="reachability"><i class="status-dot ${statusClass(bot.status)}"></i>${escapeHtml(statusLabel(bot.status))}</span></td>
      <td>${bot.wins}-${bot.draws}-${bot.losses}</td>
      <td class="rating-cell">${bot.rating}</td>
    </tr>`;
  }).join("");
}

function updateForm(form, bots, engineAvailable) {
  const first = form.elements.team1;
  const second = form.elements.team2;
  const firstValue = first.value;
  const secondValue = second.value;
  first.innerHTML = renderSelectOptions(bots, firstValue);
  second.innerHTML = renderSelectOptions(bots, secondValue);
  const byId = new Map(bots.map(bot => [bot.id, bot]));
  const firstBot = byId.get(first.value);
  const secondBot = byId.get(second.value);
  const summary = form.querySelector("[data-summary]");
  const button = form.querySelector("button");
  if (firstBot && secondBot) {
    summary.textContent = `${firstBot.name} (${firstBot.rating})  vs  ${secondBot.name} (${secondBot.rating})`;
  } else {
    summary.textContent = "Choose two reachable bots to preview the fixture.";
  }
  const botsReachable = firstBot?.status === "reachable" && secondBot?.status === "reachable";
  const botsBusy = firstBot?.busy || secondBot?.busy;
  button.disabled = !engineAvailable || !botsReachable || firstBot.id === secondBot.id;
  if (!engineAvailable) button.title = "The match engine is not connected yet";
  else if (!botsReachable) button.title = "Both selected bots must be reachable";
  else if (botsBusy) button.title = "This match will wait until both bots are free";
  else button.title = "Add this match to the Custom queue";
}

function renderCustomQueue(state) {
  const list = document.getElementById("custom-queue-list");
  if (!list) return;
  const queued = (state.queue || []).filter(match => match.mode === "custom");
  // older servers only report one match per slot
  const single = state.slots?.custom?.match;
  const running = state.running || (single?.status === "running" ? [single] : []);
  const lanes = state.lanes || 1;
  const current = document.getElementById("custom-current");
  if (running.length) {
    current.innerHTML = `Playing now (${running.length} of ${lanes} lanes):` + running.map(match =>
      `<br>▶ ${escapeHtml(match.team1)} vs ${escapeHtml(match.team2)}`).join("");
  } else {
    current.textContent = queued.length ? "Next match is waiting for both bots to be free." : "No Custom match running.";
  }
  document.getElementById("custom-queue-count").textContent = `${queued.length} match${queued.length === 1 ? "" : "es"} waiting`;
  list.innerHTML = queued.map(match => `<li>${escapeHtml(match.team1)} vs ${escapeHtml(match.team2)}</li>`).join("");
}

function renderRankedMatch(state, bots) {
  const slot = state.slots?.elo || { state: "free", match: null };
  const active = slot.match;
  const last = (state.matches || []).find(match => match.mode === "elo" && match.status === "completed");
  const shown = active || last;
  let first = document.getElementById("elo-team1");
  let second = document.getElementById("elo-team2");
  let status = document.getElementById("elo-status");
  if (!first || !second || !status) {
    const card = document.querySelector(".ranked-card");
    if (!card) return;
    const panel = document.createElement("div");
    panel.className = "ranked-match";
    panel.setAttribute("aria-live", "polite");
    panel.innerHTML = '<div class="ranked-pair"><div class="ranked-team"><span class="team-side side-one">1</span><strong id="elo-team1"></strong></div><span class="ranked-versus">VS</span><div class="ranked-team"><span class="team-side side-two">2</span><strong id="elo-team2"></strong></div></div><div class="selected-bots" id="elo-status"></div>';
    const oldForm = card.querySelector('.match-form[data-mode="elo"]');
    if (oldForm) oldForm.replaceWith(panel);
    else card.querySelector(".slot-title-row")?.after(panel);
    first = document.getElementById("elo-team1");
    second = document.getElementById("elo-team2");
    status = document.getElementById("elo-status");
  }
  if (!first || !second || !status) return;
  first.textContent = shown?.team1 || "Random reachable bot";
  second.textContent = shown?.team2 || "Random reachable bot";

  if (active?.status === "running") {
    status.textContent = "Match running · the result will update both bots’ Elo ratings.";
  } else if (active?.status === "queued") {
    status.textContent = "Random pair selected · waiting for the match engine.";
  } else if (last) {
    status.textContent = `Last result: ${last.score1}–${last.score2}. The server selects the next random pair automatically.`;
  } else if (!state.engine.available) {
    status.textContent = "The match engine is offline. The slot will start automatically when it is ready.";
  } else if (bots.filter(bot => bot.status === "reachable" && !bot.busy).length < 2) {
    status.textContent = "Waiting for at least two reachable bots not reserved for another match.";
  } else {
    status.textContent = "The server is selecting the next random pair.";
  }
}

function formatTime(value) {
  if (!value) return "Not checked yet";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Recently checked";
  return `Checked ${date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
}

function renderState(state) {
  latestState = state;
  const bots = state.bots || [];
  const count = document.getElementById("catalog-count");
  count.innerHTML = `${bots.length} <small>bots</small>`;
  const catalogNote = document.getElementById("catalog-note");
  catalogNote.textContent = state.catalog.message || "Catalog current";
  const catalogAlert = document.getElementById("catalog-alert");
  if (state.catalog.status === "error" || state.catalog.status === "stale") {
    catalogAlert.hidden = false;
    catalogAlert.textContent = state.catalog.status === "stale"
      ? `Showing the last known roster. ${state.catalog.message}. Retrying automatically.`
      : state.catalog.message;
  } else {
    catalogAlert.hidden = true;
  }
  document.getElementById("engine-status").innerHTML = state.engine.available
    ? '<i class="status-dot green"></i> READY'
    : '<i class="status-dot muted"></i> OFFLINE';
  document.getElementById("engine-note").textContent = state.engine.message;
  document.getElementById("runner-footnote").textContent = state.engine.available
    ? "Existing round-robin simulator connected"
    : "Match runner not connected";
  document.getElementById("last-refresh").textContent = formatTime(state.catalog.checked_at);
  document.querySelectorAll('.match-form[data-mode="custom"]').forEach(form => {
    updateForm(form, bots, state.engine.available);
  });
  renderRankedMatch(state, bots);
  renderCustomQueue(state);
  renderBotRows(bots);
  const statuses = bots.reduce((counts, bot) => {
    counts[bot.status] = (counts[bot.status] || 0) + 1;
    return counts;
  }, {});
  const reachable = statuses.reachable || 0;
  document.querySelectorAll(".slot-card").forEach(card => {
    const mode = card.classList.contains("custom-card") ? "custom" : "elo";
    const slot = state.slots[mode] || { state: "free" };
    const label = slot.state === "running" ? "RUNNING"
      : slot.state === "queued" ? "QUEUED"
      : "SLOT FREE";
    const tone = slot.state === "running" || slot.state === "free" ? "green" : "amber";
    card.querySelector(".slot-state").innerHTML = `<i class="status-dot ${tone}"></i> ${label}`;
  });
  if (state.catalog.status === "loading") catalogNote.textContent = "Connecting to Google Sheet";
  else if (state.catalog.status === "ready") {
    catalogNote.textContent = `${reachable} reachable · ${bots.length} registered`;
  }
  document.querySelector(".queue-indicator b").textContent = `${(state.queue || []).length} pending`;
  document.getElementById("active-count").textContent = Object.values(state.slots)
    .filter(slot => slot.state === "running").length;
}

function renderReplays(matches) {
  const panel = document.querySelector(".replay-panel");
  const empty = panel.querySelector(".replay-empty");
  const footer = panel.querySelector(".replay-footer");
  const available = matches.filter(match => match.replay_url).length;
  panel.querySelector(".archive-count").textContent = `${available} FILE${available === 1 ? "" : "S"}`;
  if (!matches.length) {
    empty.hidden = false;
    panel.querySelectorAll(".replay-item").forEach(item => item.remove());
    return;
  }
  empty.hidden = true;
  panel.querySelectorAll(".replay-item").forEach(item => item.remove());
  const list = document.createElement("div");
  list.className = "replay-list replay-item";
  list.innerHTML = matches.map(match => `
    <div class="replay-row">
      <div class="replay-teams"><strong>${escapeHtml(match.team1)}</strong><span>${match.status === "timed_out" ? "– : –" : `${match.score1} : ${match.score2}`}</span><strong>${escapeHtml(match.team2)}</strong></div>
      <div class="replay-meta"><span>${match.mode === "elo" ? "ELO RANKED" : "CUSTOM"}${match.status === "timed_out" ? " · TIMED OUT · PARTIAL" : ""} · ${formatTime(match.ended_at)}</span>${match.replay_url ? `<a href="${escapeHtml(match.replay_url.replace("/replays/", "/watch/"))}" target="_blank" rel="noopener">WATCH ▶</a> · <a href="${escapeHtml(match.replay_url)}" download>DOWNLOAD .RCG ↗</a>` : "<span>Replay file unavailable</span>"}</div>
    </div>`).join("");
  footer.before(list);
}

async function loadReplays() {
  const requestId = ++replayRequest;
  const scopeControl = document.getElementById("replay-scope");
  if (!scopeControl) return;
  const scope = scopeControl.value;
  document.getElementById("replay-previous").disabled = true;
  document.getElementById("replay-next").disabled = true;
  try {
    const response = await fetch(`/api/replays?scope=${scope}&page=${replayPage}`, { cache: "no-store" });
    if (!response.ok) throw new Error("Could not load replay history");
    const result = await response.json();
    if (requestId !== replayRequest) return;
    replayHasMore = result.has_more;
    renderReplays(result.matches);
    document.getElementById("replay-page").textContent = `Page ${result.page}`;
    document.getElementById("replay-note").textContent = "Download .rcg files to watch in a RoboCup replay viewer.";
  } catch (error) {
    if (requestId === replayRequest) document.getElementById("replay-note").textContent = error.message;
  } finally {
    if (requestId === replayRequest) {
      document.getElementById("replay-previous").disabled = replayPage <= 1;
      document.getElementById("replay-next").disabled = !replayHasMore;
    }
  }
}

async function loadState() {
  try {
    const response = await fetch(stateUrl, { cache: "no-store" });
    if (response.status === 401) {
      document.getElementById("site-shell").hidden = true;
      document.getElementById("auth-screen").hidden = false;
      return;
    }
    if (!response.ok) throw new Error("Could not load site state");
    renderState(await response.json());
    await loadReplays();
  } catch (error) {
    document.getElementById("catalog-note").textContent = "Site API unavailable";
    showToast(error.message);
  }
}

async function loadSession() {
  try {
    const response = await fetch("/api/auth/session", { cache: "no-store" });
    const current = await response.json();
    document.getElementById("site-shell").hidden = !current.authenticated;
    document.getElementById("auth-screen").hidden = current.authenticated;
    if (current.authenticated) {
      replayPage = 1;
      document.getElementById("replay-scope").value = "mine";
      document.getElementById("signed-in-user").textContent = current.username;
      document.querySelector('#entry-form [name="name1"]').value = current.name1;
      document.querySelector('#entry-form [name="name2"]').value = current.name2;
      await loadState();
    }
  } catch (error) {
    document.getElementById("login-error").textContent = "Could not connect to the site";
  }
}

let toastTimeout;
function showToast(message) {
  const toast = document.querySelector(".toast");
  toast.textContent = message;
  toast.classList.add("show");
  clearTimeout(toastTimeout);
  toastTimeout = setTimeout(() => toast.classList.remove("show"), 4200);
}

document.querySelectorAll(".match-form").forEach(form => {
  form.addEventListener("change", () => {
    if (latestState && form.dataset.mode === "custom") updateForm(form, latestState.bots || [], latestState.engine.available);
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const body = {
      mode: "custom",
      team1: form.elements.team1.value,
      team2: form.elements.team2.value
    };
    try {
      const response = await fetch("/api/matches", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body)
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Could not submit custom match");
      showToast(result.queue_position ? `Custom match queued at position ${result.queue_position}` : "Custom match accepted; starting shortly");
      await loadState();
    } catch (error) {
      showToast(error.message);
      loadState();
    }
  });
});

document.getElementById("login-form").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const error = document.getElementById("login-error");
  error.textContent = "";
  try {
    const response = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        username: form.elements.username.value.trim(),
        password: form.elements.password.value
      })
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Sign-in failed");
    form.elements.password.value = "";
    await loadSession();
  } catch (error) {
    document.getElementById("login-error").textContent = error.message;
  }
});

document.getElementById("replay-scope").addEventListener("change", () => {
  replayPage = 1;
  replayHasMore = false;
  loadReplays();
});
document.getElementById("replay-previous").addEventListener("click", () => {
  if (replayPage > 1) {
    replayPage--;
    loadReplays();
  }
});
document.getElementById("replay-next").addEventListener("click", () => {
  if (replayHasMore) {
    replayPage++;
    loadReplays();
  }
});

document.getElementById("logout-button").addEventListener("click", async () => {
  replayRequest++;
  await fetch("/api/auth/logout", { method: "POST" });
  document.getElementById("site-shell").hidden = true;
  document.getElementById("auth-screen").hidden = false;
});

document.getElementById("entry-open").addEventListener("click", () => {
  const form = document.getElementById("entry-form");
  form.elements.name1.value = form.elements.name1.value || "";
  document.getElementById("entry-error").textContent = "";
  document.getElementById("entry-dialog").showModal();
});

document.getElementById("entry-close").addEventListener("click", () => {
  document.getElementById("entry-dialog").close();
});

document.getElementById("entry-form").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector('button[type="submit"]');
  const error = document.getElementById("entry-error");
  error.textContent = "";
  button.disabled = true;
  try {
    const response = await fetch("/api/entries", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name1: form.elements.name1.value,
        name2: form.elements.name2.value,
        submission_id: form.elements.submission_id.value.trim(),
        endpoint: form.elements.endpoint.value.trim(),
        token: form.elements.token.value,
        health_confirmation: form.elements.health_confirmation.checked,
        consent: form.elements.consent.checked
      })
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Entry submission failed");
    form.reset();
    await loadSession();
    document.getElementById("entry-dialog").close();
    showToast(result.message);
    await loadState();
  } catch (error) {
    document.getElementById("entry-error").textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

document.getElementById("refresh-bots").addEventListener("click", async event => {
  const button = event.currentTarget;
  button.disabled = true;
  button.textContent = "↻ Checking…";
  try {
    const response = await fetch("/api/bot-status/refresh", { method: "POST" });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Could not refresh bot status");
    renderState(result);
  } catch (error) {
    showToast(error.message);
  } finally {
    button.disabled = false;
    button.textContent = "↻ Refresh bots";
  }
});

loadSession();
setInterval(() => {
  if (!document.getElementById("site-shell").hidden) loadState();
}, 10000);

function setActiveNav(sectionId) {
  document.querySelectorAll(".nav-link").forEach(link => {
    link.classList.toggle("active", link.hash === `#${sectionId}`);
  });
}
document.querySelectorAll(".nav-link").forEach(link => {
  link.addEventListener("click", () => setActiveNav(link.hash.slice(1)));
});
window.addEventListener("hashchange", () => setActiveNav(location.hash.slice(1) || "match-room"));
setActiveNav(location.hash.slice(1) || "match-room");
