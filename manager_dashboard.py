"""Local HTTP dashboard with authenticated run control and Gemini chat."""

from contextlib import closing
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
from threading import Lock, Thread
import time
from urllib.parse import urlsplit

import requests

from manager_priority import priority_command, read_priority
from manager_reasoning import GeminiHTTPError, answer

ASSETS = Path(__file__).with_name("manager_web")
CHAT_DAILY_LIMIT = 8
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}


def read_status(database, account, league, mode, llm_enabled):
    with closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        cycles = [dict(row) for row in db.execute("""
            SELECT number, started, state, source, reason, manual, gemini_actions FROM cycles
            WHERE account = ? AND league = ? ORDER BY number DESC LIMIT 20
        """, (account, league))]
        snapshot = db.execute("""
            SELECT snapshot, started FROM cycles WHERE account = ? AND league = ?
              AND snapshot IS NOT NULL ORDER BY number DESC LIMIT 1
        """, (account, league)).fetchone()
        actions = [dict(row) for row in db.execute("""
            SELECT at, kind, target, details, state, amount, decision_source FROM actions
            WHERE account = ? AND league = ? ORDER BY rowid DESC LIMIT 30
        """, (account, league))]
        priority = read_priority(db, account, league)
    for action in actions:
        action["details"] = json.loads(action["details"])
        if action["kind"] == "lineup":
            action["target"] = None
    return {
        "league": league, "mode": mode, "llm_enabled": llm_enabled,
        "cycles": cycles, "actions": actions, "transfer_priority": priority,
        "snapshot": json.loads(snapshot["snapshot"]) if snapshot else None,
        "snapshot_at": snapshot["started"] if snapshot else None,
    }


def start_dashboard(database, account, league, mode, llm_key, schedule, control_token):
    chat_enabled = bool(llm_key and control_token)
    control_bytes = control_token.encode()
    chat_lock = Lock()
    if chat_enabled:
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS gemini_chat_requests (at INTEGER NOT NULL)")

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(10)
            super().setup()

        def log_message(self, *_):
            pass

        def do_POST(self):
            path = urlsplit(self.path).path
            if path not in ("/api/run", "/api/run/gemini", "/api/chat", "/api/interval"):
                self.send_error(404)
            elif not control_bytes or (path == "/api/chat" and not chat_enabled):
                self.send_error(403)
            elif self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
                self.send_error(403)
            elif not compare_digest(self.headers.get("X-Kickbase-Control", "").encode(), control_bytes):
                self.send_error(401)
            elif path == "/api/chat":
                self.handle_chat()
            elif path == "/api/interval":
                self.handle_interval()
            elif path == "/api/run/gemini" and not llm_key:
                self.send_error(503)
            else:
                result = schedule.request(use_gemini=path == "/api/run/gemini")
                if result == "busy":
                    self.send_error(409)
                else:
                    self.send_response(202)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

        def handle_interval(self):
            if self.headers.get_content_type() != "application/json":
                self.send_json(415, {"error": "Die Einstellung muss als JSON gesendet werden."})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 256:
                    raise ValueError
                minutes = json.loads(self.rfile.read(size))["minutes"]
            except (OSError, ValueError, TypeError, KeyError):
                self.send_json(400, {"error": "Das Intervall konnte nicht gelesen werden."})
                return
            try:
                schedule.update_interval(minutes)
            except ValueError as error:
                self.send_json(400, {"error": str(error)})
                return
            except sqlite3.Error:
                self.send_json(503, {"error": "Das Intervall konnte gerade nicht gespeichert werden."})
                return
            self.send_json(200, schedule.status())

        def handle_chat(self):
            if self.headers.get_content_type() != "application/json":
                self.send_error(415)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 120000:
                    self.send_error(413)
                    return
                messages = json.loads(self.rfile.read(size))["messages"]
                if not isinstance(messages, list) or len(messages) not in (1, 3, 5, 7):
                    raise ValueError
                for index, message in enumerate(messages):
                    expected_role, max_length = ("model", 5000) if index % 2 else ("user", 1200)
                    if message["role"] != expected_role or not isinstance(message["text"], str):
                        raise ValueError
                    content = message["text"].strip()
                    if not 0 < len(content) <= max_length:
                        raise ValueError
                    content.encode("utf-8")
                    messages[index] = {"role": expected_role, "text": content}
            except (OSError, ValueError, TypeError, KeyError):
                self.send_error(400)
                return
            if not chat_lock.acquire(blocking=False):
                self.send_error(409)
                return
            try:
                status = read_status(database, account, league, mode, bool(llm_key))
                snapshot = status["snapshot"] or {}
                market = (snapshot.get("overview") or {}).get("market") or []
                action, player = priority_command(messages[-1]["text"], market)
                if action:
                    self.handle_priority(action, player, snapshot)
                    return
                context = {
                    "league": status["league"],
                    "mode": status["mode"],
                    "snapshot_at_unix": status["snapshot_at"],
                    "snapshot": status["snapshot"],
                    "recent_cycles": status["cycles"],
                    "recent_actions": status["actions"],
                    "transfer_priority": status["transfer_priority"],
                }
                now = int(time.time())
                with closing(sqlite3.connect(database)) as db, db:
                    db.execute("DELETE FROM gemini_chat_requests WHERE at <= ?", (now - 86400,))
                    count = db.execute("SELECT COUNT(*) FROM gemini_chat_requests").fetchone()[0]
                    if count < CHAT_DAILY_LIMIT:
                        db.execute("INSERT INTO gemini_chat_requests VALUES (?)", (now,))
                if count >= CHAT_DAILY_LIMIT:
                    self.send_json(429, {"error": "Chat-Limit erreicht. Erlaubt sind acht Anfragen innerhalb von 24 Stunden."})
                    return
                reply = answer(llm_key, context, messages)
            except GeminiHTTPError as error:
                self.send_json(502, {"error": f"Gemini antwortet derzeit mit HTTP {error.status_code}."})
                return
            except (requests.RequestException, ValueError, TypeError, KeyError, IndexError, sqlite3.Error):
                self.send_json(502, {"error": "Zurzeit konnte keine Gemini-Antwort abgerufen werden."})
                return
            finally:
                chat_lock.release()
            self.send_json(200, {"reply": reply})

        def handle_priority(self, action, player, snapshot):
            messages = {
                "ambiguous": "Mehrere Spieler passen zur Anweisung. Verwende „Priorität: <Spieler-ID>“.",
                "missing": "Ich finde den Spieler im letzten Transfermarktstand nicht. Verwende „Priorität: <Spielername>“.",
                "unsupported": "Der Chat unterstützt eine Transferpriorität ohne zusätzliche Bedingungen.",
            }
            if action in messages:
                self.send_json(200, {"reply": messages[action]})
                return
            with closing(sqlite3.connect(database, timeout=3)) as db, db:
                if action == "clear":
                    db.execute("DELETE FROM transfer_priority WHERE account = ? AND league = ?", (account, league))
                    reply = "Transferpriorität gelöscht."
                else:
                    pid = str(player["id"])
                    if (snapshot.get("market_scores") or {}).get(pid, {}).get("bid_status") == "owned":
                        self.send_json(200, {"reply": f"{player['name']} ist bereits im Kader."})
                        return
                    db.execute("""
                        INSERT INTO transfer_priority (account, league, player, name) VALUES (?, ?, ?, ?)
                        ON CONFLICT (account, league) DO UPDATE SET player = excluded.player, name = excluded.name
                    """, (account, league, pid, player["name"]))
                    reply = f"{player['name']} ist als Transferpriorität gespeichert."
                    reply += " Der Manager prüft im nächsten Zyklus ein Gebot."
            priority = {"id": pid, "name": player["name"]} if action == "set" else None
            self.send_json(200, {"reply": reply, "transfer_priority": priority})

        def send_json(self, status_code, payload):
            body = json.dumps(payload).encode()
            self.send_payload(status_code, "application/json", body)

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/api/status":
                status = read_status(database, account, league, mode, bool(llm_key))
                status.update(schedule.status())
                status["manual_enabled"] = bool(control_token)
                status["interval_limits"] = [schedule.min_minutes, schedule.max_minutes]
                status["chat_enabled"] = chat_enabled
                self.send_json(200, status)
                return
            elif path in FILES:
                name, content_type = FILES[path]
                body = (ASSETS / name).read_bytes()
            else:
                self.send_error(404)
                return
            self.send_payload(200, content_type, body)

        def send_payload(self, status_code, content_type, body):
            self.send_response(status_code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("0.0.0.0", 8080), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    return server
