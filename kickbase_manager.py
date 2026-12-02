"""Run a Kickbase league account on a daytime schedule."""

import argparse
import csv
from dataclasses import dataclass
from datetime import date, datetime, time as local_time, timedelta
import fcntl
import hashlib
import json
import logging
import math
import os
from pathlib import Path
from statistics import median
import sqlite3
import time
from threading import Condition
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

from kickbase_api.config import BASE_URL, get_json_with_token
from kickbase_api.league import get_leagues_infos
from kickbase_api.player import get_player_performance_entries
from kickbase_api.user import get_budget, get_players_in_squad, login
from manager_dashboard import start_dashboard
from manager_overview import Overview, actual_selection
from manager_reasoning import DAILY_REQUEST_LIMIT, choose

INTERVAL = 10 * 60
BID_SETTLEMENT_BUFFER = 45 * 60
BERLIN = ZoneInfo("Europe/Berlin")
QUIET_START = local_time(22, 30)
QUIET_END = local_time(7, 30)
PLAYING_TIME_REFRESH_BUDGET = 15
PLAYING_TIME_RETRY_DELAY = 3600
FORMATIONS = ((3, 4, 3), (3, 5, 2), (4, 3, 3), (4, 4, 2), (4, 5, 1),
              (5, 2, 3), (5, 3, 2), (5, 4, 1))
LOG = logging.getLogger("kickbase_manager")


@dataclass(frozen=True)
class Action:
    kind: str
    key: str
    path: str
    body: dict | None
    amount: int = 0
    hold_seconds: int = 0


def playing_time_estimate(entries, today):
    minutes_by_date = {}
    for match in entries:
        try:
            played_on = date.fromisoformat(match["md"][:10])
            raw_minutes = match["mp"]
            if type(raw_minutes) is int:
                minutes = raw_minutes
            elif isinstance(raw_minutes, str):
                minutes = int(raw_minutes.strip().rstrip("'’"))
            else:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        if played_on < today and minutes >= 0:
            minutes_by_date[played_on] = minutes

    recent = sorted(minutes_by_date, reverse=True)[:5]
    if not recent:
        return None, 0
    return round(100 * sum(minutes_by_date[day] >= 60 for day in recent) / len(recent)), len(recent)


def recent_points(entries, today):
    by_day = {}
    for item in entries:
        try:
            played_on = date.fromisoformat(item["md"][:10])
            points = item["p"]
            if played_on < today and type(points) in (int, float) and math.isfinite(points):
                by_day[played_on] = points
        except (KeyError, TypeError, ValueError):
            continue
    days = sorted(by_day, reverse=True)[:5]
    return (round(sum(by_day[day] for day in days) / len(days), 1), len(days)) if days else (None, 0)


def lineup_options(squad, playing_time=None):
    playing_time = playing_time or {}

    def weighted_points(player):
        percentage, _ = playing_time.get(str(player["i"]), (None, 0))
        average = player.get("ap") or 0
        return average if percentage is None else average * percentage / 100

    by_position = {position: [] for position in range(1, 5)}
    for player in squad:
        if player.get("st") == 0 and player.get("pos") in by_position:
            by_position[player["pos"]].append(player)
    for players in by_position.values():
        players.sort(key=lambda player: (weighted_points(player), player["mv"]), reverse=True)

    options = []
    for formation in FORMATIONS:
        counts = (1, *formation)
        if all(len(by_position[pos]) >= count for pos, count in enumerate(counts, 1)):
            players = [player for pos, count in enumerate(counts, 1)
                       for player in by_position[pos][:count]]
            score = round(sum(weighted_points(player) for player in players), 2)
            options.append((score, "-".join(map(str, formation)), players))
    return [
        ({"type": formation, "players": [str(player["i"]) for player in players]}, score)
        for score, formation, players in sorted(options, key=lambda option: option[0], reverse=True)
    ]


def load_forecast(path):
    if not path.is_file():
        return {}
    oldest = datetime.now(BERLIN).date() - timedelta(days=1)
    with path.open(newline="") as file:
        return {
            row["player_id"]: float(row["predicted_mv_target"])
            for row in csv.DictReader(file)
            if datetime.fromisoformat(row["date"]).date() >= oldest
            and math.isfinite(float(row["predicted_mv_target"]))
        }


def plan_trades(market, squad, lineup, forecast, available, max_bid, target_size):
    owned = {str(player["i"]) for player in squad}
    listed = {str(player["i"]) for player in market}
    needs = {pos for pos, minimum in enumerate((1, 4, 4, 2), 1)
             if sum(player.get("pos") == pos and player.get("st") == 0 for player in squad) < minimum}
    bids = []
    for player in market:
        player_id = str(player["i"])
        value = player.get("mv")
        price = player.get("prc", player.get("price"))
        expiry = player.get("exs")
        average = player.get("ap") or 0
        if player_id in owned or player.get("st") != 0 or player.get("pos") not in range(1, 5):
            continue
        if type(price) is not int or type(expiry) is not int or price <= 0 or expiry <= 0 or type(value) is not int or value <= 0:
            continue
        if player.get("ofs") or player.get("offers") or (player.get("ofc") or 0) > 0 or average <= 0:
            continue
        needed = player["pos"] in needs
        if len(squad) >= target_size and (not needed or len(squad) >= target_size + 1):
            continue
        forecast_change = forecast.get(player_id, 0)
        if forecast_change < -value * 0.02 and not needed:
            continue
        cap = value + min(max(int(forecast_change), 0), value // 50)
        bid = max(price, value)
        if bid <= min(cap, available, max_bid):
            score = (needed, average * 1_000_000 / bid, forecast_change)
            action = Action("bid", player_id, f"market/{quote(player_id, safe='')}/offers",
                            {"price": bid}, bid, expiry + BID_SETTLEMENT_BUFFER)
            bids.append((score, action))

    sales = []
    if lineup and len(squad) > target_size:
        protected = set(lineup["players"])
        squad_by_id = {str(player["i"]): player for player in squad}
        for listing in market:
            player_id = str(listing["i"])
            if player_id not in owned - protected:
                continue
            floor = max(1, squad_by_id[player_id]["mv"])
            offers = listing.get("ofs", listing.get("offers")) or []
            priced_offers = [
                (offer.get("uop", offer.get("price")), offer.get("i", offer.get("id")))
                for offer in offers if isinstance(offer, dict)
            ]
            valid = [(price, offer_id) for price, offer_id in priced_offers
                     if type(price) is int and price >= floor and offer_id]
            if valid:
                price, offer_id = max(valid, key=lambda offer: offer[0])
                path = (f"market/{quote(player_id, safe='')}/offers/"
                        f"{quote(str(offer_id), safe='')}/accept")
                sales.append(Action("accept", player_id, path, None, price,
                                    hold_seconds=3 * 86400))
                break

    if not sales and lineup and len(squad) > target_size and len(owned & listed) < len(squad) - target_size:
        protected = set(lineup["players"])
        bench = [player for player in squad if str(player["i"]) not in protected | listed]
        if bench:
            typical_points = median(player.get("ap") or 0 for player in squad)
            worst = min(bench, key=lambda player: (player.get("ap") or 0,
                                                    forecast.get(str(player["i"]), 0)))
            if (worst.get("ap") or 0) <= typical_points:
                player_id = str(worst["i"])
                # /market/{playerId}/sell immediately sells to Kickbase.
                if type(worst.get("mv")) is int and worst["mv"] > 0:
                    sales.append(Action("list", player_id, "market",
                                        {"pi": player_id, "prc": worst["mv"]}, worst["mv"],
                                        hold_seconds=3 * 86400))

    return [action for _, action in sorted(bids, key=lambda pair: pair[0], reverse=True)], sales


def quiet_until(now):
    if now.time() >= QUIET_START:
        resume_date = now.date() + timedelta(days=1)
    elif now.time() < QUIET_END:
        resume_date = now.date()
    else:
        return None
    return datetime.combine(resume_date, QUIET_END, BERLIN)


class RunSchedule:
    def __init__(self, interval):
        self.interval = interval
        self.deadline = time.monotonic()
        self.condition = Condition()
        self.running = False
        self.pending = False

    def request(self):
        with self.condition:
            if quiet_until(datetime.now(BERLIN)):
                return "quiet"
            if self.pending or self.running:
                return "busy"
            self.pending = True
            self.condition.notify()
            return "accepted"

    def resume_at(self):
        resume = quiet_until(datetime.now(BERLIN))
        return int(resume.timestamp()) if resume else None

    def busy(self):
        with self.condition:
            return self.pending or self.running

    def wait(self, once=False):
        with self.condition:
            while True:
                now = datetime.now(BERLIN)
                resume = quiet_until(now)
                if resume:
                    self.pending = False
                    if once:
                        return None
                    seconds = resume.timestamp() - now.timestamp()
                    self.deadline = time.monotonic() + seconds
                    self.condition.wait(timeout=min(60, seconds))
                    continue

                remaining = self.deadline - time.monotonic()
                if remaining > 0 and not self.pending:
                    self.condition.wait(timeout=remaining)
                    continue
                manual = self.pending and remaining > 0
                if manual:
                    self.pending = False
                self.running = True
                return manual

    def finish(self, manual):
        with self.condition:
            if not manual:
                self.deadline += self.interval
                now = time.monotonic()
                while self.deadline <= now:
                    self.deadline += self.interval
            self.running = False


class Manager:
    def __init__(self, account, password, league, db, live, reserve, max_bid, target_size, forecast, llm_key=None, competition_id=1):
        self.account = account
        self.account_key = hashlib.sha256(account.casefold().encode()).hexdigest()
        self.password = password
        self.league = league
        self.db = db
        self.live = live
        self.reserve = reserve
        self.max_bid = max_bid
        self.target_size = target_size
        self.forecast = forecast
        self.llm_key = llm_key
        self.competition_id = competition_id
        self.playing_time_retry_at = 0
        self.token = None
        self.base = f"{BASE_URL}/leagues/{quote(league, safe='')}"
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS actions (
                at INTEGER NOT NULL, account TEXT NOT NULL, league TEXT NOT NULL,
                kind TEXT NOT NULL, target TEXT NOT NULL, details TEXT NOT NULL,
                state TEXT NOT NULL, amount INTEGER NOT NULL, until_at INTEGER NOT NULL
            )
        """)
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS cycles (
                account TEXT NOT NULL, league TEXT NOT NULL, number INTEGER NOT NULL,
                started INTEGER NOT NULL, state TEXT NOT NULL, source TEXT NOT NULL,
                requested INTEGER NOT NULL DEFAULT 0, reason TEXT, snapshot TEXT,
                PRIMARY KEY (account, league, number)
            )
        """)
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS playing_time (
                competition INTEGER NOT NULL, player TEXT NOT NULL, checked_on TEXT NOT NULL,
                percentage INTEGER, games INTEGER NOT NULL,
                PRIMARY KEY (competition, player)
            )
        """)
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(playing_time)")}
        if "average_points" not in columns:
            self.db.execute("ALTER TABLE playing_time ADD COLUMN average_points REAL")
            self.db.execute("ALTER TABLE playing_time ADD COLUMN point_games INTEGER")
        self.db.commit()
        self.overview = Overview(db, f"{self.account_key}:{league}", competition_id, self.base)

    def squad_form(self, squad):
        today = datetime.now(BERLIN).date()
        day = today.isoformat()
        stored = {
            player: (checked_on, percentage, games, average, point_games)
            for player, checked_on, percentage, games, average, point_games in self.db.execute("""
                SELECT player, checked_on, percentage, games, average_points, point_games
                FROM playing_time WHERE competition = ?
            """, (self.competition_id,))
        }
        # Fetch available starters first, followed by every other squad player for the dashboard.
        eligible = [str(player["i"]) for player in sorted(squad, key=lambda player: player.get("st") != 0)]
        deadline = time.monotonic() + PLAYING_TIME_REFRESH_BUDGET
        for player_id in dict.fromkeys(eligible):
            if player_id in stored and stored[player_id][0] == day and stored[player_id][4] is not None:
                continue
            if (time.monotonic() >= deadline or time.monotonic() < self.playing_time_retry_at
                    or quiet_until(datetime.now(BERLIN))):
                break
            try:
                entries = get_player_performance_entries(
                    self.token, self.competition_id, quote(player_id, safe=""),
                    retry_rate_limits=False, timeout=4,
                )
                percentage, games = playing_time_estimate(entries, today)
                average, point_games = recent_points(entries, today)
            except requests.HTTPError as error:
                if error.response is None or error.response.status_code != 404:
                    self.playing_time_retry_at = time.monotonic() + PLAYING_TIME_RETRY_DELAY
                    LOG.info("Einsatzzeit-Historie vorübergehend nicht verfügbar.")
                    break
                percentage, games, average, point_games = None, 0, None, 0
            except requests.RequestException:
                self.playing_time_retry_at = time.monotonic() + PLAYING_TIME_RETRY_DELAY
                LOG.info("Einsatzzeit-Historie vorübergehend nicht verfügbar.")
                break
            except (KeyError, TypeError, ValueError):
                percentage, games, average, point_games = None, 0, None, 0

            stored[player_id] = (day, percentage, games, average, point_games)
            self.db.execute("""
                INSERT OR REPLACE INTO playing_time
                (competition, player, checked_on, percentage, games, average_points, point_games)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (self.competition_id, player_id, day, percentage, games, average, point_games))
        self.db.commit()
        fresh = {pid: stored[pid] for pid in eligible if pid in stored and stored[pid][0] == day}
        playing_time = {pid: (row[1], row[2]) for pid, row in fresh.items() if row[1] is not None}
        points = {pid: (row[3], row[4]) for pid, row in fresh.items() if row[3] is not None}
        return playing_time, points

    def record_cycle(self, number, **fields):
        # Column names come exclusively from internal call sites.
        assignments = ", ".join(f"{key} = ?" for key in fields)
        self.db.execute(
            f"UPDATE cycles SET {assignments} WHERE account = ? AND league = ? AND number = ?",
            (*fields.values(), self.account_key, self.league, number),
        )
        self.db.commit()

    def reason(self, number, now, use_gemini, options, bids, sale, market, squad, available, forecast, playing_time):
        if not use_gemini:
            return 0, (0 if bids else -1), True
        source = "fallback"
        explanation = "Gemini-Schlüssel fehlt."
        requests_today = self.db.execute(
            "SELECT COUNT(*) FROM cycles WHERE requested = 1 AND started > ?", (now - 86400,)
        ).fetchone()[0]
        if self.llm_key and requests_today >= DAILY_REQUEST_LIMIT:
            explanation = "Tageslimit des Managers erreicht."
        elif self.llm_key:
            self.record_cycle(number, requested=1, source="gemini_pending")
            market_by_id = {str(player["i"]): player for player in market}
            context = {
                "available_budget": available,
                "squad_size": len(squad),
                "target_size": self.target_size,
                "positions_available": {
                    pos: sum(player.get("pos") == pos and player.get("st") == 0 for player in squad)
                    for pos in range(1, 5)
                },
                "formations": [
                    {"index": i, "shape": lineup["type"], "points": score,
                     "playing_time_pct": [playing_time.get(pid, (None, 0))[0] for pid in lineup["players"]]}
                    for i, (lineup, score) in enumerate(options)
                ],
                "bids": [
                    {"index": i, "price": bid.amount,
                     "position": market_by_id[bid.key].get("pos"),
                     "average_points": market_by_id[bid.key].get("ap"),
                     "market_value": market_by_id[bid.key].get("mv"),
                     "forecast_change": forecast.get(bid.key)}
                    for i, bid in enumerate(bids)
                ],
                "sale": {"type": sale.kind, "amount": sale.amount} if sale else None,
            }
            try:
                formation, bid, sell, explanation = choose(self.llm_key, context)
                self.record_cycle(number, source="gemini", reason=explanation)
                return formation, bid, sell
            except (requests.RequestException, ValueError, TypeError, KeyError, IndexError) as error:
                # The provider URL, key, and raw response are never passed to logs or the UI.
                explanation = str(error) if str(error).startswith("Gemini HTTP ") else "Gemini nicht verfügbar oder Antwort ungültig."
        self.record_cycle(number, source=source, reason=explanation)
        LOG.info("Regelbasierter Ersatzlauf: %s", explanation)
        return 0, (0 if bids else -1), True

    def connect(self):
        token = login(self.account, self.password)
        if not token:
            raise ValueError("Kickbase hat kein Login-Token zurückgegeben")
        if not any(str(info["id"]) == self.league for info in get_leagues_infos(token)):
            raise ValueError("Der Account gehört nicht zur konfigurierten Liga")
        self.token = token

    def pending(self, now):
        return self.db.execute("""
            SELECT kind, target, amount FROM actions
            WHERE account = ? AND league = ? AND until_at > ?
              AND state IN ('attempted', 'sent')
        """, (self.account_key, self.league, now)).fetchall()

    def execute(self, action, now):
        if quiet_until(datetime.now(BERLIN)):
            LOG.info("Ruhephase begonnen: %s wird übersprungen.", action.kind)
            return
        state = "attempted" if self.live else "simulated"
        cursor = self.db.execute("""
            INSERT INTO actions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (now, self.account_key, self.league, action.kind, action.key,
              json.dumps(action.body), state, action.amount, now + action.hold_seconds))
        self.db.commit()
        LOG.info("%s %s %s %s", state, action.kind, action.key, action.body)
        if not self.live:
            return

        response = requests.post(
            f"{self.base}/{action.path}", json=action.body,
            headers={"Authorization": f"Bearer {self.token}"},
            timeout=20, allow_redirects=False,
        )
        if not 200 <= response.status_code < 300:
            if response.status_code == 401:
                self.token = None
            # Keep uncertain writes in the journal so a timeout or restart cannot repeat them.
            raise ValueError(f"{action.kind}: Kickbase HTTP {response.status_code}")
        self.db.execute("UPDATE actions SET state = 'sent' WHERE rowid = ?", (cursor.lastrowid,))
        self.db.commit()
        LOG.info("sent %s %s", action.kind, action.key)

    def cycle(self, manual=False):
        now = int(time.time())
        number, scheduled_count = self.db.execute("""
            SELECT COALESCE(MAX(number), 0) + 1,
                   COUNT(CASE WHEN source != 'manual' THEN 1 END)
            FROM cycles WHERE account = ? AND league = ?
        """, (self.account_key, self.league)).fetchone()
        use_gemini = not manual and scheduled_count % 2 == 1
        source = "manual" if manual else "scheduled" if use_gemini else "rules"
        if manual:
            LOG.info("Manueller Durchlauf gestartet.")
        self.db.execute("""
            INSERT INTO cycles (account, league, number, started, state, source)
            VALUES (?, ?, ?, ?, 'running', ?)
        """, (self.account_key, self.league, number, now, source))
        self.db.commit()
        try:
            self.play_cycle(number, now, use_gemini)
        except Exception:
            self.record_cycle(number, state="error")
            raise
        self.record_cycle(number, state="done")

    def play_cycle(self, number, now, use_gemini):
        if self.token is None:
            self.connect()
        try:
            market = get_json_with_token(f"{self.base}/market", self.token)["it"]
            squad = get_players_in_squad(self.token, self.league)["it"]
            budget = get_budget(self.token, self.league)
            current = get_json_with_token(f"{self.base}/lineup", self.token)
        except requests.HTTPError as error:
            if error.response.status_code == 401:
                self.token = None
            raise

        if type(budget) is not int:
            raise ValueError("Unerwartetes Budgetformat")
        if not isinstance(market, list) or not isinstance(squad, list) or not isinstance(current, dict):
            raise ValueError("Unerwartetes Format für Markt, Kader oder Aufstellung")
        listed = {str(item["i"]) for item in market}
        lineup_pool = [player for player in squad if str(player["i"]) not in listed] if budget >= 0 else []
        playing_time, points = self.squad_form(squad)
        options = lineup_options(lineup_pool, playing_time)
        lineup = options[0][0] if options else None
        active = self.pending(now)
        keys = {(kind, key) for kind, key, _ in active}
        locked_funds = sum(amount for kind, _, amount in active if kind == "bid")
        available = max(0, budget - self.reserve - locked_funds)
        forecast = load_forecast(self.forecast)
        bids, sales = plan_trades(market, squad, lineup, forecast, available, self.max_bid, self.target_size)
        bids = ([] if locked_funds else [bid for bid in bids if ("bid", bid.key) not in keys])[:8]
        owned = {str(player["i"]) for player in squad}
        sale_in_progress = any(
            key in owned and (kind == "accept" or (kind == "list" and key not in listed))
            for kind, key in keys
        )
        sale = sales[0] if sales and not sale_in_progress else None
        if quiet_until(datetime.now(BERLIN)):
            LOG.info("Ruhephase begonnen. Die Entscheidung wird übersprungen.")
            return
        formation_index, bid_index, sell = self.reason(
            number, now, use_gemini, options, bids, sale, market, squad, available, forecast, playing_time
        )
        lineup = options[formation_index][0] if options else None
        snapshot = {
            "market_count": len(market), "squad_count": len(squad),
            "available": available, "budget": budget, "locked_funds": locked_funds,
            "lineup": lineup,
            "playing_time": {pid: {"percentage": percentage, "games": games}
                             for pid, (percentage, games) in playing_time.items()},
            "players": {str(player["i"]): player.get("n") or player.get("ln") or str(player["i"])
                        for player in [*market, *squad]},
        }
        try:
            if lineup and budget >= 0:
                selected = actual_selection(current, squad)
                unchanged = selected == lineup["players"] and current.get("type", lineup["type"]) == lineup["type"]
                if not unchanged:
                    key = json.dumps(lineup, sort_keys=True)
                    if ("lineup", key) not in keys:
                        self.execute(Action("lineup", key, "lineup", lineup, hold_seconds=INTERVAL), now)

            if bid_index >= 0:
                self.execute(bids[bid_index], now)
            if sale and sell and lineup and sale.key not in lineup["players"]:
                self.execute(sale, now)
        finally:
            dashboard_time = datetime.now(BERLIN)
            snapshot["overview"] = self.overview.collect(
                self.token, current, squad, market, points, forecast, self.pending(int(time.time())),
                dashboard_time.date(), int(dashboard_time.timestamp()),
                fetch=bool(self.token) and not quiet_until(dashboard_time),
            )
            self.record_cycle(number, snapshot=json.dumps(snapshot))
        LOG.info("Zyklus abgeschlossen: Markt=%d, Kader=%d, freies Budget=%d",
                 len(market), len(squad), available)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="einen Durchlauf ausführen")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    data = Path(os.getenv("KICK_DATA", "/data"))
    data.mkdir(parents=True, exist_ok=True)
    live = os.getenv("KICK_MODE", "dry-run")
    if live not in ("dry-run", "live"):
        parser.error("KICK_MODE muss dry-run oder live sein")
    try:
        account, password, league = (
            os.environ[name].strip() if name != "KICK_PASS" else os.environ[name]
            for name in ("KICK_USER", "KICK_PASS", "KICK_LEAGUE_ID")
        )
        reserve = int(os.getenv("KICK_RESERVE", "1000000"))
        max_bid = int(os.getenv("KICK_MAX_BID", "5000000"))
        target = int(os.getenv("KICK_TARGET_SQUAD", "15"))
        competition_id = int(os.getenv("KICK_COMPETITION_ID", "1"))
        if not all((account, password, league)) or min(reserve, max_bid) < 0 or target < 11 or competition_id < 1:
            raise ValueError("Account, Liga oder Handelsgrenzen sind ungültig")
    except (KeyError, ValueError) as error:
        parser.error(str(error))

    with (data / "manager.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("Ein Manager verwendet dieses Datenverzeichnis bereits")
        with sqlite3.connect(data / "manager.sqlite3") as db:
            manager = Manager(account, password, league, db, live == "live", reserve,
                              max_bid, target, data / "forecast.csv", os.getenv("KICK_GEMINI_API_KEY"), competition_id)
            schedule = RunSchedule(INTERVAL)
            if not args.once:
                start_dashboard(data / "manager.sqlite3", manager.account_key, league, live, INTERVAL,
                                bool(manager.llm_key), schedule, os.getenv("KICK_UI_CONTROL_TOKEN", "").strip())
            LOG.info("Modus=%s, Liga=%s, Intervall=%d Minuten, Ruhephase=%s–%s Europe/Berlin",
                     live, league, INTERVAL // 60, QUIET_START.strftime("%H:%M"), QUIET_END.strftime("%H:%M"))
            while True:
                manual = schedule.wait(once=args.once)
                if manual is None:
                    LOG.info("Ruhephase aktiv. Durchlauf übersprungen.")
                    return 0
                try:
                    manager.cycle(manual=manual)
                except (requests.RequestException, KeyError, TypeError, ValueError, OverflowError, RuntimeError) as error:
                    LOG.error("Zyklus abgebrochen: %s", error)
                    if args.once:
                        return 1
                finally:
                    schedule.finish(manual)
                if args.once:
                    return 0


if __name__ == "__main__":
    raise SystemExit(main())
