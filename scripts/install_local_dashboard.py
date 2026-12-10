#!/usr/bin/env python3
"""Patch the existing local server without changing bidding/upload behavior."""
from pathlib import Path
from datetime import datetime
import ast
import shutil
import sys

path=Path("local_ui/server.py")
src=path.read_text()
if "ADVISOR_DASHBOARD_V1" in src:
    print("Dashboard already integrated.")
    sys.exit(0)

def replace(old,new):
    global src
    if src.count(old)!=1:
        raise SystemExit("Local WebUI differs from expected version; no server changes made: "+old[:100])
    src=src.replace(old,new,1)

replace("from urllib.parse import parse_qs",
"""from urllib.parse import parse_qs, urlsplit
import shutil
try:
    from .dashboard import CSS, render, render_logs
except ImportError:
    from dashboard import CSS, render, render_logs
# ADVISOR_DASHBOARD_V1""")
replace('PASSWORD = (ROOT / "local_ui/password").read_text().strip()',
'''PASSWORD = (ROOT / "local_ui/password").read_text().strip()
if not PASSWORD:
    raise RuntimeError("Set a non-empty local_ui/password before starting WebUI.")''')
replace("    def authorized(self):\n        return True",'''    def authorized(self):
        try:
            scheme, encoded = self.headers.get("Authorization", "").split(" ", 1)
            raw = base64.b64decode(encoded, validate=True).decode("utf-8")
            user, password = raw.split(":", 1)
            if (scheme.lower() == "basic" and user == "advisor"
                    and secrets.compare_digest(password.encode(), PASSWORD.encode())):
                return True
        except (ValueError, UnicodeError):
            pass
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Kickbase Advisor", charset="UTF-8"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False''')
start=src.index('        files = sorted(RUNS.glob("*.txt"), reverse=True)')
end=src.index('        status = "Auftrag läuft"',start)
src=src[:start]+'''        url = urlsplit(self.path)
        if url.path == "/log":
            name = parse_qs(url.query).get("name", [""])[0]
            target = RUNS / name
            if (not name or Path(name).name != name or target.suffix != ".txt"
                    or target.resolve().parent != RUNS.resolve() or not target.is_file()):
                self.send_error(404)
                return
            try:
                with target.open("rb") as f:
                    self.send_response(200)
                    self.send_header("Content-Type","text/plain; charset=utf-8")
                    self.send_header("Cache-Control","no-store")
                    self.send_header("X-Content-Type-Options","nosniff")
                    self.end_headers()
                    shutil.copyfileobj(f,self.wfile)
            except (BrokenPipeError,ConnectionResetError):
                pass
            return
        if url.path != "/":
            self.send_error(404)
            return
        logs = render_logs(RUNS)
        dashboard = render(ROOT)
'''+src[end:]
replace("max-width:950px;margin:auto;padding:20px","max-width:1280px;margin:auto;padding:20px")
replace("small{{color:#aab8c5}}","small{{color:#aab8c5}}\n{CSS}")
replace('<section><h2>Analyse</h2>','<section id="analysis"><h2>Analyse</h2>')
replace('<section><h2>Manuelles Gebot</h2>','{dashboard}\n<section><h2>Manuelles Gebot</h2>')
replace('<section><h2>Run-Historie</h2>','<section id="history"><h2>Run-Historie</h2>')
replace('[sys.executable] + args,','[sys.executable, "-u"] + args,')
compile(src,str(path),"exec")
compile(Path("local_ui/dashboard.py").read_text(),"local_ui/dashboard.py","exec")
if not Path("local_ui/password").read_text().strip():
    raise SystemExit("Existing password file is empty. Set it before installing.")
backup=path.with_name("server.py.dashboard-"+datetime.now().strftime("%Y%m%d-%H%M%S")+".bak")
shutil.copy2(path,backup)
tmp=path.with_suffix(".py.tmp")
tmp.write_text(src)
tmp.replace(path)
print("Dashboard installed. Backup:",backup)
print("WebUI login: advisor / existing local_ui/password. Restart existing app only when idle.")
