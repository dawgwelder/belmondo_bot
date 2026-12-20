// Run the two shipped Mini App scripts together, with the real controls and a fake API.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const read = name => fs.readFileSync("spy_game/webapp_static/" + name, "utf8");
const flush = () => new Promise(resolve => setImmediate(resolve));
const text = el => [el.textContent, ...el.children.map(text)].filter(Boolean).join(" ");

class Node {
  constructor(tag, attrs = "") {
    this.tag = tag;
    this.id = attrs.match(/\bid="([^"]+)"/)?.[1];
    this.children = [];
    this.listeners = {};
    this.attrs = {};
    this.dataset = Object.fromEntries([...attrs.matchAll(/data-(\w+)="([^"]+)"/g)].map(([,k,v]) => [k,v]));
    this.hidden = /\shidden\b/.test(attrs);
    this.classList = new Set((attrs.match(/class="([^"]+)"/)?.[1] || "").split(" "));
    this.classList.toggle = (name, value) => value ? this.classList.add(name) : this.classList.delete(name);
    this.classList.remove = (...names) => names.forEach(n => this.classList.delete(n));
  }
  get firstChild() { return this.children[0]; }
  append(...children) { this.children.push(...children); }
  removeChild(child) { this.children.splice(this.children.indexOf(child), 1); }
  replaceChildren(...children) { this.children = children; }
  addEventListener(name, fn) { this.listeners[name] = fn; }
  setAttribute(name, val) { this.attrs[name] = val; }
  removeAttribute(name) { delete this.attrs[name]; }
  querySelector(name) { return this[name] ||= new Node(name); }
  fire(name = "click", event = {}) { if (!this.disabled) return this.listeners[name]?.(event); }
}

const timestamp = "2026-12-28T00:00:00+03:00";
function snapshot() {
  const agent = {id:"informant", amount:1, name:"Осведомитель", emoji:"I", tier:1};
  const item = {id:"radio", name:"Рация", amount:1, emoji:"R", exchangeable_amount:0};
  const player = {name:"@sea", rank:14, mine:true, agency_level:2, reputation:3, rare_agents:5, total_agents:17};
  return {
    profile:{username:"@sea", total_agents:1, reputation:0, agency_level:0, agency_max_level:5},
    context:{chat_bound:true, network_enabled:true, can_mutate:true,
      chats:[{handle:"aaaaaaaaaaaaaaaa",selected:true,title:"Север"},{handle:"bbbbbbbbbbbbbbbb",title:"Юг"}]},
    inventory:{items:[item],equipped:[],slot_count:3}, agents:[agent],
    contacts:[{id:"trade", name:"Сделка",agent_costs:[agent],item_costs:[item],reward:agent,npc_name:"Куратор"}],
    prestige:{costs:[{...agent,amount:2}]}, agency:{costs:[],at_cap:false,required_reputation:2},
    achievements:{entries:[],total:0,unlocked:0,new_count:0,points:0}, leaderboard:[player],
    season:{
      status:"active", week:1, start_at:timestamp,end_at:timestamp,week_end:timestamp,settling_weeks:[],
      score:0,rank:null,weeks:[0,0,0,0,0,0],
      progress:[
        ["Обмен",3,3,"development"],["Повышение или 4-й обмен",5,1,"development"],
        ["Набор",1,4,"events"],["Группа",2,2,"events"],["Погоня",2,2,"events"],
        ["Разведка",1,5,"investigations"],["Дело недели",5,1,"investigations"],
        ["Контракт недели",4,1,"contract"]
      ].map(([label,points,limit,group])=>({label,points,limit,group,count:0})),
      contract:{title:"Новые связи",description:"Обмен · Набор · Разведка",count:0,limit:3,completed:false},
      history:[],boards:{current:[],archive:[player],career:[{...player,total_agents:24}]},
      case:{week:1,title:"Ночной поезд",brief:"Выберите станцию.",clue:"Запад.",network_clue:null,
        unlock_at:timestamp,roles:{signal:false,noise:false},my_role:null,completed:0,
        options:[{id:"port",name:"Порт",detail:"Восток",bank:"east",light:"blue"},
          {id:"museum",name:"Музей",detail:"Запад",bank:"west",light:"amber"},
          {id:"station",name:"Вокзал",detail:"Запад",bank:"west",light:"blue"}]}
    }
  };
}

async function setup(state = snapshot(), route = "", remembered = "") {
  const elements = [...read("index.html").matchAll(/<(\w+)\b([^>]*)>/g)].map(([,tag,attrs]) => new Node(tag,attrs));
  const get = id => {
    const node = elements.find(el => el.id === id);
    assert.ok(node, "missing markup for " + id);
    return node;
  };
  const doc = new Node("document");
  doc.getElementById = get;
  doc.createElement = tag => new Node(tag);
  doc.createElementNS = (ns, tag) => {
    assert.equal(ns,"http://www.w3.org/2000/svg");
    return new Node(tag);
  };
  doc.querySelectorAll = selector => elements.filter(el => {
    if (selector === "#network-tabs button") return el.dataset.target === "progression";
    if (selector.startsWith(".")) return el.classList.has(selector.slice(1));
    return el.dataset[selector.slice(6,-1)];
  });
  const app = {
    initData:"SIGNED",initDataUnsafe:{start_param:route},ready(){},expand(){},
    BackButton:{onClick(fn){this.back=fn;},show(){this.visible=true;},hide(){this.visible=false;}},
    showConfirm(_message, resolve) { resolve(true); }
  };
  const requests = [];
  const backend = {};
  const fetch = async (path, opts) => {
    requests.push({path,opts});
    if (opts.method === "POST") return backend.post(JSON.parse(opts.body));
    const data = structuredClone(state);
    const chosen = opts.headers["X-Spy-Chat"];
    if (chosen) data.context.chats.forEach(c => { c.selected = c.handle === chosen; });
    if (backend.read) return backend.read(data);
    return {ok:true,json:async()=>data};
  };
  const context = vm.createContext({document:doc,fetch,window:{Telegram:{WebApp:app},scrollTo(){},
    localStorage:{getItem(key){return key === "spy-app:chat" ? remembered : null;},setItem(){},removeItem(){}}}});
  for (const script of ["season.js","app.js"]) vm.runInContext(read(script), context);
  await flush();
  assert.ok(!get("content").classList.has("hidden"), get("notice").textContent);
  return {get,app,doc,requests,backend,
    board:name => elements.find(el => el.dataset.board === name).fire(),
    choose:i => get("choices").children[i].firstChild.fire("change")};
}

test("weekly deep link, dynamic stations, two roles and one private confirmation, even with a lost reply", async () => {
  const state = snapshot();
  const file = state.season.case;
  const {get,app,choose,requests,backend} = await setup(state, "s2_w1");
  assert.equal(get("case-body").hidden,false);
  assert.equal(get("west1").text.textContent,"Вокзал");
  assert.equal(get("east0").circle.attrs.fill,"#82c5ff");
  assert.equal(get("east1").classList.has("hidden"),true);
  assert.match(text(get("network-clue")), /Резервная/);
  choose(2);
  get("answer").fire();
  assert.equal(requests.length,1);
  const posts = [];
  backend.post = async body => {
    posts.push(body);
    if (body.action === "role") {
      file.roles.signal = true;
      file.my_role = "signal";
      return {ok:true,json:async()=>({ok:true,status:"ok"})};
    }
    Object.assign(file,{answer:"station",correct:true,explanation:"Обе улики совпали."});
    Object.assign(state.season,{rank:12,score:5,weeks:[5,0,0,0,0,0]});
    throw new Error("lost answer");
  };
  get("bridge").children[1].children[0].fire();
  await flush();
  assert.ok(get("bridge").children[1].children.every(b => b.disabled));
  assert.equal(requests[1].opts.headers["X-Spy-Chat"],"aaaaaaaaaaaaaaaa");
  file.network_clue = "Синий.";
  file.scene = "Стук колёс.";
  file.roles.noise = true;
  await get("refresh").fire();
  assert.match(get("answer").textContent,/Вокзал/);
  assert.equal(get("answer").disabled,false);
  get("answer").fire(); get("answer").fire();
  await flush();
  assert.deepEqual(posts,[{week:1,action:"role",choice:"signal"},{week:1,action:"answer",choice:"station"}]);
  assert.match(text(get("debrief")), /раскрыто.*\+5.*Обе улики/);
  assert.equal(get("theories").hidden,true);
  assert.match(text(get("season-place")), /12/);
  assert.equal(get("week-bar").value,5);
  app.BackButton.back();
  assert.equal(get("case-body").hidden,true);
  assert.equal(app.BackButton.visible,false);
});

test("archive, career, ties, sixth-week discard, capped and marginal credits are distinct", async () => {
  const state = snapshot();
  Object.assign(state.season,{week:6,score:100,rank:12,weeks:[12,20,20,20,28,10],
    history:["incorrect","limit","earned"].map((reason,i) =>
      ({label:"Обмен",week:6,points:i === 2 ? 3 : 0,delta:i === 2 ? 1 : 0,created_at:timestamp,reason}))});
  state.season.boards.current=[{rank:10,score:102,name:"@a"},{rank:10,score:102,name:"@b"},
    {rank:12,score:100,name:"@sea",mine:true}];
  const {get,board} = await setup(state,"s2_archive");
  const list = get("leaderboard-list");
  assert.match(text(list),/Служба 2.*репутация 3.*Tier 3\+ · 5 · всего 17/s);
  board("career");
  assert.match(text(list),/всего 24/);
  board("current");
  assert.equal(list.children.length,3);
  assert.match(text(list),/@a.*@b.*@sea · вы/);
  assert.equal(get("weeks").children[5].className,"dropped");
  assert.match(text(get("score-rule")),/ещё 3/);
  assert.match(text(get("score-history")), /Неверная версия.*Лимит недели.*За неделю \+3 · к итогу \+1/);
});

test("only frozen podiums carry seals, all thirteen season achievements precede career entries",async()=>{
  const state = snapshot();
  state.season.boards.current = [{rank:1,name:"@sea",score:127,mine:true}];
  state.season.boards.archive[0].rank = 2;
  const titles = ["s1gold","s1silver","s1bronze","s1veteran","s2bridge","s2case","s2decode","s2range",
    "s2steady","s2vote","s2gold","s2silver","s2bronze"];
  state.achievements.entries = ["director", ...titles].map(id => ({
    id, name:id, points:50, description:"Пример", is_new:false, unlocked:id==="s1silver",target:1, progress:0
  }));
  const {get,board} = await setup(state);
  const list = get("leaderboard-list");
  assert.doesNotMatch(text(list),/Печать/);
  board("archive");
  assert.match(text(list),/🥈.*Печать S1 · место № 2/);
  state.season.status = "closed";
  await get("refresh").fire();
  board("current");
  assert.match(text(list),/🥇.*Печать S2 · место № 1/);
  const archive = get("achievement-list").children;
  assert.equal(archive.length,16);
  assert.match(text(archive[2]), /🥈.*s1silver/);
  assert.match(text(archive.at(-1)),/director/);
  assert.deepEqual(archive.slice(1,14).map(entry => entry.firstChild.children[1].firstChild.textContent), titles);
});

test("four distinct S1 signs follow the profile and all rankings, independently of live rank and active title", async()=>{
  const state = snapshot();
  const marks = ["gold","silver","bronze","veteran"];
  const entries = [null,...marks].map((legacy,i) => ({
    ...state.season.boards.career[0],mine:i===2,legacy,rank:i+1,name:"Агент "+i,score:10-i
  }));
  for (const board in state.season.boards) state.season.boards[board] = entries;
  state.achievements.title = "Серый кардинал";
  const {get,board,requests} = await setup(state);
  assert.equal(get("legacy-sign").hidden,true);
  assert.equal(get("standard-seal").classList.has("hidden"),false);
  for (const legacy of marks) {
    state.season.legacy = legacy;
    await get("refresh").fire();
    assert.equal(get("profile-header").dataset.legacy,legacy);
    assert.equal(get("standard-seal").classList.has("hidden"),true);
    const ref = get("legacy-sign").firstChild.firstChild.attrs.href;
    assert.equal(ref,"#first-" + legacy);
    assert.equal(get(ref.slice(1)).tag,"symbol");
    assert.match(get("legacy-caption").textContent,/Первый канал.*S1/);
    assert.equal(get("identity").textContent,"@sea · Серый кардинал");
  }
  for (const name of ["current","career","archive"]) {
    board(name);
    const tags = get("leaderboard-list").children.map(card=>card.firstChild.children[1].firstChild.firstChild);
    assert.equal(tags[0],undefined);
    assert.deepEqual(tags.slice(1).map(text),["S1 · I","S1 · II","S1 · III","S1"]);
    assert.deepEqual(tags.slice(1).map(node=>node.firstChild.firstChild.attrs.href),marks.map(m=>"#first-"+m));
  }
  get("legacy-sign").fire();
  assert.equal(get("achievements").classList.has("active"),true);
  assert.equal(get("legacy-help").hidden,false);
  assert.ok(requests.every(r=>!r.opts.method));
  state.season.legacy = "external.svg";
  await get("refresh").fire();
  assert.equal(get("legacy-sign").hidden,true);
  assert.equal(get("legacy-sign").children.length,0);
  assert.equal(get("profile-header").dataset.legacy,undefined);
});

test("weekly groups, contract progress and the last useful point of week six", async()=>{
  const state = snapshot(), s = state.season;
  Object.assign(s,{week:6,score:199,weeks:[39,40,40,40,40,39],case:null});
  for (const lane of s.progress) lane.count = lane.limit;
  s.progress[2].count--;
  Object.assign(s.contract,{count:3,completed:true});
  const {get} = await setup(state);
  assert.equal(get("week-bar").max,40);
  assert.equal(get("week-bar").value,39);
  assert.match(get("season-total").textContent,/199 из 200/);
  assert.match(get("score-rule").textContent,/ещё 1/);
  assert.equal(get("contract-title").textContent,"Новые связи");
  assert.equal(get("contract-progress").textContent,"3 / 3");
  assert.match(get("contract-tag").textContent,/выполнен.*\+4/);
  assert.deepEqual(get("weekly").children.filter(el=>el.className==="ledger-heading").map(text),
    ["Развитие 14/14","События 11/12","Расследования 10/10","Контракт 4/4"]);
  s.progress[2].count++;
  s.weeks[5] = 40;
  s.score = 200;
  await get("refresh").fire();
  assert.equal(get("week-points").textContent,"40 / 40");
  assert.match(get("week-end").textContent,/200 из 200/);
  assert.doesNotMatch(get("score-rule").textContent,/ещё/);
  s.status = "closed";
  await get("refresh").fire();
  assert.equal(get("week-points").textContent,"200 / 200");
});

test("the transition explains an actual reset only, pauses spending and reopens the unfinished contract", async()=>{
  const state = snapshot(), s = state.season;
  Object.assign(s,{status:"scheduled",case:null,economy_reset:true});
  state.prestige.costs.length = 0;
  state.profile.reputation = 2;
  state.inventory.items[0].category = "equipment";
  state.inventory.items[0].exchangeable_amount = 1;
  const {get,board} = await setup(state);
  const controls = () => [get("prestige-button"),get("agency-button"),get("death-practice"),
    get("inventory-list").firstChild.children[1].firstChild,get("contact-list").firstChild.children[1].firstChild];
  assert.ok(controls().every(b=>b.disabled));
  assert.match(text(get("next-step")), /экипировка обнулены.*титулы сохранены/);
  assert.equal(get("week-contract").hidden,true);
  s.status = "active";
  await get("refresh").fire();
  assert.ok(controls().every(b=>!b.disabled));
  assert.equal(get("season-pause").hidden,true);
  assert.equal(get("week-contract").hidden,false);
  assert.equal(get("contract-progress").textContent,"0 / 3");
  assert.match(get("contract-description").textContent,/Обмен · Набор · Разведка/);
  assert.equal(get("career-note").hidden,false);
  board("career");
  assert.match(get("ranking-rule").textContent,/со второго сезона/);
  Object.assign(s,{status:"scheduled",economy_reset:false});
  await get("refresh").fire();
  assert.doesNotMatch(text(get("next-step")), /обнулены/);
  assert.ok(controls().every(b=>!b.disabled));
  assert.equal(get("season-pause").hidden,true);
  assert.equal(get("career-note").hidden,true);
  assert.doesNotMatch(get("ranking-rule").textContent,/со второго сезона/);
});

test("a final vote needs an answer, and the closed epilogue keeps results read-only", async () => {
  const state = snapshot(), file = state.season.case;
  state.season.week = file.week = 6;
  file.network_clue = "Запись получена.";
  const {get,backend} = await setup(state, "s2_w6");
  assert.equal(text(get("finale")),"");
  Object.assign(file,{answer:"port",correct:false,explanation:"Ошибка."});
  await get("refresh").fire();
  assert.match(text(get("debrief")),/0 очков/);
  let vote;
  backend.post = async body => {
    vote = body;
    file.vote = body.choice;
    return {ok:true,json:async()=>({ok:true,status:"ok"})};
  };
  get("finale").children.at(-1).fire();
  await flush();
  assert.deepEqual(vote,{week:6,action:"vote",choice:"listen"});
  assert.match(text(get("finale")), /Ваш голос.*Оставить канал/);
  Object.assign(state.season,{status:"closed",epilogue:"Линия замолчала."});
  file.vote = null;
  await get("refresh").fire();
  assert.equal(text(get("finale")),"");
  assert.equal(get("epilogue").textContent,"Линия замолчала.");
  assert.equal(get("epilogue-rescue").classList.has("hidden"),false);
  state.season.epilogue = "Канал остался открытым. Связь есть.";
  await get("refresh").fire();
  assert.equal(get("epilogue-rescue").classList.has("hidden"),true);
  assert.equal(get("epilogue-listen").classList.has("hidden"),false);
  assert.equal(get("theories").hidden,true);
});

test("expired case link opens the requested read-only chapter and keeps it expanded on refresh", async()=>{
  const state = snapshot();
  state.season.case.week = state.season.week = 4;
  state.season.previous_cases = [true,null,false].map((correct, i) => ({
    week:i+1, title:"Запись", brief:"Переговоры", explanation:"Рассекречено.", correct
  }));
  const {get,app,requests} = await setup(state,"s2_w2");
  assert.equal(get("case-archive").open,true);
  assert.equal(get("case-body").hidden,true);
  assert.deepEqual(get("previous-cases").children.map(e => e.open),[false,true,false]);
  assert.match(text(get("previous-cases")),/Раскрыто.*\+5.*Без ответа.*0 очков/);
  assert.equal(app.BackButton.visible,true);
  await get("refresh").fire();
  assert.equal(get("previous-cases").children[1].open,true);
  app.BackButton.back();
  assert.equal(get("case-archive").open,false);
  assert.equal(app.BackButton.visible,false);
  assert.ok(requests.every(r=>!r.opts.method));
});

test("legacy, scheduled and read-only snapshots do not offer submissions",async()=>{
  for (const status of [null,"scheduled","active"]) {
    const state = snapshot();
    if (!status) state.season = null;
    else Object.assign(state.season,{status,case:null});
    state.context = {can_mutate:false,network_enabled:false,chat_bound:false};
    const {get,requests} = await setup(state, "s2_w1");
    assert.equal(get("file").hidden,true);
    assert.equal(get("board-tabs").hidden,!status);
    if (status === "scheduled") assert.match(text(get("week-end")),/Начало.*МСК/);
    if (status === "active") assert.match(text(get("next-step")),/\/spy/);
    assert.equal(requests.length,1);
  }
});

test("a late resume cannot overwrite a chat switch; 401 requires a new Telegram session",async()=>{
  const {get,doc,backend,requests} = await setup();
  let resolve;
  backend.read = data => new Promise(done => {resolve = () => done({ok:true,json:async()=>data});});
  doc.fire("visibilitychange");
  backend.read = null;
  await get("chat-switcher").fire("change",{target:{value:"bbbbbbbbbbbbbbbb"}});
  resolve();
  await flush();
  assert.equal(get("chat-name").textContent,"Юг");
  backend.read = () => ({status:401,ok:false});
  await get("refresh").fire();
  assert.equal(get("expired").classList.has("hidden"),false);
  assert.equal(get("content").classList.has("hidden"),true);
  assert.ok(requests.every(r => !r.opts.method));
});

test("generic season links keep the last chat, a /spy hint overrides it, roles follow chat and drafts follow week", async()=>{
  const state = snapshot();
  const a = "aaaaaaaaaaaaaaaa", b = "bbbbbbbbbbbbbbbb";
  const byHint = await setup(state, "signed_chat_hint", b);
  assert.equal(byHint.requests[0].opts.headers["X-Spy-Chat"], undefined);
  const file = state.season.case;
  Object.assign(file, {my_role:"signal", roles:{signal:true,noise:true}, network_clue:"Синий.", scene:"Стук колёс."});
  const {get,choose,requests,backend} = await setup(state, "s2_w1", b);
  assert.equal(requests[0].opts.headers["X-Spy-Chat"], b);
  assert.equal(get("chat-name").textContent, "Юг");
  choose(2);
  Object.assign(file, {my_role:null, roles:{signal:false,noise:false}, unlocked_here:false, scene:null});
  await get("chat-switcher").fire("change", {target:{value:a}});
  assert.equal(get("chat-name").textContent, "Север");
  assert.equal(get("case-body").hidden, false);
  assert.equal(get("choices").children[2].firstChild.checked, true);
  assert.doesNotMatch(text(get("bridge")), /Стук колёс/);
  backend.post = async body => {
    assert.deepEqual(body, {week:1,action:"role",choice:"signal"});
    file.roles.signal = true;
    return {ok:true,json:async()=>({ok:false,status:"taken"})};
  };
  await get("bridge").children[1].children[0].fire();
  assert.equal(get("bridge").children[1].children[0].disabled,true);
  assert.match(get("notice").textContent, /занята/);
  assert.deepEqual(requests.map(r=>r.path), ["api/state","api/state","api/season/action","api/state"]);
  assert.ok(requests.every(r=>r.opts.headers["X-Telegram-Init-Data"] === "SIGNED"));
  assert.ok(requests.slice(1).every(r=>r.opts.headers["X-Spy-Chat"] === a));
  assert.equal(text(get("debrief")), "");
  state.season.week = file.week = 2;
  await get("refresh").fire();
  assert.equal(get("answer").disabled, true);
  assert.equal(get("choices").children[2].firstChild.checked, false);
  state.season.case = null;
  await get("refresh").fire();
  for (const id of ["bridge","debrief","choices","network-clue","clue"]) assert.equal(text(get(id)),"");
});

test("a failed refresh after a submission blocks a second attempt until state is known", async()=>{
  const state = snapshot();
  state.season.case.network_clue = "Синий.";
  const {get,choose,requests,backend} = await setup(state,"s2_w1");
  choose(2);
  backend.post = async () => ({ok:true,json:async()=>({ok:true,status:"ok"})});
  backend.read = () => { throw new Error("offline"); };
  get("answer").fire();
  await flush();
  assert.equal(get("answer").disabled,true);
  assert.match(get("attempt-hint").textContent, /Обновите/);
  get("case-open").fire();
  get("case-open").fire();
  choose(1);
  get("answer").fire();
  assert.equal(requests.filter(r=>r.opts.method==="POST").length, 1);
  backend.read = null;
  Object.assign(state.season.case, {answer:"station",correct:true,explanation:"Расшифровка."});
  await get("refresh").fire();
  assert.match(text(get("debrief")), /раскрыто/);
  assert.equal(text(get("choices")), "");
});

test("filter uses exchangeable copies, distinct from owned stock and agents under reservation",async()=>{
  const state = snapshot();
  state.reserved_agents = [{...state.agents[0],amount:8}];
  const {get} = await setup(state);
  assert.equal(get("prestige-button").disabled,true);
  assert.equal(get("agency-button").disabled,true);
  assert.match(text(get("contact-list")),/Рация · 0\/1.*использованную/s);
  get("available-only").checked = true;
  get("available-only").fire("change");
  assert.match(text(get("contact-list")),/Нет доступных/);
  state.inventory.items[0].exchangeable_amount = 1;
  await get("refresh").fire();
  assert.match(text(get("contact-list")),/Обменять/);
});
