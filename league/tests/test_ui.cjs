const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../static/app.js"), "utf8");

function element() {
  return {
    value: "", textContent: "", innerHTML: "", hidden: false, disabled: false,
    listeners: {},
    addEventListener(name, handler) { this.listeners[name] = handler; },
  };
}

async function ui() {
  const elements = new Map();
  const get = id => {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  };
  const replayNodes = [];
  const footer = get("footer");
  footer.before = node => replayNodes.push(node);
  const panel = {
    querySelector: selector => get(selector),
    querySelectorAll: () => replayNodes,
  };
  get(".replay-footer").before = footer.before;
  const context = vm.createContext({
    document: {
      getElementById: get,
      querySelectorAll: () => [],
      querySelector: selector => selector === ".replay-panel" ? panel : get(selector),
      createElement: () => {
        const node = element();
        node.remove = () => replayNodes.splice(replayNodes.indexOf(node), 1);
        return node;
      },
    },
    window: { addEventListener() {} },
    location: { hash: "" },
    setInterval() {}, setTimeout() {}, clearTimeout() {},
    fetch: async () => ({ ok: true, json: async () => ({ authenticated: false }) }),
  });
  vm.runInContext(source, context);
  await new Promise(resolve => setImmediate(resolve));
  return { context, get, replayNodes, run: code => vm.runInContext(code, context) };
}

const bots = [
  { id: "a", name: "A <script>", status: "reachable", rating: 1000, busy: true },
  { id: "b", name: "B", status: "reachable", rating: 1000, busy: false },
  { id: "c", name: "C", status: "unreachable", rating: 1000, busy: false },
];

function fixture() {
  const button = element();
  const summary = element();
  return {
    elements: { team1: { value: "a" }, team2: { value: "b" } },
    querySelector: selector => selector === "button" ? button : summary,
    button,
  };
}

test("busy reachable bots remain selectable, unavailable bots do not", async () => {
  const view = await ui();
  view.context.bots = bots;
  const options = view.run('renderSelectOptions(bots, "a")');
  assert.match(options, /value="a" selected>/);
  assert.match(options, /Busy · will wait/);
  assert.match(options, /value="c" disabled>/);
  assert.match(options, /&lt;script&gt;/);
  assert.doesNotMatch(options, /<script>/);
});

test("Custom can be queued while selected bots are busy", async () => {
  const view = await ui();
  view.context.bots = bots;
  view.context.form = fixture();
  view.run("updateForm(form, bots, true)");
  assert.equal(view.context.form.button.disabled, false);
  assert.match(view.context.form.button.title, /wait/);
  view.context.form.elements.team2.value = "a";
  view.run("updateForm(form, bots, true)");
  assert.equal(view.context.form.button.disabled, true);
  view.context.form.elements.team2.value = "c";
  view.run("updateForm(form, bots, true)");
  assert.equal(view.context.form.button.disabled, true);
  view.context.form.elements.team2.value = "b";
  view.run("updateForm(form, bots, false)");
  assert.equal(view.context.form.button.disabled, true);
});

test("Custom queue renders FIFO order and escapes participant text", async () => {
  const view = await ui();
  view.context.state = {
    slots: { custom: { match: { status: "running", team1: "Playing A", team2: "Playing B" } } },
    queue: [
      { mode: "custom", team1: "<first>", team2: "A" },
      { mode: "elo", team1: "Ranked", team2: "Other" },
      { mode: "custom", team1: "Second", team2: "B" },
    ],
  };
  view.run("renderCustomQueue(state)");
  assert.equal(view.get("custom-current").textContent, "Playing: Playing A vs Playing B");
  assert.equal(view.get("custom-queue-count").textContent, "2 matches waiting");
  assert.equal(view.get("custom-queue-list").innerHTML, "<li>&lt;first&gt; vs A</li><li>Second vs B</li>");
  view.context.state.slots.custom.match = null;
  view.run("renderCustomQueue(state)");
  assert.match(view.get("custom-current").textContent, /waiting for both bots/);
});

test("replay rendering includes a full page and unavailable-file labels", async () => {
  const view = await ui();
  view.context.matches = Array.from({ length: 20 }, (_, index) => ({
    team1: "<A>", team2: "B", score1: 1, score2: 0, mode: "custom",
    replay_url: index ? `/replays/${index}` : null,
  }));
  view.run("renderReplays(matches)");
  const html = view.replayNodes[0].innerHTML;
  assert.equal((html.match(/class="replay-row"/g) || []).length, 20);
  assert.equal((html.match(/ download>/g) || []).length, 19);
  assert.match(html, /Replay file unavailable/);
  assert.match(html, /&lt;A&gt;/);
  assert.equal(view.get(".archive-count").textContent, "19 FILES");
  view.run("renderReplays([])");
  assert.equal(view.get(".replay-empty").hidden, false);
  assert.equal(view.replayNodes.length, 0);
});

test("replay scope and pagination controls request the correct pages", async () => {
  const view = await ui();
  const requests = [];
  view.context.fetch = async url => {
    requests.push(url);
    return { ok: true, json: async () => ({ matches: [], has_more: requests.length === 1, page: requests.length }) };
  };
  view.get("replay-scope").value = "mine";
  await view.run("loadReplays()");
  assert.equal(requests[0], "/api/replays?scope=mine&page=1");
  assert.equal(view.get("replay-previous").disabled, true);
  assert.equal(view.get("replay-next").disabled, false);
  view.get("replay-next").listeners.click();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(requests[1], "/api/replays?scope=mine&page=2");
  assert.equal(view.get("replay-previous").disabled, false);
  assert.equal(view.get("replay-next").disabled, true);
  view.get("replay-scope").value = "all";
  view.get("replay-scope").listeners.change();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(requests[2], "/api/replays?scope=all&page=1");
});

test("an older replay request cannot overwrite a new scope", async () => {
  const view = await ui();
  let finishOld;
  view.get("replay-scope").value = "mine";
  view.context.fetch = () => new Promise(resolve => { finishOld = resolve; });
  const oldRequest = view.run("loadReplays()");
  view.context.fetch = async () => ({ ok: true, json: async () => ({ matches: [], page: 3, has_more: false }) });
  await view.run("loadReplays()");
  finishOld({ ok: true, json: async () => ({ matches: [], page: 1, has_more: true }) });
  await oldRequest;
  assert.equal(view.get("replay-page").textContent, "Page 3");
  assert.equal(view.get("replay-next").disabled, true);
});

test("replay API failures are visible without offering a nonexistent next page", async () => {
  const view = await ui();
  view.context.fetch = async () => ({ ok: false });
  await view.run("loadReplays()");
  assert.equal(view.get("replay-note").textContent, "Could not load replay history");
  assert.equal(view.get("replay-next").disabled, true);
});
