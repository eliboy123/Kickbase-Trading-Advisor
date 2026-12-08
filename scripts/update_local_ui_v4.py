"""Optional local TrueNAS UI migration. Does not touch credentials, logs or bids."""
from pathlib import Path
from datetime import datetime
import shutil
import re

path = Path("local_ui/server.py")
original = path.read_text()
if "ANALYSIS_MODES_V4" in original:
    print("WebUI V4 already installed.")
    raise SystemExit(0)

pattern = r'<!-- ANALYSIS_MODES_V3 -->.*?<p>Zusaetzlich Verletzungen und Sperren der Gegner abrufen\.</p>'
replacement = """<!-- ANALYSIS_MODES_V4 -->
<input type="hidden" name="action" value="analysis">
<button name="mode" value="auto">Normale Analyse starten</button>
<p>Eigener Kader, alle Gegner, Transfermarkt, aktuelle Marktwerte und Prognosen.</p>
<details>
<summary>Wartung (selten notwendig)</summary>
<button name="mode" value="maintenance" onclick="return confirm('Gesamte Bundesliga-Datenbank aktualisieren?')">Wartungsanalyse starten</button>
<p>Vollstaendige Bundesliga-Historie und Trainingsdaten aktualisieren.</p>
</details>"""
# Only modify the known V3 HTML and its exact allowlist.
updated, count = re.subn(pattern, lambda _:replacement, original, flags=re.S)
if count != 1:
    raise SystemExit("V3 analysis buttons not recognized; no file changed.")
old = 'if mode not in ("auto", "quick", "full", "opponents"):'
new = 'if mode not in ("auto", "quick", "full", "opponents", "maintenance"):'
if updated.count(old) != 1:
    raise SystemExit("V3 mode allowlist not recognized; no file changed.")
updated = updated.replace(old, new)
compile(updated, str(path), "exec")
backup = path.with_name("server.py.v3-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".bak")
shutil.copy2(path, backup)
path.write_text(updated)
print("WebUI V4 installed. Backup:", backup)
