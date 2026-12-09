"use strict";
const el = (id) => document.getElementById(id);
const set = (id, value) => { el(id).textContent = value; };
const euros = new Intl.NumberFormat("de-DE", { style: "currency", currency: "EUR", maximumFractionDigits: 0 });
const formatTime = (time) => new Date(time * 1000).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit", timeZone: "Europe/Berlin" });
const formatDate = (time) => new Date(time * 1000).toLocaleString("de-DE", { dateStyle: "short", timeStyle: "short", timeZone: "Europe/Berlin" });
const sourceNames = {
  rules: "Spielregeln", manual: "Manuell · Spielregeln", gemini: "Von Gemini entschieden", fallback: "Spielregeln · Ersatzlauf",
  gemini_pending: "Gemini läuft", gemini_skipped: "Gemini-Lauf ohne Ausführung", scheduled: "Gemini vorgesehen"
};
const decisionNames = { gemini: "Gemini", rules: "Spielregeln", fallback: "Spielregeln · Ersatzlauf" };
const actionNames = {
  lineup: "Aufstellung", bid: "Gebot", raise_bid: "Gebot erhöhen", withdraw_bid: "Gebot zurückziehen",
  sell: "Sofortverkauf", list: "Einstellen", accept: "Angebot annehmen"
};
const priorities = { mid: "Mid", high: "High", top: "Top Priority" };
const priorityOrder = { mid: 1, high: 2, top: 3 };
const bidStatuses = {
  eligible: "Gebot möglich", owned: "Im eigenen Kader", open_bid: "Eigenes Gebot offen",
  player_status: "Spielerstatus sperrt Gebot", uncertain_budget: "Offene Gebote werden geprüft",
  listing_data: "Angebotsdaten fehlen", budget: "Über Gebotsbudget", rules: "Kein Kaufkandidat nach den Regeln",
  priority_budget: "Transferpriorität · wartet auf Budget", priority_reserved: "Budget für Transferpriorität reserviert",
};
const states = { attempted: "Ausgang offen", sent: "Bestätigt", simulated: "Simuliert" };

const pointsFormat = new Intl.NumberFormat("de-DE", { maximumFractionDigits: 1 });
const premiumFormat = new Intl.NumberFormat("de-DE", { maximumFractionDigits: 2 });
const positions = { 1: "TW", 2: "ABW", 3: "MF", 4: "ANG" };
const money = (value) => Number.isFinite(value) ? euros.format(value) : "–";
let displayedMarket = null;
let displayedScores = {};

function fillTable(id, rows, columns, emptyMessage) {
  const elements = rows.map((row) => {
    const tr = document.createElement("tr");
    for (const value of row) tr.insertCell().textContent = value ?? "–";
    return tr;
  });
  if (!elements.length) {
    const row = document.createElement("tr");
    const cell = row.insertCell();
    cell.colSpan = columns;
    cell.textContent = emptyMessage;
    elements.push(row);
  }
  el(id).replaceChildren(...elements);
}

function showNotice(id, text) {
  set(id, text);
  el(id).hidden = !text;
}

function renderMarket() {
  const filter = el("market-filter").value.trim().toLocaleLowerCase("de");
  const rows = (displayedMarket ?? [])
    .filter((player) => String(player.name).toLocaleLowerCase("de").includes(filter))
    .sort((a, b) => {
      const first = displayedScores[a.id];
      const second = displayedScores[b.id];
      return Number(second?.user_priority ?? false) - Number(first?.user_priority ?? false)
        || Number(second?.fills_lineup_slot ?? false) - Number(first?.fills_lineup_slot ?? false)
        || (priorityOrder[second?.priority] ?? 0) - (priorityOrder[first?.priority] ?? 0)
        || (second?.score ?? Math.max(second?.points_score ?? -1, second?.trade_score ?? -1))
           - (first?.score ?? Math.max(first?.points_score ?? -1, first?.trade_score ?? -1));
    })
    .map((player) => {
      const known = Number.isFinite(player.forecast) && Number.isFinite(player.market_value);
      const change = known ? player.forecast - player.market_value : null;
      const score = displayedScores[player.id];
      const recentPoints = score?.recent_matches?.map((match) => pointsFormat.format(match.points)).join(" · ");
      const opponents = score?.fixtures?.map(({team, location}) =>
        `${team} (${location === "home" ? "H" : "A"})`).join(", ");
      return [
        player.name, money(player.market_value), money(player.asking_price), money(player.forecast),
        change === null ? "–" : (change > 0 ? "+" : "") + money(change),
        { advisor: "Trading Advisor", trend: "Marktwert-Trend", sparse_trend: "Trend aus wenigen Messwerten",
          baseline: "Basiswert · unverändert" }[player.forecast_source] ?? "Keine Daten",
        recentPoints || "Keine Spielpunkte verfügbar",
        Number.isFinite(score?.points_score) ? pointsFormat.format(score.points_score) : "Formdaten fehlen",
        Number.isFinite(score?.trade_score) ? pointsFormat.format(score.trade_score)
          : player.forecast_source === "baseline" ? "Kein Trend" : known ? "Preis fehlt" : "Prognose fehlt",
        opponents || "Gegnerdaten fehlen",
        bidStatuses[score?.bid_status] ?? "–",
      ];
    });
  const empty = displayedMarket === null ? "Noch kein Marktstand verfügbar."
    : filter ? "Keine Spieler gefunden." : "Der Transfermarkt ist leer.";
  fillTable("market-inventory", rows, 11, empty);
}

function renderOverview(data) {
  const overview = data.snapshot?.overview;
  for (const [section, count] of [["starters", "starter-count"], ["bench", "bench-count"]]) {
    const selection = overview?.[section];
    set(count, Array.isArray(selection) ? selection.length : "");
    const rows = (selection ?? []).map((player) => [
      player.name, positions[player.position],
      Number.isFinite(player.average_points) ? `${pointsFormat.format(player.average_points)} · ${player.games} Sp.` : "–"
    ]);
    const empty = selection == null ? "Aktuelle Aufstellung nicht eindeutig abrufbar."
      : section === "starters" ? "Keine Spieler aufgestellt." : "Keine Spieler auf der Bank.";
    fillTable(section, rows, 3, empty);
  }
  displayedMarket = overview?.market ?? null;
  displayedScores = data.snapshot?.market_scores ?? {};
  renderMarket();

  const bids = overview?.bids ?? [];
  fillTable("open-bids", bids.map((bid) => [
    bid.player, money(bid.amount),
    Number.isFinite(bid.expires) && data.snapshot_at ? formatDate(data.snapshot_at + bid.expires) : "–",
    bid.source === "kickbase" ? "Offen laut Kickbase" : "Im Journal · offen unbestätigt"
  ]), 4, overview?.bids_identified ? "Keine offenen Gebote gefunden." : "Gebote konnten noch nicht zugeordnet werden.");
  showNotice("bid-coverage", overview?.bids_partial ? "Kickbase meldet Angebotsdaten teilweise unvollständig." : "");

  const history = overview?.history;
  fillTable("trades", (history?.rows ?? []).map((trade) => [
    trade.date && Number.isFinite(Date.parse(trade.date)) ? formatDate(Date.parse(trade.date) / 1000) : "–",
    trade.name, trade.side === "buy" ? "Kauf" : "Verkauf", money(trade.amount)
  ]), 4, history ? "Keine abgeschlossenen Transfers gefunden." : "Transferhistorie noch nicht verfügbar.");
  const historyNote = overview?.history_at ? `Abruf ${formatDate(overview.history_at)}` : "";
  showNotice("history-status", [
    historyNote, history?.rows?.length === 100 ? "Letzte 100 Transfers" : "",
    history?.partial ? "Kickbase-Aktivitätsliste kann unvollständig sein" : ""
  ].filter(Boolean).join(" · "));
}

el("market-filter").addEventListener("input", renderMarket);

let requestInProgress = false;
let latestCycle = 0;
let manualAfter = null;
let intervalMinutes;
let llmEnabled;

function renderCadence(schedule) {
  intervalMinutes = schedule.interval / 60;
  const cadence = intervalMinutes === 1 ? "Jede Minute" : `Alle ${intervalMinutes} Minuten`;
  set("cadence", `${cadence} · ${llmEnabled ? "abwechselnd Spielregeln und Gemini" : "Gemini-Schlüssel fehlt"}`);
  showNotice("next-run", schedule.next_run_at ? `Nächster automatischer Lauf ${formatDate(schedule.next_run_at)}` : "");
}

function renderPriority(priority, scores) {
  const status = priority && bidStatuses[scores?.[priority.id]?.bid_status];
  showNotice("transfer-priority", priority ? [`Transferpriorität ${priority.name}`, status].filter(Boolean).join(" · ") : "");
}

function geminiActionCount(cycle, mode) {
  if (cycle.source !== "gemini" || cycle.gemini_actions == null) return "";
  if (cycle.gemini_actions === 0) {
    return mode === "live" ? "Keine von Kickbase bestätigte Gemini-Aktion" : "Keine simulierte Gemini-Aktion";
  }
  const action = cycle.gemini_actions === 1 ? "Aktion" : "Aktionen";
  return mode === "live"
    ? `${cycle.gemini_actions} ${action} von Kickbase bestätigt`
    : `${cycle.gemini_actions} ${action} simuliert`;
}

function render(data) {
  const snapshot = data.snapshot;
  const last = data.cycles[0];
  latestCycle = last?.number ?? 0;
  if (manualAfter !== null) {
    const manual = data.cycles.find((cycle) => cycle.manual && cycle.number > manualAfter);
    if (manual?.state === "done" || manual?.state === "error") {
      const result = manual.state === "error" ? "Manueller Durchlauf abgebrochen. Details stehen im App-Log."
        : manual.source === "gemini_skipped" ? sourceNames.gemini_skipped
        : manual.source === "gemini" ? "Gemini-Lauf abgeschlossen"
        : "Manueller Durchlauf abgeschlossen.";
      set("manual-status", [result, geminiActionCount(manual, data.mode), manual.reason].filter(Boolean).join(" · "));
      manualAfter = null;
    }
  }
  const playerName = (id) => snapshot?.players[id] ?? id;
  set("league", `Liga ${data.league}`);
  set("mode", data.mode === "live" ? "Live-Betrieb" : "Testmodus");
  set("manual-confirmation", data.mode === "live"
    ? "Der Manager kann jetzt echte Aktionen in dieser Liga ausführen."
    : "Der Manager protokolliert die geplanten Aktionen im Testmodus.");
  el("manual-run").hidden = !data.manual_enabled;
  el("manual-gemini").hidden = !data.llm_enabled;
  el("manual-run").disabled = data.busy || requestInProgress;
  set("budget", snapshot ? euros.format(snapshot.available) : "–");
  set("market", snapshot?.market_count ?? "–");
  set("squad", snapshot?.squad_count ?? "–");
  set("last", last ? formatTime(last.started) : "–");
  set("source", last ? sourceNames[last.source] : "");
  llmEnabled = data.llm_enabled;
  renderCadence(data);
  renderPriority(data.transfer_priority, snapshot?.market_scores);
  el("interval-change").hidden = !data.manual_enabled;
  [el("interval-minutes").min, el("interval-minutes").max] = data.interval_limits;
  const matchday = snapshot?.matchday ?? snapshot?.friday;
  showNotice("matchday-status", matchday ? [
    matchday.checkpoint ? `Spieltag ${formatDate(matchday.checkpoint)}` : "Spieltagstermin noch offen",
    `${matchday.lineup_slots}/11 Startplätze besetzbar`,
    matchday.bids_unconfirmed ? "Offene Gebote werden geprüft" : `${money(matchday.budget_after_bids)} nach offenen Geboten`,
    Number.isFinite(matchday.active_credit) ? `${money(matchday.active_credit)} Trading-Kreditlinie` : ""
  ].filter(Boolean).join(" · ") : "");
  el("chat-form").hidden = !data.chat_enabled;
  showNotice("chat-availability", data.chat_enabled ? "" : "Der Chat braucht einen Gemini-Schlüssel und einen Dashboard-Zugriffscode.");

  renderOverview(data);
  const transferPlan = el("transfer-plan");
  const plans = snapshot?.transfer_plan ?? [];
  transferPlan.hidden = !plans.length;
  transferPlan.replaceChildren(...plans.map((plan) => {
    const row = document.createElement("li");
    const title = document.createElement("strong");
    title.textContent = `${actionNames[plan.kind]} · ${plan.player}`;
    const detail = document.createElement("p");
    const score = Number.isFinite(plan.score) ? `${pointsFormat.format(plan.score)}/100` : "";
    const change = Number.isFinite(plan.forecast_change) ? `MW-Trend ${money(plan.forecast_change)}` : "";
    const price = Number.isFinite(plan.price) ? money(plan.price) : "";
    const overpay = Number.isFinite(plan.overpay_pct) ? `+${premiumFormat.format(plan.overpay_pct)} %` : "";
    detail.textContent = [decisionNames[plan.decision_source], plan.reason, priorities[plan.priority], score, price,
      overpay, change].filter(Boolean).join(" · ");
    row.append(title, detail);
    return row;
  }));
  const lineup = snapshot?.lineup;
  set("shape", lineup?.type ?? "");
  set("snapshot", snapshot ? `Stand ${formatDate(data.snapshot_at)}` : "");
  const pitch = el("pitch");
  pitch.replaceChildren();
  if (lineup) {
    let start = 0;
    for (const count of [1, ...lineup.type.split("-").map(Number)]) {
      const row = document.createElement("div");
      row.className = "line";
      for (const id of lineup.players.slice(start, start + count)) {
        const player = document.createElement("span");
        player.className = "player";
        const estimate = snapshot?.playing_time?.[id];
        player.textContent = estimate ? `${playerName(id)} · ${estimate.percentage} %` : playerName(id);
        if (estimate) {
          player.title = `Anteil der Spiele mit mindestens 60 Minuten · ${estimate.games} Spiele erfasst`;
        }
        row.appendChild(player);
      }
      pitch.appendChild(row);
      start += count;
    }
  } else {
    const message = document.createElement("p");
    message.className = "empty";
    message.textContent = "Noch keine vollständige Aufstellung geplant.";
    pitch.appendChild(message);
  }

  el("cycles").replaceChildren(...data.cycles.map((cycle) => {
    const item = document.createElement("li");
    const time = document.createElement("time");
    time.textContent = formatDate(cycle.started);
    item.append(time, `Lauf ${cycle.number} · ${sourceNames[cycle.source]}`);
    const status = document.createElement("p");
    const state = { running: "Läuft", error: "Abgebrochen", done: "Abgeschlossen" };
    status.textContent = [state[cycle.state], geminiActionCount(cycle, data.mode), cycle.reason].filter(Boolean).join(" · ");
    item.append(status);
    return item;
  }));

  const rows = data.actions.map((action) => {
    const row = document.createElement("tr");
    for (const value of [
      formatDate(action.at), actionNames[action.kind],
      action.kind === "lineup" ? action.details?.type : playerName(action.target),
      action.amount ? euros.format(action.amount) : "–", decisionNames[action.decision_source], states[action.state]
    ]) {
      row.insertCell().textContent = value ?? "–";
    }
    return row;
  });
  if (!rows.length) {
    const row = document.createElement("tr");
    const cell = row.insertCell();
    cell.colSpan = 6;
    cell.textContent = "Noch keine Spielaktionen protokolliert.";
    rows.push(row);
  }
  el("actions").replaceChildren(...rows);
}

const dialog = el("manual-dialog");
el("manual-run").addEventListener("click", () => dialog.showModal());
el("manual-cancel").addEventListener("click", () => dialog.close());
dialog.addEventListener("close", () => el("manual-form").reset());
el("manual-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const token = el("control-token").value.trim();
  const useGemini = event.submitter === el("manual-gemini");
  const after = latestCycle;
  dialog.close();
  requestInProgress = true;
  el("manual-run").disabled = true;
  try {
    const response = await fetch(useGemini ? "/api/run/gemini" : "/api/run", {
      method: "POST",
      headers: { "X-Kickbase-Control": token },
    });
    const messages = {
      202: useGemini ? "Gemini-Lauf angefordert." : "Manueller Durchlauf angefordert.",
      401: "Der Zugriffscode stimmt nicht.",
      403: "Der manuelle Start ist für diese Seite gesperrt.",
      409: "Ein Durchlauf läuft bereits oder wurde angefordert.",
      503: "Gemini-Schlüssel fehlt.",
    };
    if (response.status === 202) manualAfter = after;
    set("manual-status", messages[response.status] ?? "Manueller Start fehlgeschlagen.");
  } catch {
    set("manual-status", "Der Server ist gerade nicht erreichbar.");
  } finally {
    el("manual-status").hidden = false;
    requestInProgress = false;
    if (el("manual-status").textContent === "Der Zugriffscode stimmt nicht.") {
      el("manual-run").disabled = false;
    }
  }
});

const intervalDialog = el("interval-dialog");
const intervalForm = el("interval-form");
const intervalField = el("interval-minutes");
const intervalSave = el("interval-save");
el("interval-change").addEventListener("click", () => {
  intervalField.value = intervalMinutes;
  showNotice("interval-status", "");
  intervalDialog.showModal();
});
el("interval-cancel").addEventListener("click", () => intervalDialog.close());
intervalDialog.addEventListener("cancel", (event) => {
  if (intervalSave.disabled) event.preventDefault();
});
intervalDialog.addEventListener("close", () => {
  intervalForm.reset();
  showNotice("interval-error", "");
});
intervalForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const token = el("interval-token").value.trim();
  if (!token || intervalSave.disabled) return;
  intervalSave.disabled = el("interval-cancel").disabled = true;
  showNotice("interval-error", "");
  try {
    const response = await fetch("/api/interval", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Kickbase-Control": token },
      body: JSON.stringify({ minutes: intervalField.valueAsNumber }),
    });
    const payload = (response.headers.get("content-type") ?? "").includes("application/json")
      ? await response.json() : {};
    if (response.ok) {
      renderCadence(payload);
      intervalDialog.close();
      showNotice("interval-status", "Intervall gespeichert.");
    } else {
      const error = response.status === 401 ? "Der Zugriffscode stimmt nicht." : "Die Änderung konnte nicht gespeichert werden.";
      showNotice("interval-error", payload.error ?? error);
    }
  } catch {
    showNotice("interval-error", "Der Server ist gerade nicht erreichbar.");
  } finally {
    intervalSave.disabled = el("interval-cancel").disabled = false;
  }
});

const chatForm = el("chat-form");
const chatQuestion = el("chat-question");
const chatToken = el("chat-token");
const chatSend = el("chat-send");
const chatReset = el("chat-reset");
let chatHistory = [];

function renderChat(messages) {
  const list = el("chat-messages");
  list.replaceChildren(...messages.map((message) => {
    const item = document.createElement("li");
    const name = document.createElement("strong");
    name.textContent = message.role === "user" ? "Du" : "Gemini";
    const content = document.createElement("p");
    content.textContent = message.text;
    item.append(name, content);
    return item;
  }));
  list.scrollTop = list.scrollHeight;
}

chatReset.addEventListener("click", () => {
  chatHistory = [];
  renderChat(chatHistory);
  chatForm.reset();
  chatReset.disabled = true;
  showNotice("chat-status", "");
  chatToken.focus();
});

chatForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const question = chatQuestion.value.trim();
  const token = chatToken.value.trim();
  if (!question || !token || chatSend.disabled) return;

  const message = { role: "user", text: question };
  chatSend.disabled = chatReset.disabled = chatQuestion.disabled = chatToken.disabled = true;
  renderChat([...chatHistory, message]);
  showNotice("chat-status", "Gemini antwortet …");
  try {
    const response = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Kickbase-Control": token },
      body: JSON.stringify({ messages: [...chatHistory.slice(-6), message] }),
    });
    const payload = (response.headers.get("content-type") ?? "").includes("application/json")
      ? await response.json() : {};
    if (response.ok && typeof payload.reply === "string") {
      chatHistory.push(message, { role: "model", text: payload.reply });
      if (Object.hasOwn(payload, "transfer_priority")) renderPriority(payload.transfer_priority);
      chatQuestion.value = "";
      showNotice("chat-status", "");
    } else {
      const errors = {
        401: "Der Dashboard-Zugriffscode stimmt nicht.",
        403: "Der Chat ist derzeit gesperrt.",
        409: "Eine Gemini-Anfrage läuft bereits.",
      };
      showNotice("chat-status", payload.error ?? errors[response.status] ?? "Die Frage konnte nicht gesendet werden.");
    }
  } catch {
    showNotice("chat-status", "Der Server ist gerade nicht erreichbar.");
  } finally {
    renderChat(chatHistory);
    chatSend.disabled = chatQuestion.disabled = chatToken.disabled = false;
    chatReset.disabled = !chatHistory.length;
    (chatHistory.length ? chatQuestion : chatToken).focus();
  }
});

async function refresh() {
  try {
    const response = await fetch("/api/status");
    if (!response.ok) throw new Error("Status nicht abrufbar");
    render(await response.json());
    el("error").hidden = true;
  } catch {
    set("error", "Dashboard-Daten sind gerade nicht erreichbar.");
    el("error").hidden = false;
  } finally {
    setTimeout(refresh, 15000);
  }
}
refresh();
