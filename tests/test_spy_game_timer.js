// Run the actual client against a controlled monotonic clock and an independent phone clock.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const flush = () => new Promise(resolve => setImmediate(resolve));

function intercept(skew, payload = {}) {
  const nodes = new Map(), calls = [], listeners = {};
  const document = {
    hidden:false,
    addEventListener(name, fn) { listeners[name] = fn; },
    querySelectorAll: () => [],
    createElement() { return { append() {} }; },
    getElementById(id) {
      if (!nodes.has(id)) nodes.set(id, {
        addEventListener(name, fn) { this[name] = fn; },
        appendChild() {}, replaceChildren() {},
        style:{setProperty() {}}, classList:{add(){}, remove(){}, toggle(){}},
      });
      return nodes.get(id);
    },
  };
  let tick = null, elapsed = 0, serverRemaining = 45000;
  const window = {
    location:{hash:"#run=test",pathname:"/game/",search:""}, history:{replaceState() {}},
    setInterval(fn) { tick = fn; return 1; }, clearInterval() { tick = null; },
  };
  async function fetch(path, options) {
    calls.push({path, body:options.body});
    const status = options.method === "POST" ? "won" : serverRemaining > 0 ? "ready" : "expired";
    return {ok:true, json:async()=>({
      game_type:"intercept", status, targets:[25], success_score:1000,
      expires_at:new Date(45000).toISOString(), remaining_ms:serverRemaining,
      ...payload,
    })};
  }
  class PhoneClock extends Date { static now() { return elapsed + skew; } }
  vm.runInNewContext(fs.readFileSync("spy_game/webapp_static/game.js","utf8"), {
    window, document, fetch, URLSearchParams, Date:PhoneClock, performance:{now:()=>elapsed},
  });
  return {
    nodes, calls,
    visibility(hidden, remaining) {
      serverRemaining = remaining;
      document.hidden = hidden;
      listeners.visibilitychange();
    },
    advance(ms, remaining) { elapsed += ms; serverRemaining = remaining; tick?.(); },
  };
}

test("the first dead-drop hint is an example, not a submitted code", async () => {
  const game = intercept(0, {game_type:"dead_drop", code_length:3, attempts:[]});
  await flush();
  assert.match(game.nodes.get("code-feedback").textContent, /Пример.*1 на месте.*1 не на месте/);
  assert.equal(game.nodes.get("attempts").textContent, "Проверено кодов: 0");
  assert.equal(game.calls.length, 1);
});

for (const skew of [-60000, 60000]) {
  test(`phone offset ${skew} ms and a hidden tab cannot spend an empty attempt`, async () => {
    const game = intercept(skew);
    await flush();
    assert.equal(game.nodes.get("timer").textContent, "45с");
    game.advance(1000, 44000);
    assert.equal(game.nodes.get("timer").textContent, "44с");
    game.visibility(true, 44000);
    game.visibility(false, 3000);
    await flush();
    assert.equal(game.nodes.get("timer").textContent, "3с");
    game.advance(3000, 1000);
    await flush();
    assert.equal(game.nodes.get("timer").textContent, "1с");
    game.advance(1000, 0);
    await flush();
    assert.match(game.nodes.get("result-title").textContent, /Сигнал исчез/);
    assert.equal(game.calls.length, 4);
    assert.ok(game.calls.every(c => c.path.endsWith("/state")));
  });
}

test("the last player input submits the completed attempt once", async () => {
  const game = intercept(60000);
  await flush();
  game.nodes.get("lock").click();
  game.nodes.get("lock").click();
  await flush();
  assert.equal(game.calls.length, 2);
  assert.match(game.calls[1].path, /finish$/);
  assert.deepEqual(JSON.parse(game.calls[1].body), {locks:[25]});
  assert.match(game.nodes.get("result-title").textContent, /Шифр раскрыт/);
});
