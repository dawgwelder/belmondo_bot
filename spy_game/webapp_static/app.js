(() => {
  "use strict";

  const tg = window.Telegram?.WebApp;
  const initData = tg?.initData || "";
  const CHAT_STORAGE_KEY = "spy-app:chat";
  let state = null;
  let mutationInFlight = false;
  let expired = false;
  let version = 0;
  let loadedAt = 0;
  let activePanel = "overview";
  let eventTimer = null;
  let noticeTimer = null;
  let currentHandle;
  const supports = (version) => tg?.isVersionAtLeast?.(version) ?? true;
  const back = supports("6.1") ? tg?.BackButton : null;

  // Opaque per-user chat handle issued by the backend; never a numeric ID.
  function storedChat() {
    if (currentHandle !== undefined) return currentHandle;
    try {
      return window.localStorage.getItem(CHAT_STORAGE_KEY) || "";
    } catch (error) {
      return "";
    }
  }

  function rememberChat(handle) {
    currentHandle = handle;
    try {
      if (handle) window.localStorage.setItem(CHAT_STORAGE_KEY, handle);
      else window.localStorage.removeItem(CHAT_STORAGE_KEY);
    } catch (error) {
      /* storage may be unavailable inside some Telegram clients */
    }
  }

  const $ = (id) => document.getElementById(id);
  const notice = $("notice");
  function beginMutation() {
    if (mutationInFlight || expired) return false;
    mutationInFlight = true;
    version++; // Invalidate any snapshot requested before this action.
    return true;
  }

  const slots = window.SpySlots ? new window.SpySlots({
    api, reload, getState: () => state, operationId, beginMutation,
    endMutation: () => { mutationInFlight = false; }
  }) : null;
  const season = window.SpySeason?.({
    $, element, actionButton, row, navigate, showNotice, confirmAction, mutate,
    getState: () => state, syncBack,
  });

  const statusMessages = {
    insufficient_resources: "Ресурсов не хватает. Проверьте остатки возле каждого требования.",
    already_equipped: "Этот предмет уже экипирован.",
    no_free_slot: "Все слоты экипировки заняты.",
    not_owned: "Предмета больше нет в инвентаре.",
    not_equipped: "Этот слот уже пуст.",
    invalid_slot: "Слот экипировки устарел.",
    stale: "Досье изменилось. Данные обновлены.",
    max_level: "Достигнут максимальный уровень службы.",
    disabled: "Операция сейчас недоступна в этом чате.",
    wrong_chat: "Этот обмен относится к другому чату.",
    invalid_recipe: "Этот контакт не проводит такую сделку.",
    locked: "Операция пока недоступна.",
    taken: "Эта роль уже занята. Проверьте свободную роль.",
    already_answered: "Центр уже принял вашу версию.",
    already_voted: "Ваш голос уже учтён.",
    already_joined: "У вас уже есть роль в этом чате.",
    invalid: "Выбор недоступен. Проверьте обновлённое дело."
  };

  function showNotice(message, isError = false) {
    notice.textContent = message;
    notice.classList.remove("hidden", "error");
    if (isError) notice.classList.add("error");
    window.clearTimeout?.(noticeTimer);
    if (state) noticeTimer = window.setTimeout?.(hideNotice, isError ? 9000 : 5500);
  }

  function hideNotice() {
    notice.classList.add("hidden");
  }
  notice.addEventListener("click", hideNotice);

  function selectedChat() {
    return state?.context.chats?.find((chat) => chat.selected)?.handle;
  }

  async function api(path, options = {}) {
    if (expired) throw new Error("Срок входа истёк. Откройте /spy заново.");
    const chat = options.method === "POST" ? selectedChat() : storedChat();
    const response = await fetch(`api/${path}`, {
      ...options,
      cache: "no-store",
      headers: {
        "Content-Type": "application/json",
        "X-Telegram-Init-Data": initData,
        ...(chat ? { "X-Spy-Chat": chat } : {}),
        ...(options.headers || {})
      }
    });
    if (response.status === 401) {
      expired = true;
      version++;
      window.clearInterval?.(eventTimer);
      ["refresh", "content", "navigation", "loading"].forEach(id => $(id).classList.add("hidden"));
      $("expired").classList.remove("hidden");
      back?.hide?.();
      if (tg?.close) $("return-chat").hidden = false;
      throw new Error("Срок входа истёк. Откройте /spy заново.");
    }
    if (!response.ok) {
      const text = await response.text();
      throw new Error(text || `Ошибка ${response.status}`);
    }
    return response.json();
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function empty(target, message) {
    clear(target);
    target.append(element("div", "empty", message));
  }

  function available(cost) {
    return state.agents.find(a => a.id === cost.id)?.amount ?? 0;
  }

  function renderCosts(target, costs) {
    clear(target);
    costs.forEach((cost) => {
      const have = available(cost);
      target.append(element("span", have < cost.amount ? "cost missing" : "cost",
        `${cost.emoji} ${cost.name} · ${have}/${cost.amount}`));
    });
    return costs.every(cost => available(cost) >= cost.amount);
  }

  function row(icon, title, meta, side, modifier, insignia) {
    const wrapper = element("article", "list-row");
    if (modifier) wrapper.classList.add(modifier);
    const main = element("div", "row-main");
    main.append(element("span", "row-icon", icon));
    const labels = element("div", "row-copy");
    const name = element("span", "row-title", title);
    if (insignia) name.append(insignia);
    labels.append(name);
    labels.append(element("span", "row-meta", meta));
    main.append(labels);
    wrapper.append(main);
    const right = element("div", "row-side");
    if (typeof side === "string") right.textContent = side;
    else if (side) right.append(side);
    wrapper.append(right);
    return wrapper;
  }

  function actionButton(label, handler) {
    const button = element("button", "small-button", label);
    button.type = "button";
    button.addEventListener("click", handler);
    return button;
  }

  function renderChatSwitcher(chats) {
    const label = $("chat-switcher-label");
    const select = $("chat-switcher");
    const selected = chats.find((chat) => chat.selected);
    // Keep the stored choice aligned with what the server actually resolved.
    rememberChat(selected ? selected.handle : "");
    if (chats.length < 2) {
      label.classList.add("hidden");
      return;
    }
    clear(select);
    chats.forEach((chat) => {
      const option = element("option", null, chat.title);
      option.value = chat.handle;
      option.selected = Boolean(chat.selected);
      select.append(option);
    });
    label.classList.remove("hidden");
  }

  $("chat-switcher").addEventListener("change", async (event) => {
    if (!beginMutation()) {
      event.target.value = selectedChat();
      return;
    }
    rememberChat(event.target.value);
    hideNotice();
    try {
      await reload();
    } catch (error) {
      rememberChat(selectedChat());
      event.target.value = selectedChat();
      showNotice(error.message, true);
    } finally {
      mutationInFlight = false;
    }
  });

  function renderEvent(context) {
    window.clearInterval?.(eventTimer);
    const timer = $("network-timer");
    timer.hidden = !context.active_event || !Number.isFinite(context.remaining_ms);
    if (!timer.hidden) {
      const deadline = performance.now() + context.remaining_ms;
      const tick = () => {
        const seconds = Math.max(0, Math.ceil((deadline - performance.now()) / 1000));
        timer.textContent = seconds
          ? `Осталось ${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`
          : "Срок истёк. Обновите досье.";
        if (!seconds) window.clearInterval(eventTimer);
      };
      eventTimer = window.setInterval(tick, 1000);
      tick();
    }
    const chat = context.chats?.find(c => c.selected)?.title;
    $("chat-name").textContent = chat || "Чат операций";
    $("story").hidden = !context.story_summary;
    $("story-copy").textContent = context.story_summary || "";
    $("network-title").textContent = context.active_event ? context.event_type || "В чате идёт операция" : "Сеть активна";
    $("network-copy").textContent = context.active_event
      ? "Вернитесь в чат и нажмите кнопку под сообщением Центра."
      : "Следующий сигнал придёт в Telegram. Следите за сообщениями Центра.";
  }

  function renderOverview() {
    const profile = state.profile;
    $("identity").textContent = [profile.username || "Скрытый агент", state.achievements.title].filter(Boolean).join(" · ");
    $("achievement-notice").textContent = state.achievements.new_count
      ? `🎖 Новые заслуги: ${state.achievements.new_count}. Откройте архив «Заслуги».`
      : `🎖 Заслуги: ${state.achievements.unlocked}/${state.achievements.total} · ${state.achievements.points} очков`;
    $("extra-icon").textContent = state.achievements.new_count ? `+${state.achievements.new_count}` : "•••";
    $("total-agents").textContent = profile.total_agents;
    $("reputation").textContent = profile.reputation;
    $("agency-level").textContent = `${profile.agency_level}/${profile.agency_max_level}`;

    const context = state.context;
    renderEvent(context);
    $("network-light").classList.toggle("live", context.network_enabled);
    if (!context.chat_bound) {
      $("network-title").textContent = "Личное досье";
      $("network-copy").textContent = "Напишите в игровом чате или вызовите /spy — после этого кабинет откроется с полным доступом.";
    } else if (!context.network_enabled) {
      $("network-title").textContent = "Сеть не активирована";
      $("network-copy").textContent = "Попросите master включить Spy Clicker в этом чате.";
    }
    renderChatSwitcher(context.chats || []);

    const prestigeReady = renderCosts($("prestige-costs"), state.prestige.costs);
    $("prestige-button").disabled = !economyAvailable() || !prestigeReady;
    if ($("death-practice")) $("death-practice").disabled = !economyAvailable();

    const agency = state.agency;
    $("agency-title").textContent = agency.at_cap
      ? "Максимальный уровень достигнут"
      : `Уровень ${profile.agency_level + 1}`;
    $("agency-copy").textContent = agency.at_cap
      ? `Постоянный бонус редкого результата: +${agency.rare_bonus_percent}%.`
      : `Репутация ${profile.reputation}/${agency.required_reputation}. После учреждения спишутся указанные агенты, а репутация сбросится до нуля.`;
    const agencyReady = renderCosts($("agency-costs"), agency.costs);
    $("agency-button").disabled = !economyAvailable() || agency.at_cap || !agencyReady ||
      profile.reputation < agency.required_reputation;
  }

  function economyAvailable() {
    return state.context.can_mutate && !(state.season?.economy_reset && state.season.status === "scheduled");
  }

  function renderAgents() {
    const target = $("agent-list");
    clear(target);
    (state.reserved_agents || []).forEach((agent) =>
      target.append(row(agent.emoji, agent.name, "На Смертельной операции", `×${agent.amount}`)));
    if (!state.agents.length) {
      target.append(element("div", "empty", "Доступных агентов нет. Следите за событиями в групповом чате."));
      return;
    }
    [...state.agents]
      .sort((a, b) => a.tier - b.tier || a.name.localeCompare(b.name, "ru"))
      .forEach((agent) => target.append(row(agent.emoji, agent.name, `Tier ${agent.tier}`, `×${agent.amount}`)));
  }

  function renderInventory() {
    const inventory = state.inventory;
    const target = $("inventory-list");
    const equipped = new Map(inventory.equipped.map((item) => [item.item_type, item]));
    $("slot-summary").textContent = `Инвентарь · ${inventory.equipped.length}/${inventory.slot_count} слотов`;
    clear(target);
    if (!inventory.items.length) {
      empty(target, "Инвентарь пуст. Ищите тайники разведсети.");
      return;
    }
    if (inventory.exchange_rule) target.append(element("p", "row-meta", inventory.exchange_rule));
    inventory.items.forEach((item) => {
      const active = equipped.get(item.id);
      let side = `×${item.amount}`;
      if (item.category === "equipment") {
        side = active
          ? actionButton(`Снять · ${active.slot}`, () => mutate("equipment/unequip", {
              slot: active.slot, expected_item_type: item.id,
            }, "Предмет снят."))
          : actionButton("Надеть", () => mutate("equipment/equip", { item_type: item.id }, "Предмет экипирован."));
        side.disabled = !economyAvailable();
      }
      const uses = item.uses_remaining ?? item.max_uses;
      const meta = [
        `${active ? `Надето · слот ${active.slot}` : "В рюкзаке"} · всего ×${item.amount}`,
        `Ресурс экземпляра: ${uses}/${item.max_uses} срабатываний · для обмена ×${item.exchangeable_amount}`,
        item.effect,
        item.uses_remaining != null && uses < item.max_uses ? "Использованный экземпляр нельзя обменять; при надевании продолжится его ресурс." : "После первого бонуса этот экземпляр нельзя обменять.",
      ].filter(Boolean).join("\n");
      target.append(row(item.emoji, item.name, meta, side, "inventory-row"));
    });
  }

  function renderLeaderboard() {
    const target = $("leaderboard-list");
    clear(target);
    if (!state.leaderboard.length) {
      empty(target, "Пока ни одно досье не открыто.");
      return;
    }
    state.leaderboard.forEach((entry) => {
      target.append(row(
        entry.rank <= 3 ? ["🥇", "🥈", "🥉"][entry.rank - 1] : String(entry.rank),
        entry.name,
        `Служба ${entry.agency_level} · репутация ${entry.reputation}\nTier 3+ · ${entry.rare_agents} · всего ${entry.total_agents}`,
        ""
      ));
    });
  }

  function operationId() {
    if (window.crypto?.randomUUID) return window.crypto.randomUUID();
    return `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  }

  function rewardText(reward) {
    return `${reward.emoji} ${reward.name} ×${reward.amount}`;
  }

  function requirements(contact) {
    const lines = [];
    const hints = new Set();
    for (const cost of contact.agent_costs) {
      const count = available(cost);
      lines.push(`${cost.emoji} ${cost.name} · ${count}/${cost.amount}`);
      if (count < cost.amount) {
        hints.add(cost.id === "informant" ? "Следите за набором в группе."
          : ["resident", "illegal_agent"].includes(cost.id) ? "Обратитесь к Начальнику операций."
          : "Нужных агентов можно получить у Куратора.");
      }
    }
    for (const cost of contact.item_costs) {
      const item = state.inventory.items.find(entry => entry.id === cost.id);
      const count = item?.exchangeable_amount ?? 0;
      lines.push(`${cost.emoji} ${cost.name} · ${count}/${cost.amount}`);
      if (count < cost.amount) {
        if (item?.amount > count) hints.add("Надетую или использованную копию обменять нельзя.");
        hints.add("Новые предметы ищите в тайниках.");
      }
    }
    return {ready: hints.size === 0, lines: [...lines, ...hints]};
  }

  function renderContacts() {
    const target = $("contact-list");
    clear(target);
    if (!state.contacts.length) {
      empty(target, "Постоянные контакты пока недоступны.");
      return;
    }
    const chat = selectedChat();
    // A pending S1 request can only be replayed against the same economy.
    const key = state.season?.economy_reset ? `spy-contact:s2:${chat}` : `spy-contact:${chat}`;
    let pending;
    try {
      pending = chat && JSON.parse(window.localStorage.getItem(key) || "null");
    } catch (_) {
      empty(target, "Для безопасного повтора обмена нужен доступ к хранилищу приложения.");
      return;
    }
    if (pending) target.append(element("div", "empty", "Ответ на обмен не получен. Повторите тот же запрос без повторного списания."));
    state.contacts.forEach((contact) => {
      const retry = pending?.recipe_id === contact.id;
      const {ready, lines} = requirements(contact);
      const disabled = !economyAvailable() || !chat || (!retry && (!!pending || !ready));
      if ($("available-only").checked && disabled && !retry) return;
      const costs = [...contact.agent_costs, ...contact.item_costs]
        .map((cost) => `${cost.emoji} ${cost.name} ×${cost.amount}`);
      const exchange = () => {
        if (!chat || chat !== selectedChat()) return;
        return mutate(
          "contacts/exchange",
          pending || { recipe_id: contact.id, operation_id: operationId() },
          (result) => `Получено: ${rewardText(result.reward)}.`,
          key
        );
      };
      const button = actionButton(retry ? "Повторить запрос" : "Обменять", () => {
        if (retry) return exchange();
        confirmAction(`Провести обмен? Будет списано: ${costs.join(", ")}.`, exchange);
      });
      button.disabled = disabled;
      target.append(row(
        contact.reward.emoji,
        contact.name,
        [contact.npc_name, ...lines, `Получите · ${rewardText(contact.reward)}`].join("\n"),
        button,
        "contact-row"
      ));
    });
    if (!target.firstChild) empty(target, "Нет доступных сделок. Отключите фильтр, чтобы посмотреть условия.");
  }
  $("available-only").addEventListener("change", renderContacts);

  function renderAchievements() {
    const archive = state.achievements;
    $("achievement-summary").textContent = `${archive.unlocked}/${archive.total} · ${archive.points} очков`;
    $("title-clear").disabled = !archive.title_id;
    $("achievements-seen").disabled = !archive.new_count;
    const target = $("achievement-list");
    clear(target);
    const seasonal = entry => /^s[12]/.test(entry.id);
    const ordered = [...archive.entries].sort((a,b) => Number(seasonal(b)) - Number(seasonal(a)));
    if (ordered.some(seasonal)) {
      target.append(element("h3", "eyebrow", "Сезонные награды"));
    }
    ordered.forEach((entry, index) => {
      if (index && !seasonal(entry) && seasonal(ordered[index-1])) {
        target.append(element("h3", "eyebrow", "Карьера"));
      }
      const selected = archive.title_id === entry.id;
      const button = actionButton(selected ? "Выбран" : "Титул", () =>
        mutate("achievements/title", { achievement_id: entry.id }, "Титул обновлён."));
      button.disabled = !entry.unlocked || selected;
      const progress = entry.target === null ? "" : ` · ${entry.progress}/${entry.target}`;
      const note = entry.note ? `\n«${entry.note}»` : "";
      const medal = seasonal(entry) && {gold:"🥇",silver:"🥈",bronze:"🥉"}[entry.id.slice(2)];
      const card = row(
        entry.unlocked && medal ? medal : entry.is_new ? "🆕" : entry.unlocked ? "🎖" : "🔒",
        entry.is_new && medal ? `${entry.name} · новое` : entry.name,
        `${entry.description}${progress} · ${entry.points} очков${note}`,
        entry.unlocked ? button : "",
        "achievement-row"
      );
      if (entry.unlocked && entry.points >= 50) card.classList.add("achievement-rare");
      target.append(card);
    });
  }

  function render() {
    renderOverview();
    renderAgents();
    renderInventory();
    renderContacts();
    if (season) season.render();
    else renderLeaderboard();
    renderAchievements();
    slots?.render();
  }

  async function reload() {
    const request = ++version;
    const next = await api("state");
    if (request !== version) return;
    if (next.slots) await slots?.restore(next.slots.storage_key);
    if (request !== version) return;
    state = next;
    loadedAt = Date.now();
    render();
  }

  async function refresh() {
    if (mutationInFlight || expired || !state) return;
    const expected = version + 1;
    try {
      await reload();
    } catch (error) {
      if (version === expected) showNotice(error.message, true);
    }
  }

  function haptic(kind) {
    if (supports("6.1")) tg?.HapticFeedback?.notificationOccurred?.(kind);
  }

  async function mutate(path, payload, successMessage, pendingKey = null) {
    if (!beginMutation()) return;
    hideNotice();
    try {
      const body = JSON.stringify(payload);
      let replay = false;
      if (pendingKey) {
        try {
          const saved = window.localStorage.getItem(pendingKey);
          if (saved && saved !== body) return renderContacts();
          replay = !!saved;
          window.localStorage.setItem(pendingKey, body);
        } catch (_) {
          showNotice("Не удалось сохранить обмен. Проверьте доступ к хранилищу приложения.", true);
          return;
        }
      }
      let result;
      try {
        const signal = window.AbortSignal?.timeout?.(15000);
        result = await api(path, { method: "POST", body, signal });
        if (typeof result?.ok !== "boolean") throw new Error("Центр не подтвердил результат операции.");
      } catch (error) {
        haptic("error");
        if (pendingKey) renderContacts();
        if (path === "season/action" && !expired) {
          // A lost response may have already consumed the one personal attempt.
          try {
            await reload();
            showNotice("Ответ на запрос потерян. Проверьте обновлённое дело.", true);
          } catch (_) {
            season.uncertain();
            showNotice("Связь потеряна. Обновите досье, чтобы проверить результат.", true);
          }
        } else showNotice(error.message, true);
        return;
      }
      if (pendingKey) {
        try {
          if (window.localStorage.getItem(pendingKey) === body) window.localStorage.removeItem(pendingKey);
        } catch (_) { /* A replay is safe. */ }
        renderContacts();
      }
      const message = result.ok
        ? (typeof successMessage === "function" ? successMessage(result) : successMessage)
        : path === "season/action" && result.status === "locked"
          ? (payload.action === "vote" ? "Сначала отправьте версию." : "Дождитесь второй улики.")
        : statusMessages[result.status] || "Центр отклонил операцию.";
      if (!replay && !result.replayed) haptic(result.ok ? "success" : "error");
      try {
        await reload();
        showNotice(message, !result.ok);
      } catch (_) {
        if (path === "season/action") season.uncertain();
        showNotice(`${message} Не удалось обновить досье. Откройте его заново.`, true);
      }
    } finally {
      mutationInFlight = false;
    }
  }

  function confirmAction(message, callback) {
    const snapshot = state;
    function confirmed() {
      if (snapshot === state) callback();
      else showNotice("Досье изменилось. Проверьте выбор ещё раз.", true);
    }
    if (supports("6.2") && tg?.showConfirm) tg.showConfirm(message, (ok) => ok && confirmed());
    else if (window.confirm(message)) confirmed();
  }

  $("title-clear").addEventListener("click", () =>
    mutate("achievements/title", { achievement_id: null }, "Титул снят."));
  $("achievements-seen").addEventListener("click", () =>
    mutate("achievements/seen", {
      achievement_ids: state.achievements.entries.filter((e) => e.is_new).map((e) => e.id)
    }, "Архив просмотрен."));

  $("prestige-button").addEventListener("click", () => {
    confirmAction("Списать указанных агентов и повысить репутацию?", () => {
      mutate("prestige", { expected_reputation: state.prestige.expected_reputation }, "Репутация повышена.");
    });
  });

  $("death-practice")?.addEventListener("click", async () => {
    if (!beginMutation()) return;
    $("death-practice").disabled = true;
    try {
      const result = await api("death/practice", { method: "POST", body: "{}" });
      window.location.assign(result.url);
    } catch (error) {
      showNotice(error.message, true);
    } finally {
      mutationInFlight = false;
      $("death-practice").disabled = !economyAvailable();
    }
  });

  $("agency-button").addEventListener("click", () => {
    confirmAction("Учредить службу? Требуемые агенты будут списаны, репутация сброшена.", () => {
      mutate("agency", { expected_level: state.agency.expected_level }, "Новый уровень службы учреждён.");
    });
  });

  function syncBack() {
    if (expired || (activePanel === "overview" && !season?.isOpen())) back?.hide?.();
    else back?.show?.();
  }

  function navigate(target) {
    activePanel = target;
    const network = ["agents", "inventory", "progression"].includes(target);
    const parent = network ? "agents" : ["slots", "achievements"].includes(target) ? "more" : target;
    $("network-tabs").hidden = !network;
    document.querySelectorAll("#network-tabs button").forEach(button =>
      button.setAttribute("aria-pressed", String(button.dataset.target === target)));
    document.querySelectorAll(".nav-button").forEach(button => {
      const active = button.dataset.target === parent;
      button.classList.toggle("active", active);
      if (active) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    });
    document.querySelectorAll(".panel").forEach(panel => panel.classList.toggle("active", panel.id === target));
    if (target === "overview") season?.close();
    syncBack();
    hideNotice();
    window.scrollTo({ top: 0, behavior: "auto" });
    if (Date.now() - loadedAt > 30000) refresh();
  }

  document.querySelectorAll("[data-target]").forEach(button =>
    button.addEventListener("click", () => navigate(button.dataset.target)));
  back?.onClick?.(() => navigate(["slots", "achievements"].includes(activePanel) ? "more" : "overview"));
  $("refresh").addEventListener("click", refresh);
  $("return-chat").addEventListener("click", () => tg?.close?.());
  document.addEventListener?.("visibilitychange", () => { if (!document.hidden) refresh(); });
  window.addEventListener?.("pageshow", event => { if (event.persisted) refresh(); });
  if (supports("8.0")) tg?.onEvent?.("activated", () => {
    if (Date.now() - loadedAt > 1000) refresh();
  });

  async function boot() {
    tg?.ready();
    tg?.expand();
    // Generic season links carry no chat hint. Only a /spy launch overrides the last choice.
    const route = tg?.initDataUnsafe?.start_param;
    if (route && !route.startsWith("s2_")) rememberChat("");
    try {
      await reload();
      $("loading").classList.add("hidden");
      $("content").classList.remove("hidden");
      $("navigation").classList.remove("hidden");
      $("refresh").classList.remove("hidden");
      season?.launch(route);
    } catch (error) {
      $("loading").classList.add("hidden");
      showNotice(error.message || "Не удалось открыть защищённый канал.", true);
    }
  }

  boot();
})();
