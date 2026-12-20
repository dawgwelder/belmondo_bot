(() => {
  "use strict";

  const tg = window.Telegram?.WebApp;
  const initData = tg?.initData || "";
  const CHAT_STORAGE_KEY = "spy-app:chat";
  let state = null;
  let mutationInFlight = false;

  // Opaque per-user chat handle issued by the backend; never a numeric ID.
  function storedChat() {
    try {
      return window.localStorage.getItem(CHAT_STORAGE_KEY) || "";
    } catch (error) {
      return "";
    }
  }

  function rememberChat(handle) {
    try {
      if (handle) window.localStorage.setItem(CHAT_STORAGE_KEY, handle);
      else window.localStorage.removeItem(CHAT_STORAGE_KEY);
    } catch (error) {
      /* storage may be unavailable inside some Telegram clients */
    }
  }

  const $ = (id) => document.getElementById(id);
  const notice = $("notice");
  const slots = window.SpySlots ? new window.SpySlots({
    api, reload, getState: () => state, operationId,
    beginMutation: () => {
      if (mutationInFlight) return false;
      mutationInFlight = true;
      return true;
    },
    endMutation: () => { mutationInFlight = false; }
  }) : null;

  const statusMessages = {
    insufficient_resources: "Недостаточно ресурсов. Для обмена нужны новые ненадетые предметы.",
    already_equipped: "Этот предмет уже экипирован.",
    no_free_slot: "Все слоты экипировки заняты.",
    not_owned: "Предмета больше нет в инвентаре.",
    not_equipped: "Этот слот уже пуст.",
    invalid_slot: "Слот экипировки устарел.",
    stale: "Досье изменилось. Данные обновлены.",
    max_level: "Достигнут максимальный уровень службы.",
    disabled: "Операция сейчас недоступна в этом чате.",
    wrong_chat: "Этот обмен относится к другому чату.",
    invalid_recipe: "Этот контакт не проводит такую сделку."
  };

  function showNotice(message, isError = false) {
    notice.textContent = message;
    notice.classList.remove("hidden", "error");
    if (isError) notice.classList.add("error");
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function hideNotice() {
    notice.classList.add("hidden");
  }

  function selectedChat() {
    return state?.context.chats?.find((chat) => chat.selected)?.handle;
  }

  async function api(path, options = {}) {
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

  function renderCosts(target, costs) {
    clear(target);
    costs.forEach((cost) => {
      target.append(element("span", "cost", `${cost.emoji} ${cost.name} ×${cost.amount}`));
    });
  }

  function row(icon, title, meta, side, modifier) {
    const wrapper = element("article", "list-row");
    if (modifier) wrapper.classList.add(modifier);
    const main = element("div", "row-main");
    main.append(element("span", "row-icon", icon));
    const labels = element("div", "row-copy");
    labels.append(element("span", "row-title", title));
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
    if (mutationInFlight) {
      event.target.value = selectedChat();
      return;
    }
    mutationInFlight = true;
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

  function renderOverview() {
    const profile = state.profile;
    $("identity").textContent = [profile.username || "Скрытый агент", state.achievements.title].filter(Boolean).join(" · ");
    $("achievement-notice").textContent = state.achievements.new_count
      ? `🎖 Новые заслуги: ${state.achievements.new_count}. Откройте архив «Заслуги».`
      : `🎖 Заслуги: ${state.achievements.unlocked}/${state.achievements.total} · ${state.achievements.points} очков`;
    $("total-agents").textContent = profile.total_agents;
    $("reputation").textContent = profile.reputation;
    $("agency-level").textContent = `${profile.agency_level}/${profile.agency_max_level}`;

    const context = state.context;
    $("network-light").classList.toggle("live", context.network_enabled);
    if (!context.chat_bound) {
      $("network-title").textContent = "Личное досье";
      $("network-copy").textContent = "Напишите в игровом чате или вызовите /spy — после этого кабинет откроется с полным доступом.";
    } else if (!context.network_enabled) {
      $("network-title").textContent = "Сеть не активирована";
      $("network-copy").textContent = "Попросите master включить Spy Clicker в этом чате.";
    } else {
      $("network-title").textContent = context.active_event ? "В чате идёт операция" : "Сеть активна";
      $("network-copy").textContent = `Активность ${context.activity_score.toFixed(1)} · профиль ${context.activity_profile}. События остаются в Telegram-чате.`;
    }
    renderChatSwitcher(context.chats || []);

    renderCosts($("prestige-costs"), state.prestige.costs);
    $("prestige-button").disabled = !context.can_mutate;
    if ($("death-practice")) $("death-practice").disabled = !context.can_mutate;

    const agency = state.agency;
    $("agency-title").textContent = agency.at_cap
      ? "Максимальный уровень достигнут"
      : `Уровень ${profile.agency_level + 1}`;
    $("agency-copy").textContent = agency.at_cap
      ? `Постоянный бонус редкого результата: +${agency.rare_bonus_percent}%.`
      : `Нужно репутации: ${agency.required_reputation}. После учреждения репутация сбросится, остальные ресурсы сохранятся.`;
    renderCosts($("agency-costs"), agency.costs);
    $("agency-button").disabled = !context.can_mutate || agency.at_cap;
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
        side.disabled = !state.context.can_mutate;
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
        `Tier 3+: ${entry.rare_agents} · репутация ${entry.reputation} · служба ${entry.agency_level}`,
        String(entry.total_agents)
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

  function renderContacts() {
    const target = $("contact-list");
    clear(target);
    if (!state.contacts.length) {
      empty(target, "Постоянные контакты пока недоступны.");
      return;
    }
    const chat = selectedChat();
    const key = `spy-contact:${chat}`;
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
      button.disabled = !state.context.can_mutate || !chat || (!!pending && !retry);
      target.append(row(
        contact.reward.emoji,
        contact.name,
        `${contact.npc_name}\nСтоимость: ${costs.join(" · ")}\nРезультат: ${rewardText(contact.reward)}`,
        button,
        "contact-row"
      ));
    });
  }

  function renderAchievements() {
    const archive = state.achievements;
    $("achievement-summary").textContent = `${archive.unlocked}/${archive.total} · ${archive.points} очков`;
    $("title-clear").disabled = !archive.title_id;
    $("achievements-seen").disabled = !archive.new_count;
    const target = $("achievement-list");
    clear(target);
    archive.entries.forEach((entry) => {
      const selected = archive.title_id === entry.id;
      const button = actionButton(selected ? "Выбран" : "Титул", () =>
        mutate("achievements/title", { achievement_id: entry.id }, "Титул обновлён."));
      button.disabled = !entry.unlocked || selected;
      const progress = entry.target === null ? "" : ` · ${entry.progress}/${entry.target}`;
      const note = entry.note ? `\n«${entry.note}»` : "";
      const card = row(
        entry.is_new ? "🆕" : entry.unlocked ? "🎖" : "🔒",
        entry.name,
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
    renderLeaderboard();
    renderAchievements();
    slots?.render();
  }

  async function reload() {
    const next = await api("state");
    if (next.slots) await slots?.restore(next.slots.storage_key);
    state = next;
    render();
  }

  async function mutate(path, payload, successMessage, pendingKey = null) {
    if (mutationInFlight) return;
    mutationInFlight = true;
    hideNotice();
    try {
      const body = JSON.stringify(payload);
      if (pendingKey) {
        try {
          const saved = window.localStorage.getItem(pendingKey);
          if (saved && saved !== body) return renderContacts();
          window.localStorage.setItem(pendingKey, body);
        } catch (_) {
          showNotice("Не удалось сохранить обмен. Проверьте доступ к хранилищу приложения.", true);
          return;
        }
      }
      let result;
      try {
        const signal = pendingKey ? window.AbortSignal?.timeout?.(15000) : undefined;
        result = await api(path, { method: "POST", body, signal });
        if (typeof result?.ok !== "boolean") throw new Error("Центр не подтвердил результат операции.");
      } catch (error) {
        tg?.HapticFeedback?.notificationOccurred("error");
        if (pendingKey) renderContacts();
        showNotice(error.message, true);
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
        : statusMessages[result.status] || "Центр отклонил операцию.";
      tg?.HapticFeedback?.notificationOccurred(result.ok ? "success" : "error");
      try {
        await reload();
        showNotice(message, !result.ok);
      } catch (_) {
        showNotice(`${message} Не удалось обновить досье. Откройте его заново.`, true);
      }
    } finally {
      mutationInFlight = false;
    }
  }

  function confirmAction(message, callback) {
    if (tg?.showConfirm) tg.showConfirm(message, (confirmed) => confirmed && callback());
    else if (window.confirm(message)) callback();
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
    if (mutationInFlight) return;
    mutationInFlight = true;
    $("death-practice").disabled = true;
    try {
      const result = await api("death/practice", { method: "POST", body: "{}" });
      window.location.assign(result.url);
    } catch (error) {
      showNotice(error.message, true);
    } finally {
      mutationInFlight = false;
      $("death-practice").disabled = !state?.context.can_mutate;
    }
  });

  $("agency-button").addEventListener("click", () => {
    confirmAction("Учредить службу? Требуемые агенты будут списаны, репутация сброшена.", () => {
      mutate("agency", { expected_level: state.agency.expected_level }, "Новый уровень службы учреждён.");
    });
  });

  document.querySelectorAll("[data-target]").forEach((button) => {
    button.addEventListener("click", () => {
      document.querySelectorAll(".nav-button").forEach((item) => item.classList.toggle("active", item.dataset.target === button.dataset.target));
      document.querySelectorAll(".panel").forEach((panel) => panel.classList.toggle("active", panel.id === button.dataset.target));
      window.scrollTo({ top: 0, behavior: "auto" });
    });
  });

  async function boot() {
    tg?.ready();
    tg?.expand();
    // A /spy link carries a chat hint; let it win over a remembered choice.
    if (tg?.initDataUnsafe?.start_param) rememberChat("");
    try {
      await reload();
      $("loading").classList.add("hidden");
      $("content").classList.remove("hidden");
      $("navigation").classList.remove("hidden");
    } catch (error) {
      $("loading").classList.add("hidden");
      showNotice(error.message || "Не удалось открыть защищённый канал.", true);
    }
  }

  boot();
})();
