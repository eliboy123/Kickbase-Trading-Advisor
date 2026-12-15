#!/usr/bin/env python3
"""Install modern dashboard without replacing the existing HTTP server or forms."""
import ast
import shutil
import sys
import tempfile
from pathlib import Path
from datetime import datetime

MARKER="# MODERN_ADVISOR_UI_V1"
HOOK='''
# MODERN_ADVISOR_UI_V1
try:
    from . import modern_dashboard as _modern_ui
except ImportError:
    import modern_dashboard as _modern_ui
_legacy_render = render
_legacy_render_logs = render_logs
CSS += _modern_ui.CSS

def render(root):
    try:
        try:
            from .recent_points_ui import render as recent
        except ImportError:
            try:
                from recent_points_ui import render as recent
            except ImportError:
                recent = None
        return _modern_ui.render(root, load_dashboard, recent)
    except Exception as exc:
        # Keep the existing UI operational if a new report schema is unexpected.
        print("Modern dashboard unavailable:", type(exc).__name__, flush=True)
        return _legacy_render(root)

def render_logs(runs):
    try:
        return _modern_ui.render_logs(runs)
    except Exception:
        return _legacy_render_logs(runs)
'''

def install(root):
    root=Path(root)
    dashboard=root/"local_ui/dashboard.py"
    server=root/"local_ui/server.py"
    module=root/"local_ui/modern_dashboard.py"
    original=dashboard.read_text(encoding="utf-8")
    server_source=server.read_text(encoding="utf-8")
    tree=ast.parse(original)
    ast.parse(server_source)
    funcs={n.name for n in tree.body if isinstance(n,ast.FunctionDef)}
    if not {"load_dashboard","render","render_logs"}.issubset(funcs):
        raise SystemExit("Unbekannte Dashboard-Version; nichts geändert.")
    if not all(name in server_source for name in ("CSS","render(ROOT)","render_logs(RUNS)")):
        raise SystemExit("Unbekannter Server-Integrationspunkt; nichts geändert.")
    compile(module.read_text(encoding="utf-8"),str(module),"exec")
    if MARKER in original:
        print("Modernes Dashboard bereits verbunden.")
        return
    updated=original+HOOK
    compile(updated,str(dashboard),"exec")
    backup=root/".advisor-backups"/("modern-ui-"+datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    backup.mkdir(parents=True,exist_ok=False)
    shutil.copy2(dashboard,backup/"dashboard.py")
    with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=dashboard.parent,delete=False) as f:
        f.write(updated)
        tmp=Path(f.name)
    try:
        shutil.copymode(dashboard,tmp)
        tmp.replace(dashboard)
    finally:
        tmp.unlink(missing_ok=True)
    print("Modernes Dashboard verbunden. Backup:",backup)
    print("Server, Gebote, Zugangsdaten, Logs und Datenbanken unverändert.")
    print("Bestehenden WebUI-Prozess erst neu starten, wenn keine Analyse/kein Gebot läuft.")

if __name__=="__main__":
    install(Path.cwd())
