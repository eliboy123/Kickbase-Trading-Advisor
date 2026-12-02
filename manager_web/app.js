"use strict";
const el = (id) => document.getElementById(id);
const set = (id, value) => { el(id).textContent = value; };
const euros = new Intl.NumberFormat("de-DE", { style: "currency", currency: "EUR", maximumFractionDigits: 0 });
const formatTime = (time) => new Date(time * 1000).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit", timeZone: "Europe/Berlin" });
const formatDate = (time) => new Date(time * 1000).toLocaleString("de-DE", { dateStyle: "short", timeStyle: "short", timeZone: "Europe/Berlin" });
const sourceNames = {
  rules: "Spielregeln", gemini: "Gemini", fallback: "Spielregeln · Ersatzlauf",
  gemini_pending: "Gemini läuft", scheduled: "Gemini vorgesehen"
};
const actionNames = { lineup: "Aufstellung", bid: "Gebot", list: "Einstellen", accept: "Angebot annehmen" };
const states = { attempted: "Ausgang offen", sent: "Bestätigt", simulated: "Simuliert" };

function render(data) {
  const snapshot = data.snapshot;
  const last = data.cycles[0];
  const playerName = (id) => snapshot?.players[id] ?? id;
  set("league", `Liga ${data.league}`);
  set("mode", data.mode === "live" ? "Live-Betrieb" : "Testmodus");
  set("budget", snapshot ? euros.format(snapshot.available) : "–");
  set("market", snapshot?.market_count ?? "–");
  set("squad", snapshot?.squad_count ?? "–");
  set("last", last ? formatTime(last.started) : "–");
  set("source", last ? sourceNames[last.source] : "");
  set("cadence", data.llm_enabled ? "Alle 45 Minuten · abwechselnd Spielregeln und Gemini" : "Alle 45 Minuten · Gemini-Schlüssel fehlt");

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
        player.textContent = playerName(id);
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
