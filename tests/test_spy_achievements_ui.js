// Exercise the shipped Mini App controller with a minimal DOM and signed API boundary.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

class Element {
  constructor(tag = "div") {
    this.tag = tag; this.children = []; this.listeners = {}; this.disabled = false;
    this.classList = { add() {}, remove() {}, toggle() {} };
  }
  append(child) { this.children.push(child); }
  replaceChildren() { this.children = []; }
  get firstChild() { return this.children[0]; }
  removeChild(child) { this.children = this.children.filter((item) => item !== child); }
  addEventListener(name, fn) { this.listeners[name] = fn; }
  fire() { if (!this.disabled) this.listeners.click?.(); }
}

const flush = () => new Promise(resolve => setImmediate(resolve));

function setup(inventory, context, startParam, fixture = {}) {
  const nodes = new Map();
  const calls = [];
  const redirects = [];
  const storage = fixture.storage || new Map();
  const localStorage = {
    getItem: (key) => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, String(value)),
    removeItem: (key) => storage.delete(key)
  };
  const entries = [
    {id:"director",name:"Серый кардинал",description:"Получить директора.",unlocked:true,is_new:true,progress:1,target:1,points:50,note:"Центр отметил заслуги."},
    {id:"comeback",name:"Засекречено",description:"Условия скрыты.",unlocked:false,is_new:false,progress:null,target:null,points:50,note:null}
  ];
  const state = {
    profile: {username:"@bond",total_agents:1,reputation:0,agency_level:0,agency_max_level:5},
    context: {chat_bound:false,network_enabled:false,can_mutate:false},
    agents:[],inventory:{items:[],equipped:[],slot_count:3},contacts:[],leaderboard:[],
    prestige:{costs:[]},agency:{costs:[],at_cap:false,rare_bonus_percent:0,required_reputation:3},
    achievements:{entries,total:2,unlocked:1,points:50,new_count:1,title_id:null,title:null}
  };
  if (inventory) state.inventory = inventory;
  if (context) state.context = context;
  Object.assign(state, fixture.state);
  const document = {
    getElementById(id) { if (!nodes.has(id)) nodes.set(id,new Element()); return nodes.get(id); },
    createElement(tag) { return new Element(tag); }, querySelectorAll() { return []; }
  };
  const fetch = async (path, options) => {
    calls.push({path,options});
    if (options.method === "POST") {
      const body = JSON.parse(options.body);
      if (path.endsWith("contacts/exchange")) return fixture.exchange(body, options.headers);
      if (path.endsWith("death/practice")) return {ok:true,json:async()=>({url:"/spy-app/game/#run=PRACTICE"})};
      if (path.endsWith("title")) {
        state.achievements.title_id = body.achievement_id;
        state.achievements.title = body.achievement_id ? "Серый кардинал" : null;
      } else {
        entries[0].is_new = false; state.achievements.new_count = 0;
      }
      return {ok:true,json:async()=>({ok:true})};
    }
    // Mirror the backend: the selected chat follows the X-Spy-Chat header.
    if (fixture.failReload && calls.length > 1) throw new Error("offline");
    const chosen = options.headers["X-Spy-Chat"];
    const snapshot = structuredClone(state);
    if (chosen && snapshot.context.chats) {
      snapshot.context.chats.forEach((chat) => { chat.selected = chat.handle === chosen; });
    }
    return {ok:true,json:async()=>snapshot};
  };
  const webApp = {initData:"SIGNED",initDataUnsafe:{start_param:startParam},ready(){},expand(){}};
  vm.runInNewContext(fs.readFileSync("spy_game/webapp_static/app.js","utf8"), {
    document,fetch,window:{Telegram:{WebApp:webApp},scrollTo(){},localStorage,confirm:fixture.confirm,location:{assign:url=>redirects.push(url)}},
  });
  return {nodes,calls,storage,redirects};
}

test("the reserved squad stays visible when no agents are free", async () => {
  const squad = [{id:"informant",name:"Осведомитель",amount:6,emoji:"I",tier:1}];
  for (const agents of [[], squad]) for (const reserved_agents of [[], squad]) {
    const {nodes} = setup(null, null, null, {state:{agents, reserved_agents}});
    await flush();
    const rows = nodes.get("agent-list").children;
    assert.equal(rows.length, reserved_agents.length + 1);
    if (reserved_agents.length) {
      assert.match(rows[0].children[0].children[1].children[1].textContent, /На Смертельной операции/);
      assert.equal(rows[0].children[1].textContent, "×6");
    }
    if (!agents.length) assert.match(rows.at(-1).textContent, /Доступных агентов нет/);
    else assert.equal(rows.at(-1).children[1].textContent, "×6");
  }
});

test("lost exchange reply survives reopening and chat switch; reloading is not a second order", async () => {
  const first = "aaaaaaaaaaaaaaaa", second = "bbbbbbbbbbbbbbbb";
  const context = {
    can_mutate:true, chat_bound:true, network_enabled:true, activity_score:1,
    chats:[{handle:first,selected:true,title:"A"}, {handle:second,selected:false,title:"B"}],
  };
  const reward = {name:"Агент", emoji:"A", amount:1};
  const orders = [];
  let confirmations = 0;
  const fixture = {
    storage:new Map(),
    state:{contacts:[{id:"handler_tier2",name:"Обмен",npc_name:"Куратор",item_costs:[],agent_costs:[],reward}]},
    confirm() { confirmations++; return true; },
    exchange(body, headers) {
      orders.push([body, headers["X-Spy-Chat"]]);
      if (orders.length === 1) throw new Error("response lost");
      return {ok:true, json:async()=>({ok:true,reward})};
    },
  };
  let app = setup(null, context, null, fixture);
  const button = () => app.nodes.get("contact-list").children.at(-1).children[1].children[0];
  await flush();
  button().fire();
  await flush();
  assert.match(button().textContent, /Повторить/);
  app = setup(null, context, null, fixture);
  await flush();
  const select = app.nodes.get("chat-switcher");
  await select.listeners.change({target:{value:second}});
  assert.equal(button().textContent,"Обменять");
  await select.listeners.change({target:{value:first}});
  assert.match(button().textContent, /Повторить/);
  fixture.failReload = true;
  button().fire();
  await flush();
  assert.deepEqual(orders[1], orders[0]);
  assert.equal(orders[1][1], first);
  assert.equal(confirmations, 1);
  assert.match(app.nodes.get("notice").textContent, /Получено:.*Не удалось обновить/);
  assert.equal(button().textContent, "Обменять");
  fixture.failReload = false;
  button().fire();
  await flush();
  assert.equal(confirmations, 2);
  assert.notEqual(orders[2][0].operation_id, orders[0][0].operation_id);
});

test("a reset separates contact retries without losing the previous request or duplicating a purchase", async () => {
  const chat = "aaaaaaaaaaaaaaaa";
  const context = {can_mutate:true,chat_bound:true,network_enabled:true,chats:[{handle:chat,selected:true,title:"A"}]};
  const firstKey = "spy-contact:" + chat, secondKey = "spy-contact:s2:" + chat;
  const old = JSON.stringify({recipe_id:"trade",operation_id:"season-one"});
  const fixture = {
    storage:new Map([[firstKey,old]]),
    state:{contacts:[{id:"trade",name:"Обмен",agent_costs:[],item_costs:[],reward:{name:"Агент",emoji:"A",amount:1}}],
      season:{status:"active",economy_reset:false}},
    confirm:()=>true,
    exchange(){throw new Error("offline");}
  };
  const button = app => app.nodes.get("contact-list").children.at(-1).children[1].firstChild;
  let app = setup(null,context,null,fixture);
  await flush();
  assert.match(button(app).textContent,/Повторить/);
  fixture.state.season.economy_reset = true;
  app = setup(null,context,null,fixture);
  await flush();
  assert.equal(button(app).textContent,"Обменять");
  button(app).fire();
  await flush();
  assert.equal(fixture.storage.get(firstKey), old);
  const order = JSON.parse(fixture.storage.get(secondKey));
  assert.notEqual(order.operation_id,"season-one");
  assert.deepEqual(JSON.parse(app.calls.at(-1).options.body),order);
  assert.match(button(app).textContent,/Повторить/);
});

test("permanent practice starts with signed identity, no event and one request", async () => {
  const {nodes,calls,redirects} = setup(null, {chat_bound:true,network_enabled:false,can_mutate:true,active_event:false});
  await flush();
  nodes.get("death-practice").fire();
  nodes.get("death-practice").fire();
  await flush();
  const posts = calls.filter(c=>c.options.method === "POST");
  assert.equal(posts.length,1);
  assert.match(posts[0].path,/death\/practice$/);
  assert.equal(posts[0].options.headers["X-Telegram-Init-Data"],"SIGNED");
  assert.deepEqual(redirects,["/spy-app/game/#run=PRACTICE"]);
  const readonly = setup();
  await flush();
  assert.equal(readonly.nodes.get("death-practice").disabled,true);
});

test("archive hides secrets, selects owned title and serializes repeated clicks",async()=>{
  const {nodes,calls} = setup();
  await flush();
  const cards = nodes.get("achievement-list").children;
  assert.equal(cards.length,2);
  assert.equal(cards[1].children[0].children[1].children[0].textContent,"Засекречено");
  assert.equal(cards[1].children[1].children.length,0);
  const titleButton = cards[0].children[1].children[0];
  titleButton.fire(); titleButton.fire();
  await flush();
  const posts = calls.filter(c=>c.options.method === "POST");
  assert.equal(posts.length,1);
  assert.deepEqual(JSON.parse(posts[0].options.body),{achievement_id:"director"});
  assert.equal(posts[0].options.headers["X-Telegram-Init-Data"],"SIGNED");
  assert.equal(nodes.get("identity").textContent,"@bond · Серый кардинал");
});

test("seen acknowledges only displayed new achievements and clear removes title",async()=>{
  const {nodes,calls} = setup();
  await flush();
  nodes.get("achievements-seen").fire();
  await flush();
  const seen = calls.find(c=>c.path.endsWith("seen"));
  assert.deepEqual(JSON.parse(seen.options.body),{achievement_ids:["director"]});
  assert.equal(nodes.get("achievements-seen").disabled,true);
  nodes.get("achievement-list").children[0].children[1].children[0].fire();
  await flush();
  nodes.get("title-clear").fire();
  await flush();
  assert.equal(nodes.get("identity").textContent,"@bond");
});


test("no membership explains how to unlock operations without a /spy link",async()=>{
  const {nodes} = setup(null,{chat_bound:false,network_enabled:false,can_mutate:false,chats:[]});
  await flush();
  assert.equal(nodes.get("network-title").textContent,"Личное досье");
  assert.match(nodes.get("network-copy").textContent,/Напишите в игровом чате или вызовите \/spy/);
  assert.equal(nodes.get("chat-switcher").children.length,0);
  assert.equal(nodes.get("prestige-button").disabled,true);
});

test("chat switcher lists member chats and sends the opaque handle",async()=>{
  const chats = [
    {handle:"aaaaaaaaaaaaaaaa",title:"Fresh Network",selected:true},
    {handle:"bbbbbbbbbbbbbbbb",title:"Old Network",selected:false}
  ];
  const {nodes,calls,storage} = setup(null,{
    chat_bound:true,network_enabled:true,can_mutate:true,active_event:false,
    activity_score:3.5,activity_profile:"balanced",chats
  });
  await flush();
  const select = nodes.get("chat-switcher");
  assert.deepEqual(select.children.map(o=>[o.value,o.textContent,o.selected]),[
    ["aaaaaaaaaaaaaaaa","Fresh Network",true],["bbbbbbbbbbbbbbbb","Old Network",false]
  ]);
  assert.equal(nodes.get("prestige-button").disabled,false);
  assert.equal(storage.get("spy-app:chat"),"aaaaaaaaaaaaaaaa");
  select.listeners.change({target:{value:"bbbbbbbbbbbbbbbb"}});
  await flush();
  const last = calls[calls.length-1];
  assert.equal(last.path,"api/state");
  assert.equal(last.options.headers["X-Spy-Chat"],"bbbbbbbbbbbbbbbb");
  assert.equal(select.children.find(o=>o.selected).value,"bbbbbbbbbbbbbbbb");
  assert.equal(storage.get("spy-app:chat"),"bbbbbbbbbbbbbbbb");
  for (const call of calls) assert.doesNotMatch(JSON.stringify(call), /-100/);
});

test("a /spy launch hint discards the remembered chat for the first load",async()=>{
  const chats = [{handle:"aaaaaaaaaaaaaaaa",title:"A",selected:true},{handle:"bbbbbbbbbbbbbbbb",title:"B",selected:false}];
  const {calls} = setup(null,{chat_bound:true,network_enabled:true,can_mutate:true,active_event:false,activity_score:1,activity_profile:"balanced",chats},"hint-token");
  await flush();
  assert.equal(calls[0].options.headers["X-Spy-Chat"],undefined);
});

test("inventory distinguishes worn charges and fresh trade copies",async()=>{
  const {nodes,calls} = setup({slot_count:3,equipped:[{item_type:"wiretap",slot:1}],items:[
    {id:"wiretap",name:"Прослушка",emoji:"W",category:"equipment",amount:2,exchangeable_amount:1,
     uses_remaining:4,max_uses:5,effect:"Шанс 20% получить бонус."}
  ]}, {chat_bound:true,network_enabled:true,can_mutate:true,active_event:false,activity_score:1,activity_profile:"balanced"});
  await flush();
  const card = nodes.get("inventory-list").children[0];
  const labels = card.children[0].children[1];
  assert.match(labels.children[1].textContent,/4\/5 срабатываний/);
  assert.match(labels.children[1].textContent,/для обмена ×1/);
  assert.match(labels.children[1].textContent,/нельзя обменять/);
  assert.match(card.children[1].children[0].textContent,/Снять/);
  card.children[1].children[0].fire();
  await flush();
  const removal = calls.find(call => call.path.endsWith("equipment/unequip"));
  assert.deepEqual(JSON.parse(removal.options.body), {slot:1,expected_item_type:"wiretap"});
});
