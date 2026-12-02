"""Local HTTP dashboard and authenticated manual run control."""

from contextlib import closing
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
from threading import Thread
from urllib.parse import urlsplit

ASSETS = Path(__file__).with_name("manager_web")
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}


def read_status(database, account, league, mode, interval, llm_enabled):
    with closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        cycles = [dict(row) for row in db.execute("""
            SELECT number, started, state, source, reason FROM cycles
            WHERE account = ? AND league = ? ORDER BY number DESC LIMIT 20
        """, (account, league))]
        snapshot = db.execute("""
            SELECT snapshot, started FROM cycles WHERE account = ? AND league = ?
              AND snapshot IS NOT NULL ORDER BY number DESC LIMIT 1
        """, (account, league)).fetchone()
        actions = [dict(row) for row in db.execute("""
            SELECT at, kind, target, details, state, amount FROM actions
            WHERE account = ? AND league = ? ORDER BY rowid DESC LIMIT 30
        """, (account, league))]
    for action in actions:
        action["details"] = json.loads(action["details"])
        if action["kind"] == "lineup":
            action["target"] = None
    return {
        "league": league, "mode": mode, "interval": interval, "llm_enabled": llm_enabled,
        "cycles": cycles, "actions": actions,
        "snapshot": json.loads(snapshot["snapshot"]) if snapshot else None,
        "snapshot_at": snapshot["started"] if snapshot else None,
    }


def start_dashboard(database, account, league, mode, interval, llm_enabled, schedule, control_token):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(10)
            super().setup()

        def log_message(self, *_):
            pass

        def do_POST(self):
            if urlsplit(self.path).path != "/api/run":
                self.send_error(404)
            elif not control_token:
                self.send_error(403)
            elif self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
                self.send_error(403)
            elif not compare_digest(self.headers.get("X-Kickbase-Control", "").encode(), control_token.encode()):
                self.send_error(401)
            else:
                result = schedule.request()
                if result == "quiet":
                    self.send_error(423)
                elif result == "busy":
                    self.send_error(409)
                else:
                    self.send_response(202)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/api/status":
                status = read_status(database, account, league, mode, interval, llm_enabled)
                status["manual_enabled"] = bool(control_token)
                status["busy"] = schedule.busy()
                status["quiet_until"] = schedule.resume_at()
                body = json.dumps(status).encode()
                content_type = "application/json"
            elif path in FILES:
                name, content_type = FILES[path]
                body = (ASSETS / name).read_bytes()
            else:
                self.send_error(404)
                return
            self.send_response(200)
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
