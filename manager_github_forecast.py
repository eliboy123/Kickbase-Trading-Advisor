"""Fetch the daily league forecast from its private GitHub Actions repository."""

import csv
from datetime import date, datetime, timedelta
from io import BytesIO, StringIO
import json
import math
import os
from pathlib import Path
import sys
import time
from uuid import uuid4
from zipfile import ZipFile
from zoneinfo import ZoneInfo

import requests

API = "https://api.github.com/repos/faranacha-create/kickbase-manager-forecast/actions"
WORKFLOW = f"{API}/workflows/forecast.yml"
PREFIX = "Manager-Marktwertprognose "
COLUMNS = ["player_id", "date", "predicted_mv_target"]
MAX_BYTES = 1024 * 1024


def write_atomic(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(data)
    temporary.replace(path)


def load_state(path, day):
    if path.is_file():
        state = json.loads(path.read_text())
        if state.get("day") == day:
            return state
    return None


def refresh(destination, token, day):
    state_path = destination.with_name("github-forecast.json")
    state = load_state(state_path, day)
    if state and state.get("done"):
        return
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}

    def get(url, **kwargs):
        response = requests.get(url, headers=headers, timeout=15, **kwargs)
        response.raise_for_status()
        return response

    if state is None:
        state = {"day": day, "request_id": uuid4().hex, "started": time.time()}
        write_atomic(state_path, json.dumps(state).encode())
        try:
            response = requests.post(
                f"{WORKFLOW}/dispatches", headers=headers, timeout=15,
                json={"ref": "main", "inputs": {"request_id": state["request_id"]}},
            )
            response.raise_for_status()
        except requests.HTTPError as error:
            if error.response.status_code < 500:
                write_atomic(state_path, json.dumps({**state, "done": True}).encode())
                raise
            print("GitHub-Advisor: Start unbestätigt, suche nach dem Lauf.")
        except requests.RequestException:
            print("GitHub-Advisor: Start unbestätigt, suche nach dem Lauf.")
        else:
            print("GitHub-Advisor: Prognoselauf angefordert.")

    title = PREFIX + state["request_id"]
    while time.time() - state["started"] < 35 * 60:
        result = get(f"{WORKFLOW}/runs", params={
            "branch": "main", "event": "workflow_dispatch", "per_page": 50,
        }).json()
        run = next((item for item in result["workflow_runs"] if item.get("display_title") == title), None)
        if run and run["status"] == "completed":
            if run["conclusion"] != "success":
                write_atomic(state_path, json.dumps({**state, "done": True}).encode())
                raise ValueError(f"GitHub-Lauf beendet mit {run['conclusion']}")
            run_id = int(run["id"])
            artifacts = get(f"{API}/runs/{run_id}/artifacts", params={"name": "manager-forecast"}).json()["artifacts"]
            artifact = next((item for item in artifacts if item["name"] == "manager-forecast" and not item["expired"]), None)
            if artifact:
                if int(artifact["size_in_bytes"]) > MAX_BYTES:
                    raise ValueError("Prognoseartefakt zu groß")
                archive = get(f"{API}/artifacts/{int(artifact['id'])}/zip").content
                with ZipFile(BytesIO(archive)) as zip_file:
                    entry = zip_file.getinfo("forecast.csv")
                    if entry.file_size > MAX_BYTES:
                        raise ValueError("Prognosedatei zu groß")
                    data = zip_file.read(entry)
                reader = csv.DictReader(StringIO(data.decode("utf-8")))
                rows = list(reader)
                today = date.fromisoformat(day)
                if reader.fieldnames not in (COLUMNS, COLUMNS + ["player_name"]) or not rows or any(
                    not row["player_id"].isdigit()
                    or not today - timedelta(days=1) <= date.fromisoformat(row["date"][:10]) <= today
                    or not math.isfinite(float(row["predicted_mv_target"])) for row in rows
                ):
                    raise ValueError("Ungültige oder veraltete Prognosedatei")
                write_atomic(destination, data)
                write_atomic(state_path, json.dumps({**state, "done": True}).encode())
                print(f"GitHub-Advisor: {len(rows)} Marktwertprognosen aus Lauf {run_id} übernommen.")
                return
        time.sleep(15)
    write_atomic(state_path, json.dumps({**state, "done": True}).encode())
    raise ValueError("Kein fertiges Prognoseartefakt innerhalb von 35 Minuten")


if __name__ == "__main__":
    try:
        refresh(Path(sys.argv[1]), os.environ["KICK_GITHUB_TOKEN"].strip(),
                datetime.now(ZoneInfo("Europe/Berlin")).date().isoformat())
    except requests.HTTPError as error:
        print(f"GitHub-Advisor: HTTP {error.response.status_code}.")
        raise SystemExit(1)
    except requests.RequestException:
        print("GitHub-Advisor: Verbindung fehlgeschlagen. Der nächste Zyklus prüft den Lauf erneut.")
        raise SystemExit(1)
    except (ValueError, KeyError) as error:
        print(f"GitHub-Advisor: {type(error).__name__}.")
        raise SystemExit(1)
