"use strict";
// Only the authenticated snapshot may reveal a clue, verdict, vote or score.
window.SpySeason = ({ $, element, actionButton, row, navigate, showNotice, confirmAction,
  mutate, getState, syncBack }) => {
  let board = "current";
  let opened = false;
  let needsRefresh = false;
  let draftWeek = null;
  let draft = null;
  const roles = {signal: "Ловить сигнал", noise: "Снять помехи"};
  const votes = {rescue: "Вывести группу", listen: "Оставить канал открытым"};
  const weekMax = 40;
  const seasonMax = 5 * weekMax;
  const groups = {
    development: "Развитие",
    events: "События",
    investigations: "Расследования",
    contract: "Контракт"
  };
  const legacyMarks = new Map([
    ["gold", {rank: "I", title: "Золото S1"}],
    ["silver", {rank: "II", title: "Серебро S1"}],
    ["bronze", {rank: "III", title: "Бронза S1"}],
    ["veteran", {rank: "", title: "Ветеран сети · S1"}]
  ]);
  const resetNote = "Агенты, репутация, уровень службы, инвентарь и экипировка обнулены перед стартом S2. Итоги S1, заслуги и титулы сохранены.";
  const moscow = new Intl.DateTimeFormat("ru-RU", {
    timeZone: "Europe/Moscow", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"
  });
  const date = value => moscow.format(new Date(value)) + " МСК";
  const canAct = () => {
    const {season, context} = getState();
    return !needsRefresh && context.can_mutate && season?.status === "active" && season.case?.week === season.week;
  };

  // Only authenticated legacy marks are carried across seasons. Never infer one from a live rank.
  function insignia(legacy, compact = false) {
    const mark = legacyMarks.get(legacy);
    if (!mark) return null;
    const ns = "http://www.w3.org/2000/svg";
    const image = document.createElementNS(ns, "svg");
    image.setAttribute("viewBox", "0 0 72 72");
    image.setAttribute("aria-hidden", "true");
    image.setAttribute("class", "insignia " + legacy);
    const symbol = document.createElementNS(ns, "use");
    symbol.setAttribute("href", "#first-" + legacy);
    image.append(symbol);
    if (!compact) return image;
    const badge = element("span", "legacy-badge");
    badge.title = "Первый канал · " + mark.title;
    badge.setAttribute("role", "img");
    badge.setAttribute("aria-label", badge.title);
    badge.append(image, element("span", "", mark.rank ? "S1 · " + mark.rank : "S1"));
    return badge;
  }

  function renderLegacy(s) {
    const mark = legacyMarks.get(s?.legacy);
    const header = $("profile-header");
    const button = $("legacy-sign");
    const caption = $("legacy-caption");
    $("standard-seal").classList.toggle("hidden", Boolean(mark));
    button.hidden = caption.hidden = $("legacy-help").hidden = !mark;
    button.replaceChildren();
    caption.textContent = "";
    if (!mark) {
      delete header.dataset.legacy;
      button.removeAttribute("aria-label");
      return;
    }
    header.dataset.legacy = s.legacy;
    button.append(insignia(s.legacy));
    caption.textContent = "Первый канал · " + (mark.rank ? mark.title : "S1");
    button.setAttribute("aria-label", "Открыть награды. Первый канал · " + mark.title);
  }

  function nextStep(season) {
    const file = season.case;
    if (!getState().context.can_mutate) return "Для участия вызовите /spy в игровом чате.";
    if (file && !file.answer) {
      return file.network_clue ? "Обе улики получены. Верное решение даст 5 очков."
        : "Подключитесь к радиомосту. Верное решение дела даст 5 очков.";
    }
    const lane = season.progress.find(item => item.count < item.limit && item.label !== "Дело недели");
    if (!lane) return "Лимиты обычных операций исчерпаны. Добыча остаётся доступной.";
    const hint = {
      "Обмен": "Проведите обмен в «Контактах» или на встрече Центра",
      "Повышение или 4-й обмен": "Повысьте репутацию, учредите службу или проведите четвёртый обмен",
      "Набор": "Успейте занять место в наборе",
      "Группа": "Соберите группу из трёх агентов",
      "Погоня": "Удержите цель до финиша",
      "Разведка": "Победите в «Кроте», «Перехвате» или «Тайнике»",
      "Контракт недели": "Завершите контракт недели"
    };
    return `${hint[lane.label] || lane.label} · +${lane.points} к счёту недели.`;
  }

  function renderSummary(s) {
    const active = s.status === "active";
    const scheduled = s.status === "scheduled";
    $("week").textContent = active ? `Неделя ${s.week} из 6` : scheduled ? "Сезон 2"
      : s.status === "settling" ? "Идёт расчёт" : "Итоги сезона 2";
    $("week-points").textContent = active ? `${s.weeks[s.week - 1]} / ${weekMax}` : scheduled ? "Скоро старт" : `${s.score} / ${seasonMax}`;
    $("week-bar").max = weekMax;
    $("week-bar").value = s.weeks[s.week - 1];
    $("week-bar").hidden = !active;
    $("season-place").textContent = scheduled ? "Итоги S1 →" : s.rank ? `Место № ${s.rank} →` : "Без места →";
    $("week-end").textContent = active ? `До ${date(s.week_end)} · за сезон ${s.score} из ${seasonMax}`
      : scheduled ? `Начало ${date(s.start_at)}` : `Приём ответов завершён ${date(s.end_at)}`;
    $("next-step").textContent = active ? nextStep(s)
      : scheduled ? (s.economy_reset ? resetNote : "Итоги первого сезона доступны в архиве.")
      : s.epilogue || "В зачёт входят пять лучших недель из шести.";
    const listening = s.epilogue?.includes("Канал остался открытым");
    $("epilogue-art").classList.toggle("hidden", !s.epilogue);
    $("epilogue-listen").classList.toggle("hidden", !listening);
    $("epilogue-rescue").classList.toggle("hidden", Boolean(listening));
  }

  function renderContract(s) {
    const contract = s?.contract;
    const box = $("week-contract");
    box.hidden = !contract || s.status === "scheduled";
    if (box.hidden) return;
    box.classList.toggle("fulfilled", contract.completed);
    $("contract-tag").textContent = contract.completed ? "Контракт выполнен · +4"
      : s.status === "active" ? "Контракт недели · +4" : "Срок контракта истёк · 0";
    $("contract-title").textContent = contract.title;
    $("contract-progress").textContent = `${contract.count} / ${contract.limit}`;
    $("contract-description").textContent = contract.description;
  }

  // Draw only the public features of this player's stations. Positions change by variant.
  function renderArt(file) {
    const lights = {amber: "#ffc46b", blue: "#82c5ff", green: "#75e59d"};
    const train = file.week === 1 && file.options.every(o =>
      ["west", "east"].includes(o.bank) && lights[o.light]);
    $("rail-map").classList.toggle("hidden", !train);
    $("radio-art").classList.toggle("hidden", train);
    if (!train) return;
    for (const bank of ["west", "east"]) {
      const stops = file.options.filter(o => o.bank === bank);
      for (let i = 0; i < 2; i++) {
        const pin = $(bank + i);
        pin.classList.toggle("hidden", !stops[i]);
        if (!stops[i]) continue;
        pin.querySelector("circle").setAttribute("fill", lights[stops[i].light]);
        pin.querySelector("text").textContent = stops[i].name;
      }
    }
  }

  async function submit(action, choice) {
    const body = $("case-body");
    if (!canAct() || body.inert) return;
    const {week} = getState().season.case;
    const messages = {role: "Роль принята.", answer: "Версия принята.", vote: "Голос учтён."};
    body.inert = true;
    body.setAttribute("aria-busy", "true");
    try {
      await mutate("season/action", {week, action, choice}, messages[action]);
    } finally {
      body.inert = false;
      body.removeAttribute("aria-busy");
    }
  }

  function renderBridge(file) {
    const bridge = $("bridge");
    bridge.replaceChildren();
    if (file.scene) bridge.append(element("p", "transmission", file.scene));
    if (canAct() && (!file.network_clue || file.unlocked_here === false || file.scene)) {
      if (!file.scene) bridge.append(element("p", "muted", "Каждый связной берёт одну роль. Вдвоём вы откроете улику для всего чата."));
      const actions = element("div", "radio-actions");
      for (const [key, name] of Object.entries(roles)) {
        const own = file.my_role === key;
        const label = (file.roles[key] ? "✓ " : "") + name + (own ? " · вы" : "");
        const button = actionButton(label, () => submit("role", key));
        button.disabled = Boolean(file.my_role || file.roles[key]);
        actions.append(button);
      }
      bridge.append(actions);
    }
    bridge.append(element("p", "muted", `В этом чате завершили дело · ${file.completed}`));
  }

  function renderSelection(file) {
    const selected = file.options.find(o => o.id === draft);
    $("answer").textContent = selected ? `Подтвердить · «${selected.name}»` : "Подтвердить версию";
    $("answer").disabled = !selected || !file.network_clue || !canAct() || Boolean(file.answer);
  }

  function renderChoices(file) {
    const target = $("choices");
    target.replaceChildren();
    for (const option of file.options) {
      const label = element("label");
      const radio = element("input");
      radio.type = "radio";
      radio.name = "theory";
      radio.value = option.id;
      radio.checked = option.id === draft;
      radio.addEventListener("change", () => {
        draft = option.id;
        renderSelection(file);
      });
      const description = element("span");
      description.append(element("b", "", option.name), element("small", "", option.detail));
      label.append(radio, description);
      target.append(label);
    }
    renderSelection(file);
    $("attempt-hint").textContent = needsRefresh ? "Обновите досье, чтобы проверить результат."
      : !canAct() ? "Для ответа вызовите /spy в игровом чате."
      : file.network_clue ? "Одна попытка. После подтверждения изменить ответ нельзя."
      : "Для подтверждения нужна вторая улика. Пока можно сравнить версии.";
  }

  function renderFinale(file) {
    const target = $("finale");
    target.replaceChildren();
    if (file.week !== 6 || !file.answer) return;
    if (file.vote) {
      target.append(element("p", "transmission", `Ваш голос в этом чате · «${votes[file.vote]}»`));
    } else if (canAct()) {
      target.append(element("h3", "", "Судьба Секции 7"),
        element("p", "muted", "Решает ваш чат. При равенстве Центр спасёт связных. Голос даётся один раз и не влияет на очки."));
      for (const [key, label] of Object.entries(votes)) {
        target.append(actionButton(label, () => confirmAction(
          `Проголосовать за вариант «${label}»? Изменить голос нельзя.`, () => submit("vote", key))));
      }
    }
  }

  function clearCaseBody() {
    for (const id of ["bridge", "choices", "debrief", "finale"]) $(id).replaceChildren();
    $("clue").textContent = $("network-clue").textContent = $("attempt-hint").textContent = "";
    $("answer").textContent = "Подтвердить версию";
    $("answer").disabled = true;
    $("case-body").hidden = true;
    $("case-open").setAttribute("aria-expanded", "false");
  }

  function renderCase(file) {
    if (draftWeek !== file.week) {
      draftWeek = file.week;
      draft = null;
    }
    const finished = Boolean(file.answer || file.explanation);
    $("case-number").textContent = `Дело недели № ${file.week}`;
    $("case-title").textContent = file.title;
    $("case-status").textContent = finished ? "Дело закрыто" : file.network_clue ? "2 из 2 улик" : "1 из 2 улик";
    $("case-brief").textContent = file.brief;
    renderArt(file);
    $("case-open").textContent = opened ? "Свернуть дело" : finished ? "Разбор дела" : "Изучить дело · +5 очков";
    if (!opened) return clearCaseBody();
    $("case-body").hidden = false;
    $("case-open").setAttribute("aria-expanded", "true");
    $("clue").textContent = file.clue;
    $("network-clue").textContent = file.network_clue || `Резервная расшифровка появится ${date(file.unlock_at)}. Можно дождаться её без потери очков.`;
    renderBridge(file);
    $("theories").hidden = finished || getState().season.status !== "active";
    const result = $("debrief");
    result.replaceChildren();
    if (!finished) renderChoices(file);
    else {
      $("choices").replaceChildren();
      $("answer").disabled = true;
      const choice = file.options.find(o => o.id === file.answer);
      const verdict = !choice ? "Время вышло" : file.correct ? "Дело раскрыто · +5 очков" : "Версия не подтвердилась · 0 очков";
      result.append(element("h3", "", verdict));
      if (choice) result.append(element("p", "muted", `Вы выбрали «${choice.name}».`));
      const credit = getState().season.history.find(e => e.week === file.week && e.label === "Дело недели");
      if (credit?.points && credit.delta !== credit.points) {
        result.append(element("p", "muted", `К пяти лучшим неделям прибавилось ${credit.delta} из ${credit.points} очков.`));
      }
      result.append(element("p", "", file.explanation),
        actionButton("Перейти к рейтингу →", () => {
          selectBoard("current");
          navigate("leaderboard");
        }));
    }
    renderFinale(file);
  }

  function renderArchive(cases = []) {
    const archive = $("case-archive");
    const list = $("previous-cases");
    const expanded = new Set([...list.children].filter(entry => entry.open).map(entry => entry.dataset.week));
    archive.hidden = !cases.length;
    if (archive.hidden) archive.open = false;
    list.replaceChildren();
    for (const chapter of cases) {
      const entry = element("details");
      entry.dataset.week = String(chapter.week);
      entry.open = expanded.has(entry.dataset.week);
      const verdict = chapter.correct == null ? "Без ответа"
        : chapter.correct ? "Раскрыто · +5 очков" : "Версия не подтвердилась · 0 очков";
      entry.append(element("summary", "", `№ ${chapter.week} · ${chapter.title}`),
        element("p", "eyebrow", verdict), element("p", "muted", chapter.brief),
        element("p", "", chapter.explanation));
      list.append(entry);
    }
  }

  function renderProgress(s) {
    const weeks = $("weeks");
    weeks.replaceChildren();
    const dropped = s.week === 6 ? s.weeks.lastIndexOf(Math.min(...s.weeks)) : -1;
    s.weeks.forEach((value, index) => {
      const cell = element("div", index === dropped ? "dropped" : "");
      cell.append(element("small", "", "№ " + (index + 1)), element("b", "", index < s.week ? value : "—"));
      weeks.append(cell);
    });
    $("season-total").textContent = `${s.score} из ${seasonMax} очков`;
    const deficit = Math.max(0, Math.min(...s.weeks.slice(0, 5)) - s.weeks[5] + 1);
    $("score-rule").textContent = "Считаем пять лучших недель из шести."
      + (dropped >= 0 ? ` Вне зачёта неделя № ${dropped + 1}.` : "")
      + (s.status === "active" && dropped === 5 && deficit <= weekMax - s.weeks[5]
        ? ` До улучшения результата осталось набрать ещё ${deficit}.` : "");
    $("settling").textContent = s.settling_weeks.length ? `Идёт расчёт за недели № ${s.settling_weeks.join(", ")}.` : "";
    $("progress-title").textContent = `Неделя ${s.week} · ${s.weeks[s.week - 1]} / ${weekMax}`;
    const ledger = $("weekly");
    ledger.replaceChildren();
    let previous;
    for (const {group, label, points, count, limit} of s.progress) {
      if (group !== previous && groups[group]) {
        const members = s.progress.filter(lane => lane.group === group);
        const total = field => members.reduce((sum, lane) => sum + lane.points * lane[field], 0);
        const heading = element("tr", "ledger-heading");
        const name = element("th", "", groups[group]);
        name.colSpan = 3;
        name.scope = "row";
        heading.append(name, element("td", "", total("count") + "/" + total("limit")));
        ledger.append(heading);
      }
      previous = group;
      const tr = element("tr");
      for (const field of [label, "+" + points, `${count}/${limit}`, count * points]) tr.append(element("td", "", field));
      ledger.append(tr);
    }
    const history = $("score-history");
    history.replaceChildren();
    if (!s.history.length) history.append(element("p", "muted", "Здесь появятся первые результаты."));
    for (const entry of s.history) {
      const delta = entry.reason === "limit" ? "Лимит недели" : entry.reason === "incorrect" ? "Неверная версия"
        : `За неделю +${entry.points} · к итогу +${entry.delta}`;
      const line = element("div", "entry");
      line.append(element("b", "", `${entry.label} · неделя ${entry.week}`),
        element("small", "", date(entry.created_at)), element("p", "muted", entry.points ? delta : "0 · " + delta));
      history.append(line);
    }
    $("epilogue").hidden = !s.epilogue;
    $("epilogue").textContent = s.epilogue || "";
  }

  function selectBoard(name) {
    const state = getState();
    const s = state.season;
    board = s ? name : "career";
    document.querySelectorAll("[data-board]").forEach(b =>
      b.setAttribute("aria-pressed", String(b.dataset.board === board)));
    const current = board === "current";
    $("board-tabs").hidden = !s;
    $("season-details").hidden = !current;
    $("ranking-rule").textContent = current
      ? (s.rank ? `Ваше место № ${s.rank}. ` : "Место появится после первых очков. ") + "При равенстве очков место общее."
      : (board === "archive" ? "Итоги первого сезона зафиксированы. "
        : s?.economy_reset ? "Карьера учитывает сеть, собранную со второго сезона. " : "")
        + "По порядку учитываются служба, репутация, число агентов Tier 3+ и общий состав.";
    const entries = s ? s.boards[board] : state.leaderboard;
    if (board === "archive" && !entries.some(item => item.mine)) {
      $("ranking-rule").textContent = "В S1 не участвовали. " + $("ranking-rule").textContent;
    }
    const target = $("leaderboard-list");
    target.replaceChildren();
    if (!entries.length) target.append(element("div", "empty", "Пока нет результатов."));
    for (const item of entries) {
      const medal = item.rank <= 3 && (board === "archive" || (current && s.status === "closed"));
      const rank = medal ? ["🥇", "🥈", "🥉"][item.rank - 1] : String(item.rank);
      const seal = medal ? `Печать S${current ? 2 : 1} · место № ${item.rank}` : "";
      const description = current ? seal || `Место № ${item.rank}`
        : [seal, `Служба ${item.agency_level} · репутация ${item.reputation}`, `Tier 3+ · ${item.rare_agents} · всего ${item.total_agents}`].filter(Boolean).join("\n");
      const card = row(rank, item.name + (item.mine ? " · вы" : ""), description,
        current ? String(item.score) : "", "rank-row", insignia(item.legacy, true));
      if (item.mine) card.classList.add("mine");
      if (medal) card.classList.add("podium");
      target.append(card);
    }
  }

  function render() {
    needsRefresh = false;
    const s = getState().season;
    $("brand").textContent = s ? "Второй канал" : "Spy Clicker";
    $("edition").textContent = s ? "Spy Clicker · Сезон 2" : "Оперативный центр";
    $("season-overview").hidden = !s;
    $("season-help").hidden = !s;
    $("season-pause").hidden = s?.status !== "scheduled" || !s.economy_reset;
    $("season-pause").textContent = $("season-pause").hidden ? ""
      : "Операции и обмены откроются со стартом сезона. Архив и выбор титула уже доступны.";
    $("career-note").hidden = !s?.economy_reset || s.status === "scheduled";
    $("career-note").textContent = $("career-note").hidden ? "" : resetNote;
    renderLegacy(s);
    renderContract(s);
    renderArchive(s?.previous_cases);
    $("file").hidden = !s?.case || s.status === "scheduled";
    if ($("file").hidden) {
      opened = false;
      clearCaseBody();
    }
    if (s) {
      renderSummary(s);
      renderProgress(s);
      if (!$("file").hidden) renderCase(s.case);
    }
    selectBoard(board);
    syncBack();
  }

  function toggle(open) {
    opened = open && !$("file").hidden;
    if (getState().season?.case) renderCase(getState().season.case);
    syncBack();
    if (opened) $("file").scrollIntoView?.({block:"start"});
  }

  $("case-open").addEventListener("click", () => toggle(!opened));
  $("case-archive").addEventListener("toggle", syncBack);
  $("answer").addEventListener("click", () => {
    const file = getState().season?.case;
    if (draft && file?.week === draftWeek && !file.answer && file.network_clue) submit("answer", draft);
  });
  $("season-place").addEventListener("click", () =>
    selectBoard(getState().season.status === "scheduled" ? "archive" : "current"));
  document.querySelectorAll("[data-board]").forEach(b => b.addEventListener("click", () => selectBoard(b.dataset.board)));

  function launch(route) {
    const s = getState().season;
    if (!s) return;
    if (route === "s2_archive") {
      selectBoard("archive");
      navigate("leaderboard");
    } else if (/^s2_w[1-6]$/.test(route)) {
      const week = Number(route.slice(-1));
      const past = [...$("previous-cases").children].find(entry => entry.dataset.week === String(week));
      if (s.case?.week === week) toggle(true);
      else if (past) {
        $("case-archive").open = past.open = true;
        past.scrollIntoView?.({block:"start"});
        syncBack();
      }
      else if (s.week > week) showNotice("Срок этого дела истёк. В штабе открыта новая глава.");
      else if (s.status === "active" && !s.case) showNotice("Чтобы открыть дело, вызовите /spy в игровом чате.");
    }
  }

  function uncertain() {
    needsRefresh = true;
    if (opened) renderCase(getState().season.case);
  }

  function close() {
    $("case-archive").open = false;
    toggle(false);
  }

  return { render, launch, uncertain, isOpen: () => opened || $("case-archive").open, close };
};
