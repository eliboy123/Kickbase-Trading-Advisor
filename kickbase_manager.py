"""Run a Kickbase league account on a configurable schedule."""

import argparse
from contextlib import closing
import csv
from datetime import date, datetime, timedelta
import fcntl
import hashlib
import json
import logging
import math
import os
from pathlib import Path
from random import random
import sqlite3
import subprocess
import sys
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
from manager_forecast import forecast_attempt_key
from manager_github_forecast import load_state
from manager_overview import Overview, actual_selection, player_name
from manager_priority import read_priority
from manager_strategy import (
    Action, BID_SETTLEMENT_BUFFER, POINTS_WEIGHTS, TRADE_WEIGHTS, Transfer, bid_options,
    RECOVERY_WINDOW_SECONDS, lineup_options, lineup_slots, market_candidates, market_ratings, overpay_percentage,
    sales_options, squad_value, trading_credit, trading_credit_limit,
)
from manager_reasoning import DAILY_REQUEST_LIMIT, choose

DEFAULT_INTERVAL_MINUTES = 45
LINEUP_HOLD_SECONDS = 10 * 60
MATCHDAY_CHECK_LEAD_SECONDS = 20 * 60
BERLIN = ZoneInfo("Europe/Berlin")
PLAYING_TIME_REFRESH_BUDGET = 15
PLAYING_TIME_RETRY_DELAY = 3600
LOG = logging.getLogger("kickbase_manager")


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
    return [{"date": day.isoformat(), "points": by_day[day]} for day in sorted(by_day, reverse=True)[:5]]


def load_forecast(path):
    if not path.is_file():
        return {}
    oldest = datetime.now(BERLIN).date() - timedelta(days=1)
    forecast = {}
    with path.open(newline="") as file:
        for row in csv.DictReader(file):
            try:
                day = datetime.fromisoformat(row["date"]).date()
                change = float(row["predicted_mv_target"])
                if oldest <= day <= datetime.now(BERLIN).date() and math.isfinite(change):
                    pid = row["player_id"]
                    if pid not in forecast or day >= forecast[pid][0]:
                        forecast[pid] = (day, change)
            except (KeyError, TypeError, ValueError):
                continue
    return {pid: change for pid, (_, change) in forecast.items()}


class RunSchedule:
    min_minutes = 1
    max_minutes = 1440

    def __init__(self, database, account, league):
        self.database = database
        self.account = account
        self.league = league
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS schedule_settings (
                    account TEXT NOT NULL, league TEXT NOT NULL, interval_minutes INTEGER NOT NULL,
                    PRIMARY KEY (account, league)
                )
            """)
            stored = db.execute("""
                SELECT interval_minutes FROM schedule_settings WHERE account = ? AND league = ?
            """, (account, league)).fetchone()
        self.interval = (stored[0] if stored else DEFAULT_INTERVAL_MINUTES) * 60
        self.deadline = time.monotonic()
        self.matchday_check = None
        self.condition = Condition()
        self.running = False
        self.pending = False

    def request(self, *, use_gemini=False):
        with self.condition:
            if self.pending or self.running:
                return "busy"
            self.pending = "gemini" if use_gemini else True
            self.condition.notify()
            return "accepted"

    def status(self):
        with self.condition:
            next_deadline = min(self.deadline, self.matchday_check) if self.matchday_check is not None else self.deadline
            return {
                "interval": self.interval,
                "next_run_at": int(time.time() + max(0, next_deadline - time.monotonic())),
                "busy": bool(self.pending or self.running),
            }

    def update_interval(self, minutes):
        if type(minutes) is not int or not self.min_minutes <= minutes <= self.max_minutes:
            raise ValueError(f"Gib eine ganze Zahl zwischen {self.min_minutes} und {self.max_minutes} ein.")
        with self.condition:
            with closing(sqlite3.connect(self.database, timeout=3)) as db, db:
                db.execute("""
                    INSERT INTO schedule_settings (account, league, interval_minutes) VALUES (?, ?, ?)
                    ON CONFLICT (account, league) DO UPDATE SET interval_minutes = excluded.interval_minutes
                """, (self.account, self.league, minutes))
            if self.interval == minutes * 60:
                return
            self.interval = minutes * 60
            self.deadline = time.monotonic() + self.interval
            self.condition.notify()
            LOG.info("Automatisches Intervall auf %d Minuten geändert.", minutes)

    def set_matchday_check(self, kickoff):
        delay = kickoff - MATCHDAY_CHECK_LEAD_SECONDS - time.time() if kickoff is not None else 0
        with self.condition:
            self.matchday_check = time.monotonic() + delay if delay > 0 else None
            self.condition.notify()

    def wait(self):
        with self.condition:
            while True:
                now = time.monotonic()
                deadline = min(self.deadline, self.matchday_check) if self.matchday_check is not None else self.deadline
                remaining = deadline - now
                if remaining > 0 and not self.pending:
                    self.condition.wait(timeout=remaining)
                    continue
                manual = self.pending if remaining > 0 else False
                if manual:
                    self.pending = False
                elif self.deadline <= now:
                    self.deadline += self.interval
                if self.matchday_check is not None and self.matchday_check <= now:
                    self.matchday_check = None
                self.running = True
                return manual

    def finish(self, manual):
        with self.condition:
            if not manual:
                now = time.monotonic()
                while self.deadline <= now:
                    self.deadline += self.interval
            self.running = False


class Manager:
    def __init__(self, account, password, league, db, live, forecast, llm_key=None, competition_id=1):
        self.account = account
        self.account_key = hashlib.sha256(account.casefold().encode()).hexdigest()
        self.password = password
        self.league = league
        self.db = db
        self.live = live
        self.forecast = forecast
        self.llm_key = llm_key
        self.competition_id = competition_id
        self.playing_time_retry_at = 0
        self.kickoff = None
        self.token = None
        self.base = f"{BASE_URL}/leagues/{quote(league, safe='')}"
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS actions (
                at INTEGER NOT NULL, account TEXT NOT NULL, league TEXT NOT NULL,
                kind TEXT NOT NULL, target TEXT NOT NULL, details TEXT NOT NULL,
                state TEXT NOT NULL, amount INTEGER NOT NULL, until_at INTEGER NOT NULL,
                decision_source TEXT
            )
        """)
        if "decision_source" not in {row[1] for row in self.db.execute("PRAGMA table_info(actions)")}:
            self.db.execute("ALTER TABLE actions ADD COLUMN decision_source TEXT")
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS cycles (
                account TEXT NOT NULL, league TEXT NOT NULL, number INTEGER NOT NULL,
                started INTEGER NOT NULL, state TEXT NOT NULL, source TEXT NOT NULL,
                requested INTEGER NOT NULL DEFAULT 0, reason TEXT, snapshot TEXT,
                manual INTEGER NOT NULL DEFAULT 0, gemini_actions INTEGER,
                PRIMARY KEY (account, league, number)
            )
        """)
        cycle_columns = {row[1] for row in self.db.execute("PRAGMA table_info(cycles)")}
        if "manual" not in cycle_columns:
            with self.db:
                self.db.execute("ALTER TABLE cycles ADD COLUMN manual INTEGER NOT NULL DEFAULT 0")
                self.db.execute("UPDATE cycles SET manual = 1 WHERE source = 'manual'")
        if "gemini_actions" not in cycle_columns:
            self.db.execute("ALTER TABLE cycles ADD COLUMN gemini_actions INTEGER")
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS transfer_priority (
                account TEXT NOT NULL, league TEXT NOT NULL, player TEXT NOT NULL, name TEXT NOT NULL,
                PRIMARY KEY (account, league)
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
        if "point_games" not in columns:
            self.db.execute("ALTER TABLE playing_time ADD COLUMN point_games INTEGER")
        if "recent_matches" not in columns:
            self.db.execute("ALTER TABLE playing_time ADD COLUMN recent_matches TEXT")
        self.db.commit()
        self.overview = Overview(db, f"{self.account_key}:{league}", competition_id, self.base)

    def squad_form(self, squad, candidates=()):
        today = datetime.now(BERLIN).date()
        day = today.isoformat()
        stored = {
            player: (checked_on, percentage, games, average, point_games, matches)
            for player, checked_on, percentage, games, average, point_games, matches in self.db.execute("""
                SELECT player, checked_on, percentage, games, average_points, point_games, recent_matches
                FROM playing_time WHERE competition = ?
            """, (self.competition_id,))
        }
        # Fetch available starters first, followed by every other squad player for the dashboard.
        eligible = [str(player["i"]) for player in [*sorted(squad, key=lambda player: player.get("st") != 0), *candidates]]
        deadline = time.monotonic() + PLAYING_TIME_REFRESH_BUDGET
        for player_id in dict.fromkeys(eligible):
            if player_id in stored and stored[player_id][0] == day and stored[player_id][5] is not None:
                continue
            if time.monotonic() >= deadline or time.monotonic() < self.playing_time_retry_at:
                break
            try:
                entries = get_player_performance_entries(
                    self.token, self.competition_id, quote(player_id, safe=""),
                    retry_rate_limits=False, timeout=4,
                )
                percentage, games = playing_time_estimate(entries, today)
                matches = recent_points(entries, today)
                point_games = len(matches)
                average = round(sum(match["points"] for match in matches) / point_games, 1) if point_games else None
            except requests.HTTPError as error:
                if error.response is None or error.response.status_code != 404:
                    self.playing_time_retry_at = time.monotonic() + PLAYING_TIME_RETRY_DELAY
                    LOG.info("Einsatzzeit-Historie vorübergehend nicht verfügbar.")
                    break
                percentage, games, average, point_games, matches = None, 0, None, 0, []
            except requests.RequestException:
                self.playing_time_retry_at = time.monotonic() + PLAYING_TIME_RETRY_DELAY
                LOG.info("Einsatzzeit-Historie vorübergehend nicht verfügbar.")
                break
            except (KeyError, TypeError, ValueError):
                percentage, games, average, point_games, matches = None, 0, None, 0, []

            match_data = json.dumps(matches)
            stored[player_id] = (day, percentage, games, average, point_games, match_data)
            self.db.execute("""
                INSERT OR REPLACE INTO playing_time
                (competition, player, checked_on, percentage, games, average_points, point_games, recent_matches)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (self.competition_id, player_id, day, percentage, games, average, point_games, match_data))
        self.db.commit()
        fresh = {pid: stored[pid] for pid in eligible if pid in stored and stored[pid][0] == day}
        playing_time = {pid: (row[1], row[2]) for pid, row in fresh.items() if row[1] is not None}
        points = {pid: (row[3], row[4]) for pid, row in fresh.items() if row[3] is not None}
        recent = {pid: json.loads(stored[pid][5]) for pid in eligible if pid in stored and stored[pid][5]}
        return playing_time, points, recent

    def record_cycle(self, number, **fields):
        # Column names come exclusively from internal call sites.
        assignments = ", ".join(f"{key} = ?" for key in fields)
        self.db.execute(
            f"UPDATE cycles SET {assignments} WHERE account = ? AND league = ? AND number = ?",
            (*fields.values(), self.account_key, self.league, number),
        )
        self.db.commit()

    def decide(self, number, now, use_gemini, formations, sales, bids, finance, fallback_bids, names, playing_time,
               *, force_gemini=False):
        sale_index = 0 if sales else -1
        fallback = (sale_index, 0 if formations[sale_index] else -1, fallback_bids)
        if not use_gemini:
            return (*fallback, "rules")
        if not sales and not bids and len(formations[-1]) <= (0 if force_gemini else 1):
            source = "gemini_skipped" if force_gemini else "rules"
            reason = ("Keine zulässigen Gebote, Direktverkäufe oder Aufstellungen." if force_gemini
                      else "Keine Auswahl zwischen mehreren Spielaktionen.")
            self.record_cycle(number, source=source, reason=reason)
            return (*fallback, source)

        source = "gemini_skipped" if force_gemini else "fallback"
        explanation = "Gemini-Schlüssel fehlt."
        requests_today = self.db.execute(
            "SELECT COUNT(*) FROM cycles WHERE requested = 1 AND started > ?", (now - 86400,)
        ).fetchone()[0]
        if self.llm_key and requests_today >= DAILY_REQUEST_LIMIT:
            explanation = "Tageslimit des Managers erreicht."
        elif self.llm_key:
            self.record_cycle(number, requested=1, source="gemini_pending")
            lineup_options = {
                sale_index: [{
                    "index": index, "shape": lineup["type"], "points": score,
                    "players": [{"name": names.get(pid, pid), "playing_time_pct": playing_time.get(pid, (None, 0))[0]}
                                for pid in lineup["players"]],
                } for index, (lineup, score) in enumerate(options)]
                for sale_index, options in formations.items()
            }
            context = {
                **finance,
                "formations_without_sale": lineup_options[-1],
                "points_weights": POINTS_WEIGHTS,
                "trade_weights": TRADE_WEIGHTS,
                "bids": [{"index": i, "player_id": bid.action.key, "player": names[bid.action.key],
                          **bid.metrics, "reason": bid.reason} for i, bid in enumerate(bids)],
                "sales": [{"index": i, "player": names[sale.action.key], "amount": sale.action.amount,
                           **sale.metrics, "reason": sale.reason, "formations": lineup_options[i]}
                          for i, sale in enumerate(sales)],
            }
            try:
                sale_index, formation, bid_indices, explanation = choose(self.llm_key, context)
                self.record_cycle(number, source="gemini", reason=explanation)
                LOG.info("Gemini-Entscheidung: %d Gebote, %d Direktverkäufe, Aufstellung %s",
                         len(bid_indices), int(sale_index >= 0), "gewählt" if formation >= 0 else "offen")
                if finance.get("required_bid_id"):
                    bid_indices.sort()
                return sale_index, formation, [bids[index] for index in bid_indices], "gemini"
            except (requests.RequestException, ValueError, TypeError, KeyError, IndexError) as error:
                # The provider URL, key, and raw response are never passed to logs or the UI.
                explanation = str(error) if str(error).startswith("Gemini HTTP ") else "Gemini nicht verfügbar oder Antwort ungültig."
        self.record_cycle(number, source=source, reason=explanation)
        LOG.info("Gemini-Lauf ohne Ausführung: %s" if force_gemini else "Regelbasierter Ersatzlauf: %s", explanation)
        return (*fallback, source)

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

    def execute(self, action, now, *, decision_source="rules"):
        state = "attempted" if self.live else "simulated"
        cursor = self.db.execute("""
            INSERT INTO actions (
                at, account, league, kind, target, details, state, amount, until_at, decision_source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (now, self.account_key, self.league, action.kind, action.key,
              json.dumps(action.body), state, action.amount, now + action.hold_seconds, decision_source))
        self.db.commit()
        LOG.info("%s %s %s %s", state, action.kind, action.key, action.body)
        if not self.live:
            return

        send = requests.delete if action.kind == "withdraw_bid" else requests.post
        response = send(
            f"{self.base}/{action.path}", json=action.body,
            headers={"Authorization": f"Bearer {self.token}"},
            timeout=20, allow_redirects=False,
        )
        if not 200 <= response.status_code < 300:
            if response.status_code == 401:
                self.token = None
            # Keep uncertain writes in the journal so a timeout or restart cannot repeat them.
            raise ValueError(f"{action.kind}: Kickbase HTTP {response.status_code}")
        with self.db:
            self.db.execute("UPDATE actions SET state = 'sent' WHERE rowid = ?", (cursor.lastrowid,))
            if action.kind == "withdraw_bid":
                self.db.execute("""
                    UPDATE actions SET until_at = ? WHERE account = ? AND league = ?
                    AND target = ? AND kind IN ('bid', 'withdraw_bid') AND until_at > ?
                """, (now, self.account_key, self.league, action.key, now))
                self.db.execute(
                    "DELETE FROM overview_cache WHERE scope = ? AND resource = ?",
                    (self.overview.scope, f"offers:{action.key}"),
                )
        LOG.info("sent %s %s (Entscheidung: %s)", action.kind, action.key, decision_source)

    def cycle(self, manual=False, *, force_gemini=False):
        now = int(time.time())
        number, scheduled_count = self.db.execute("""
            SELECT COALESCE(MAX(number), 0) + 1,
                   COUNT(CASE WHEN manual = 0 THEN 1 END)
            FROM cycles WHERE account = ? AND league = ?
        """, (self.account_key, self.league)).fetchone()
        use_gemini = force_gemini or (not manual and scheduled_count % 2 == 1)
        source = "scheduled" if use_gemini else "manual" if manual else "rules"
        if manual:
            LOG.info("Manueller Durchlauf mit %s gestartet.", "Gemini" if force_gemini else "Spielregeln")
        self.db.execute("""
            INSERT INTO cycles (account, league, number, started, state, source, manual)
            VALUES (?, ?, ?, ?, 'running', ?, ?)
        """, (self.account_key, self.league, number, now, source, manual))
        self.db.commit()
        last_action = self.db.execute("SELECT COALESCE(MAX(rowid), 0) FROM actions").fetchone()[0]
        fields = {"state": "done"}
        try:
            self.play_cycle(number, now, use_gemini, force_gemini=force_gemini)
        except Exception:
            fields["state"] = "error"
            raise
        finally:
            if use_gemini:
                fields["gemini_actions"] = self.db.execute("""
                    SELECT COUNT(*) FROM actions WHERE rowid > ? AND account = ? AND league = ?
                    AND decision_source = 'gemini' AND state = ?
                """, (last_action, self.account_key, self.league, "sent" if self.live else "simulated")).fetchone()[0]
            self.record_cycle(number, **fields)

    def play_cycle(self, number, now, use_gemini, *, force_gemini=False):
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
        owned = {str(item["i"]) for item in squad}
        selectable = [player for player in squad if str(player["i"]) not in listed]
        active = self.pending(now)
        keys = {(kind, key) for kind, key, _ in active}
        local_now = datetime.fromtimestamp(now, BERLIN)
        self.kickoff = self.overview.kickoff(self.token, local_now.date(), now)
        checkpoint = self.kickoff
        protected = checkpoint is None or checkpoint - now <= RECOVERY_WINDOW_SECONDS
        market_value = squad_value(squad)
        credit_limit = trading_credit_limit(market_value)
        credit = trading_credit(market_value, checkpoint, now)
        advisor = load_forecast(self.forecast)
        forecasts = self.overview.forecasts(self.token, [*squad, *market], advisor, local_now.date(), now)
        decision_forecasts = {pid: estimate for pid, estimate in forecasts.items() if estimate[1] != "sparse_trend"}
        overview = self.overview.collect(self.token, current, squad, market, {}, forecasts, active, now)

        open_bids = {pid: amount for kind, pid, amount in active if kind == "bid" and pid not in owned}
        confirmed_bids = {}
        for entry in overview["bids"]:
            if entry["amount"] is not None:
                if entry["source"] == "kickbase":
                    confirmed_bids.setdefault(entry["id"], []).append(entry)
                else:
                    open_bids[entry["id"]] = max(entry["amount"], open_bids.get(entry["id"], 0))
        for pid, offers in confirmed_bids.items():
            open_bids[pid] = max(sum(offer["amount"] for offer in offers), open_bids.get(pid, 0))
        transfer_priority = read_priority(self.db, self.account_key, self.league)
        priority_id = transfer_priority["id"] if transfer_priority else None
        if priority_id in owned:
            with self.db:
                self.db.execute("DELETE FROM transfer_priority WHERE account = ? AND league = ? AND player = ?",
                                (self.account_key, self.league, priority_id))
            priority_id = None
        priority_active = any(str(player["i"]) == priority_id
                              for player in market_candidates(market, owned, open_bids, None))
        unknown_commitments = (not overview["bids_identified"] or overview["bids_partial"]
                               or any(bid["amount"] is None for bid in overview["bids"]))
        locked_funds = sum(open_bids.values())
        projected_balance = budget - locked_funds
        credit_until = max(0, checkpoint - now - RECOVERY_WINDOW_SECONDS) if checkpoint is not None else 0
        recovery_floor = credit_limit if checkpoint is None else credit
        recovery_gap = max(0, -recovery_floor - projected_balance)
        cancellations = []
        if recovery_gap:
            slots = lineup_slots(selectable)
            for player in sorted(market, key=lambda p: (
                lineup_slots([*selectable, p]) > slots, -(open_bids.get(str(p["i"]), 0))
            )):
                pid = str(player["i"])
                offers = confirmed_bids.get(pid, [])
                if len(offers) != 1 or ("withdraw_bid", pid) in keys or pid in owned:
                    continue
                offer = offers[0]
                expiry = player.get("exs")
                if not offer.get("offer_id") or type(expiry) is not int or expiry <= 0:
                    continue
                route = f"market/{quote(pid, safe='')}/offers/{quote(offer['offer_id'], safe='')}"
                cancellations.append(Action("withdraw_bid", pid, route, None, offer["amount"],
                                            expiry + BID_SETTLEMENT_BUFFER))
                recovery_gap -= offer["amount"]
                if recovery_gap <= 0:
                    break

        available = max(0, projected_balance + credit) if not unknown_commitments else 0
        candidates = list(market_candidates(market, owned, open_bids, available))
        stale_bids = []
        if available > 0:
            for player in market:
                pid = str(player["i"])
                if priority_active and pid != priority_id:
                    continue
                own_offers = confirmed_bids.get(pid, [])
                if len(own_offers) != 1 or pid in owned or ("withdraw_bid", pid) in keys:
                    continue
                own_offer = own_offers[0]
                value, expiry = player.get("mv"), player.get("exs")
                if type(value) is not int or value <= own_offer["amount"] or type(expiry) is not int or expiry <= 0:
                    continue
                if own_offer.get("offer_id"):
                    stale_bids.append((player, own_offer))
                else:
                    LOG.info("Gebot unter Marktwert für %s: Angebots-ID fehlt", pid)
        analysis_pool = [*candidates, *(player for player, _ in stale_bids)]
        rolls = {str(player["i"]): random() for player in analysis_pool}
        matchups = self.overview.matchups(self.token, [*analysis_pool, *squad, *market], local_now.date(), now)
        playing_time, points, recent_matches = self.squad_form(squad, [*analysis_pool, *market])
        debt = max(0, recovery_gap)
        if protected and checkpoint is not None:
            debt = max(debt, -budget)
        sales = sales_options(squad, selectable, playing_time, points, decision_forecasts, protected, debt, matchups)
        sales = [sale for sale in sales if not any((kind, sale.action.key) in keys for kind in ("sell", "accept"))]
        sale_choices = sales[:5]
        sale = sales[0] if sales else None
        # A sale can reduce the collateral. Its proceeds are available only after Kickbase credits them.
        planned_value = market_value - max((item.action.amount for item in sale_choices), default=0)
        planning_credit = trading_credit(max(0, planned_value), checkpoint, now)
        available = max(0, projected_balance + planning_credit) if not unknown_commitments else 0

        # Open bids can improve future coverage, but cannot secure the actual lineup.
        remaining_squad = [p for p in selectable if not sale or str(p["i"]) != sale.action.key]
        seconds_to_checkpoint = max(0, checkpoint - now) if protected and checkpoint is not None else None
        projected = [*remaining_squad, *(p for p in market if str(p["i"]) in open_bids
                     and (seconds_to_checkpoint is None
                          or type(p.get("exs")) is int and p["exs"] <= seconds_to_checkpoint))]
        remaining_budget = available
        remaining_cash = max(0, projected_balance)
        replacements = []
        for player, old in stale_bids:
            pid = str(player["i"])
            limit = remaining_budget + open_bids[pid]
            cash_limit = remaining_cash + open_bids[pid]
            eligible = list(market_candidates([player], owned, (), limit))
            without_player = [p for p in projected if str(p["i"]) != pid]
            ranked = bid_options(eligible, without_player, points, playing_time, decision_forecasts, matchups, rolls, limit,
                                 cash=cash_limit, credit_until=credit_until, priority_id=priority_id)
            route = f"market/{quote(pid, safe='')}/offers"
            expiry = player["exs"]
            if ranked:
                bid = ranked[0]
            else:
                # Maintain an existing bid even if it is no longer eligible as a new purchase.
                value = player["mv"]
                asking = player.get("prc", player.get("price"))
                if type(asking) is not int or asking <= 0:
                    continue
                amount = max(value, asking)
                if amount > min(limit, cash_limit):
                    LOG.info("Gebot unter Marktwert für %s: Budget für Erhöhung fehlt", pid)
                    continue
                bid = Transfer(Action("bid", pid, route, {"price": amount}, amount,
                                      expiry + BID_SETTLEMENT_BUFFER),
                               {"price": amount, "expires_in": expiry, "market_value": value, "priority": "mid",
                                "overpay_pct": overpay_percentage(amount, value)},
                               "Vorhandenes Gebot an den Marktwert anpassen")
            increase = max(0, bid.action.amount - open_bids[pid])
            remaining_budget -= increase
            if bid.metrics.get("requires_cash", True):
                remaining_cash -= increase
            withdraw = Action("withdraw_bid", pid, f"{route}/{quote(old['offer_id'], safe='')}", None,
                              old["amount"], expiry + BID_SETTLEMENT_BUFFER)
            replacements.append((withdraw, bid))

        candidates = list(market_candidates(candidates, owned, open_bids, remaining_budget))
        finance = {
            "bid_budget": remaining_budget, "cash_bid_budget": min(remaining_budget, remaining_cash),
            "kickoff": checkpoint, "squad_value": market_value, "trading_credit": credit,
            "projected_balance": projected_balance, "recovering_for_matchday": protected,
        }
        ranking = bid_options(candidates, projected, points, playing_time, decision_forecasts, matchups, rolls,
                              remaining_budget, seconds_to_checkpoint, cash=remaining_cash,
                              credit_until=credit_until, priority_id=priority_id)
        priority_waiting = priority_active and not any(bid.metrics["user_priority"] for bid in ranking)
        if priority_waiting:
            ranking = [bid for bid in ranking if seconds_to_checkpoint is not None
                       and bid.metrics["fills_lineup_slot"] and bid.metrics["expires_in"] <= seconds_to_checkpoint]
        if priority_active and ranking:
            finance["required_bid_id"] = ranking[0].action.key
        market_scores = market_ratings(market, selectable, points, playing_time, forecasts, matchups)
        ranked_by_id = {bid.action.key: bid for bid in ranking}
        for player in market:
            pid = str(player["i"])
            rating = market_scores[pid]
            rating["recent_matches"] = recent_matches.get(pid, [])
            rating["user_priority"] = pid == priority_id
            bid = ranked_by_id.get(pid)
            if bid:
                rating.update({
                    "priority": bid.metrics["priority"], "score": bid.metrics["score"],
                    "fills_lineup_slot": bid.metrics["fills_lineup_slot"], "bid_status": "eligible",
                })
            elif pid in owned:
                rating["bid_status"] = "owned"
            elif pid in open_bids:
                rating["bid_status"] = "open_bid"
            elif player.get("st") != 0:
                rating["bid_status"] = "player_status"
            elif unknown_commitments:
                rating["bid_status"] = "uncertain_budget"
            elif priority_waiting and pid == priority_id:
                rating["bid_status"] = "priority_budget"
            elif priority_waiting:
                rating["bid_status"] = "priority_reserved"
            elif next(market_candidates([player], (), (), None), None) is None:
                rating["bid_status"] = "listing_data"
            elif next(market_candidates([player], (), (), remaining_budget), None) is None:
                rating["bid_status"] = "budget"
            else:
                rating["bid_status"] = "rules"
        model_bids = ranking
        fallback_bids = []
        while ranking:
            best = ranking[0]
            fallback_bids.append(best)
            remaining_budget -= best.action.amount
            if best.metrics["requires_cash"]:
                remaining_cash -= best.action.amount
            projected.append(next(player for player in candidates if str(player["i"]) == best.action.key))
            candidates = [p for p in candidates if str(p["i"]) != best.action.key
                          and max(p["mv"], p.get("prc", p.get("price"))) <= remaining_budget]
            ranking = bid_options(candidates, projected, points, playing_time, decision_forecasts, matchups, rolls,
                                  remaining_budget, seconds_to_checkpoint, cash=remaining_cash,
                                  credit_until=credit_until, priority_id=priority_id)
            if priority_active and not any(bid.metrics["user_priority"] for bid in fallback_bids):
                next_priority = next((bid for bid in ranking if bid.metrics["user_priority"]), None)
                if next_priority is None:
                    ranking = [bid for bid in ranking if seconds_to_checkpoint is not None
                               and bid.metrics["fills_lineup_slot"] and bid.metrics["expires_in"] <= seconds_to_checkpoint]

        names = {str(player["i"]): player_name(player) for player in [*market, *squad]}
        formations = {-1: lineup_options(selectable, playing_time, points, matchups)}
        for index, candidate_sale in enumerate(sale_choices):
            available_players = [p for p in selectable if str(p["i"]) != candidate_sale.action.key]
            formations[index] = lineup_options(available_players, playing_time, points, matchups)
        if protected:
            formations = {index: options[:1] for index, options in formations.items()}
        sale_index, formation_index, bids, decision_source = self.decide(
            number, now, use_gemini, formations, sale_choices, model_bids, finance, fallback_bids, names, playing_time,
            force_gemini=force_gemini,
        )
        execute_actions = not force_gemini or decision_source == "gemini"
        if not execute_actions:
            sale_index, formation_index = -1, -1
            bids, replacements, cancellations = [], [], []
        sale = sale_choices[sale_index] if sale_index >= 0 else None
        remaining_squad = [p for p in selectable if not sale or str(p["i"]) != sale.action.key]
        lineup = formations[sale_index][formation_index][0] if formation_index >= 0 else None
        snapshot = {
            "market_count": len(market), "squad_count": len(squad),
            "available": available, "budget": budget, "locked_funds": locked_funds,
            "lineup": lineup,
            "market_scores": market_scores,
            "matchday": {"checkpoint": checkpoint, "protected": protected, "squad_value": market_value,
                         "credit_limit": credit_limit, "active_credit": credit,
                         "lineup_slots": lineup_slots(selectable), "budget_after_bids": projected_balance,
                         "bids_unconfirmed": unknown_commitments},
            "transfer_plan": [
                {"kind": plan.action.kind, "player": names[plan.action.key], "reason": plan.reason,
                 "decision_source": decision_source, **plan.metrics}
                for plan in [*([sale] if sale else []), *bids]
            ] + [
                {**bid.metrics, "kind": "raise_bid", "player": names[bid.action.key], "old_price": withdraw.amount,
                 "decision_source": "rules",
                 "reason": "Bisheriges Gebot liegt unter dem aktuellen Marktwert"}
                for withdraw, bid in replacements
            ] + [
                {"kind": "withdraw_bid", "player": names[action.key], "price": action.amount, "decision_source": "rules",
                 "reason": "Gebundenes Budget für den Spieltag freimachen"}
                for action in cancellations
            ],
            "playing_time": {pid: {"percentage": percentage, "games": games}
                             for pid, (percentage, games) in playing_time.items()},
            "players": names,
        }
        try:
            if not execute_actions:
                return
            for action in cancellations:
                try:
                    self.execute(action, int(time.time()))
                except (requests.RequestException, ValueError):
                    LOG.warning("Gebot %s konnte für den Spieltag nicht bestätigt zurückgezogen werden.", action.key)
                else:
                    if self.live:
                        locked_funds = max(0, locked_funds - action.amount)

            recovering = protected and checkpoint is not None and budget < locked_funds
            if lineup and budget >= 0 and not recovering:
                selected = actual_selection(current, squad)
                unchanged = selected == lineup["players"] and current.get("type", lineup["type"]) == lineup["type"]
                if not unchanged:
                    key = json.dumps(lineup, sort_keys=True)
                    if ("lineup", key) not in keys:
                        self.execute(Action("lineup", key, "lineup", lineup, hold_seconds=LINEUP_HOLD_SECONDS),
                                     int(time.time()), decision_source=decision_source)

            if sale:
                protect_now = checkpoint is None or checkpoint - time.time() <= RECOVERY_WINDOW_SECONDS
                if not protect_now or lineup_slots(remaining_squad) == lineup_slots(selectable):
                    LOG.info("Transferauswahl %s %s: %s", sale.action.kind, sale.action.key, sale.reason)
                    self.execute(sale.action, int(time.time()), decision_source=decision_source)
            if recovering:
                # Cash from a sale is usable only after Kickbase reports a higher balance.
                recovery_squad = [p for p in squad if not sale or str(p["i"]) != sale.action.key]
                credited = True
                if self.live and sale:
                    updated_budget = get_budget(self.token, self.league, retry_rate_limits=False, timeout=4)
                    credited = updated_budget > budget
                    budget = updated_budget
                while self.live and credited and budget < locked_funds and time.time() < checkpoint:
                    options = sales_options(recovery_squad, remaining_squad, playing_time, points, decision_forecasts,
                                            True, locked_funds - budget, matchups)
                    extra_sale = next((p for p in options if not any((kind, p.action.key) in keys
                                       for kind in ("sell", "accept"))), None)
                    if not extra_sale:
                        break
                    self.execute(extra_sale.action, int(time.time()))
                    snapshot["transfer_plan"].append({
                        "kind": "sell", "player": names[extra_sale.action.key], "reason": extra_sale.reason,
                        "decision_source": "rules",
                        **extra_sale.metrics,
                    })
                    recovery_squad = [p for p in recovery_squad if str(p["i"]) != extra_sale.action.key]
                    remaining_squad = [p for p in remaining_squad if str(p["i"]) != extra_sale.action.key]
                    updated_budget = get_budget(self.token, self.league, retry_rate_limits=False, timeout=4)
                    if updated_budget <= budget:
                        break
                    budget = updated_budget
                recovery_lineups = lineup_options(remaining_squad, playing_time, points, matchups)
                lineup = recovery_lineups[0][0] if recovery_lineups else None
                snapshot["lineup"] = lineup
                snapshot["matchday"]["lineup_slots"] = lineup_slots(remaining_squad)
                snapshot["matchday"]["budget_after_bids"] = budget - locked_funds
                if lineup and budget >= 0 and actual_selection(current, squad) != lineup["players"]:
                    key = json.dumps(lineup, sort_keys=True)
                    if ("lineup", key) not in keys:
                        self.execute(Action("lineup", key, "lineup", lineup, hold_seconds=LINEUP_HOLD_SECONDS),
                                     int(time.time()))

            for withdraw, bid in replacements:
                write_time = int(time.time())
                if write_time + 20 >= now + bid.metrics["expires_in"]:
                    continue
                LOG.info("Transferauswahl Gebot %s erhöhen: %d → %d", bid.action.key, withdraw.amount, bid.action.amount)
                self.execute(withdraw, write_time)
                if self.live:
                    locked_funds = max(0, locked_funds - open_bids[bid.action.key]) + bid.action.amount
                self.execute(bid.action, int(time.time()))

            for bid in bids:
                write_time = int(time.time())
                if write_time >= now + bid.metrics["expires_in"]:
                    continue
                LOG.info("Transferauswahl Gebot %s: %s", bid.action.key, bid.reason)
                if self.live:
                    locked_funds += bid.action.amount
                self.execute(bid.action, write_time, decision_source=decision_source)
            if not bids and not sale and not replacements and not cancellations:
                LOG.info("Keine Transfers: %s",
                         "Budget für Transferpriorität zurückgehalten" if priority_waiting
                         else "offene Gebote nicht vollständig bestätigt" if unknown_commitments
                         else "kein passender Kauf oder Verkauf verfügbar")
            if protected and checkpoint is not None and (lineup is None or budget - locked_funds < 0
                                                         or unknown_commitments):
                LOG.warning("Spieltag noch nicht bereit: %d/11 verfügbare Plätze, Kontostand nach Geboten %d",
                            lineup_slots(remaining_squad), budget - locked_funds)
        finally:
            snapshot["budget"] = budget
            snapshot["locked_funds"] = locked_funds
            snapshot["matchday"]["budget_after_bids"] = budget - locked_funds
            snapshot["available"] = max(0, budget + planning_credit - locked_funds) if not unknown_commitments else 0
            dashboard_time = int(time.time())
            snapshot["overview"] = self.overview.collect(
                self.token, current, squad, market, points, forecasts, self.pending(dashboard_time),
                dashboard_time, fetch=False,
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
        competition_id = int(os.getenv("KICK_COMPETITION_ID", "1"))
        if not all((account, password, league)) or competition_id < 1:
            raise ValueError("Account, Liga oder Wettbewerb sind ungültig")
    except (KeyError, ValueError) as error:
        parser.error(str(error))

    with (data / "manager.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("Ein Manager verwendet dieses Datenverzeichnis bereits")
        with sqlite3.connect(data / "manager.sqlite3") as db:
            manager = Manager(account, password, league, db, live == "live", data / "forecast.csv",
                              os.getenv("KICK_GEMINI_API_KEY"), competition_id)
            schedule = RunSchedule(data / "manager.sqlite3", manager.account_key, league)
            if not args.once:
                start_dashboard(data / "manager.sqlite3", manager.account_key, league, live,
                                manager.llm_key, schedule, os.getenv("KICK_UI_CONTROL_TOKEN", "").strip())
            LOG.info("Modus=%s, Liga=%s, Intervall=%d Minuten", live, league, schedule.status()["interval"] // 60)
            forecast_worker = None
            github_forecast = league == "17735581" and bool(os.getenv("KICK_GITHUB_TOKEN", "").strip())
            forecast_enabled = not args.once and os.getenv("KICK_ADVISOR_FORECAST", "1") == "1"
            while True:
                manual = schedule.wait()
                try:
                    manager.cycle(manual=bool(manual), force_gemini=manual == "gemini")
                except (requests.RequestException, KeyError, TypeError, ValueError, OverflowError, RuntimeError) as error:
                    LOG.error("Zyklus abgebrochen: %s", error)
                    if args.once:
                        return 1
                finally:
                    schedule.finish(manual)
                    schedule.set_matchday_check(manager.kickoff)
                if forecast_enabled:
                    today = datetime.now(BERLIN).date()
                    if github_forecast:
                        state = load_state(data / "github-forecast.json", today.isoformat())
                        attempted_today = bool(state and state.get("done"))
                        worker = "manager_github_forecast.py"
                        command = [sys.executable, "-u"]
                    else:
                        attempt = data / "advisor" / "last-attempt"
                        attempted_today = attempt.is_file() and attempt.read_text() == forecast_attempt_key(today)
                        worker = "manager_forecast.py"
                        command = ["timeout", "45m", "nice", "-n", "10", sys.executable]
                    if not attempted_today and (forecast_worker is None or forecast_worker.poll() is not None):
                        try:
                            forecast_worker = subprocess.Popen(
                                [*command, str(Path(__file__).resolve().with_name(worker)), str(manager.forecast)],
                            )
                        except OSError as error:
                            LOG.warning("Advisor konnte nicht gestartet werden: %s", error)
                if args.once:
                    return 0


if __name__ == "__main__":
    raise SystemExit(main())
