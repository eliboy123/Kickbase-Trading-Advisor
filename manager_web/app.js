"use strict";
const el = (id) => document.getElementById(id);
const set = (id, value) => { el(id).textContent = value; };
const euros = new Intl.NumberFormat("de-DE", { style: "currency", currency: "EUR", maximumFractionDigits: 0 });
const formatTime = (time) => new Date(time * 1000).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit", timeZone: "Europe/Berlin" });
const formatDate = (time) => new Date(time * 1000).toLocaleString("de-DE", { dateStyle: "short", timeStyle: "short", timeZone: "Europe/Berlin" });
const sourceNames = {
  rules: "Spielregeln", manual: "Manuell · Spielregeln", gemini: "Gemini", fallback: "Spielregeln · Ersatzlauf",
  gemini_pending: "Gemini läuft", scheduled: "Gemini vorgesehen"
};
const actionNames = { lineup: "Aufstellung", bid: "Gebot", list: "Einstellen", accept: "Angebot annehmen" };
const states = { attempted: "Ausgang offen", sent: "Bestätigt", simulated: "Simuliert" };

let requestInProgress = false;
let latestCycle = 0;
let manualAfter = null;

function render(data) {
  const snapshot = data.snapshot;
  const last = data.cycles[0];
  latestCycle = last?.number ?? 0;
  if (manualAfter !== null) {
    const manual = data.cycles.find((cycle) => cycle.source === "manual" && cycle.number > manualAfter);
    if (manual?.state === "done" || manual?.state === "error") {
      set("manual-status", manual.state === "done"
        ? "Manueller Durchlauf abgeschlossen."
        : "Manueller Durchlauf abgebrochen. Details stehen im App-Log.");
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
  el("manual-run").disabled = data.busy || Boolean(data.quiet_until) || requestInProgress;
  set("budget", snapshot ? euros.format(snapshot.available) : "–");
  set("market", snapshot?.market_count ?? "–");
  set("squad", snapshot?.squad_count ?? "–");
  set("last", last ? formatTime(last.started) : "–");
  set("source", last ? sourceNames[last.source] : "");
  const cadence = data.quiet_until
    ? `Ruhephase bis ${formatTime(data.quiet_until)} Uhr`
    : `Alle ${data.interval / 60} Minuten`;
  set("cadence", `${cadence} · ${data.llm_enabled ? "abwechselnd Spielregeln und Gemini" : "Gemini-Schlüssel fehlt"}`);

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
    status.textContent = [state[cycle.state], cycle.reason].filter(Boolean).join(" · ");
    item.append(status);
    return item;
  }));

  const rows = data.actions.map((action) => {
    const row = document.createElement("tr");
    for (const value of [
      formatDate(action.at), actionNames[action.kind],
      action.kind === "lineup" ? action.details?.type : playerName(action.target),
      action.amount ? euros.format(action.amount) : "–", states[action.state]
    ]) {
      row.insertCell().textContent = value ?? "–";
    }
    return row;
  });
  if (!rows.length) {
    const row = document.createElement("tr");
    const cell = row.insertCell();
    cell.colSpan = 5;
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
  const after = latestCycle;
  dialog.close();
  requestInProgress = true;
  el("manual-run").disabled = true;
  try {
    const response = await fetch("/api/run", {
      method: "POST",
      headers: { "X-Kickbase-Control": token },
    });
    const messages = {
      202: "Manueller Durchlauf angefordert.",
      401: "Der Zugriffscode stimmt nicht.",
      403: "Der manuelle Start ist für diese Seite gesperrt.",
      409: "Ein Durchlauf läuft bereits oder wurde angefordert.",
      423: "Ruhephase aktiv. Ab 07:30 Uhr kann wieder gestartet werden.",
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
