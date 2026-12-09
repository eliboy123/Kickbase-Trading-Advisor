"""Read-only Kickbase data displayed by the manager dashboard."""

from datetime import date, datetime, timedelta, timezone
import json
import re
from statistics import median
import time
from urllib.parse import quote

import requests

from kickbase_api.config import BASE_URL, get_json_with_token
from kickbase_api.player import get_player_market_value

READ_ERRORS = (requests.RequestException, KeyError, TypeError, ValueError, OverflowError)
OFFER_FIELDS = ("ofs", "offers")
OPENLIGA = "https://api.openligadb.de"


def next_matchday_start(matches, now):
    """Use the first kickoff of each round, including already-played fixtures."""
    starts = {}
    for round_id, timestamp in matches:
        try:
            kickoff = datetime.fromisoformat(timestamp)
            if kickoff.tzinfo is None:
                kickoff = kickoff.replace(tzinfo=timezone.utc)
            epoch = int(kickoff.timestamp())
            if round_id is not None:
                starts[round_id] = min(epoch, starts.get(round_id, epoch))
        except (OverflowError, OSError, TypeError, ValueError):
            continue
    return min((start for start in starts.values() if start >= now - 900), default=None)


def openliga(resource, season):
    response = requests.get(f"{OPENLIGA}/{resource}/bl1/{season}", timeout=3, allow_redirects=False)
    response.raise_for_status()
    return response.json()


def club_name(value):
    normalized = str(value or "").casefold().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    words = re.findall(r"[a-z]+", normalized)
    prefixes = {"fc", "bsc", "tsg", "sc", "sv", "vfb", "vfl", "rb", "fsv", "bor", "borussia"}
    name = " ".join(word for word in words if word not in prefixes)
    return {"m gladbach": "moenchengladbach", "mainz nullfuenf": "mainz",
            "werder": "werder bremen", "schalke": "schalke"}.get(name, name)


def upcoming_matchups(table, matches, now):
    if not isinstance(matches, list):
        return {}
    table = table if isinstance(table, list) else []
    standings = {team["teamInfoId"]: (index, team) for index, team in enumerate(table)
                 if isinstance(team, dict) and type(team.get("teamInfoId")) is int}
    teams = {tid: team for tid, (_, team) in standings.items()}
    fixtures = {}
    for match in matches:
        try:
            kickoff = datetime.fromisoformat(match["matchDateTimeUTC"]).timestamp()
            home, away = match["team1"], match["team2"]
            home_id, away_id = home["teamId"], away["teamId"]
            if match.get("matchIsFinished") or kickoff <= now:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        teams.setdefault(home_id, home)
        teams.setdefault(away_id, away)
        for club, opponent, location in ((home_id, away_id, "home"), (away_id, home_id, "away")):
            rank, other = standings.get(opponent, (None, teams[opponent]))
            edge = .1 if location == "home" else -.1
            ease = (round(min(1, max(0, rank / (len(standings) - 1) + edge)), 3)
                    if rank is not None and len(standings) >= 2 else .5)
            fixtures.setdefault(club, []).append((kickoff, {
                "team": other.get("teamName") or other.get("shortName") or str(opponent),
                "location": location, "rank": rank + 1 if rank is not None else None, "ease": ease,
            }))
    by_name = {}
    for club, games in fixtures.items():
        team = teams[club]
        upcoming = [game for _, game in sorted(games, key=lambda match: match[0])[:2]]
        for alias in (team.get("teamName"), team.get("shortName")):
            if alias:
                by_name[club_name(alias)] = upcoming
    return by_name


def player_name(item):
    names = (part for part in (item.get("fn"), item.get("ln")) if isinstance(part, str))
    return item.get("n") or " ".join(names).strip() or str(item["i"])


def euro_amount(value):
    if type(value) is int and value >= 0:
        return value
    return None


def actual_selection(payload, squad):
    """Return IDs in Kickbase lineup order, or None for an unrecognized response."""
    records = payload.get("it")
    if isinstance(records, list) and all(isinstance(item, dict) for item in records) and any("lo" in item for item in records):
        slots = []
        for item in records:
            player_id, slot = str(item.get("i") or ""), item.get("lo")
            if player_id in ("", "0") or slot is None:
                continue
            if not str(slot).isdigit():
                return None
            slots.append((int(slot), player_id))
        if len({slot for slot, _ in slots}) != len(slots):
            return None
        selected = [pid for _, pid in sorted(slots)]
    else:
        players = payload.get("players")
        if not isinstance(players, list) or not all(type(pid) in (str, int) for pid in players):
            return None
        selected = [str(pid) for pid in players if str(pid) not in ("0", "")]
    owned = {str(item["i"]) for item in squad}
    if len(selected) > 11 or len(set(selected)) != len(selected) or not set(selected).issubset(owned):
        return None
    return selected


def squad_view(payload, squad, form):
    rows = {
        str(item["i"]): {
            "name": player_name(item), "position": item.get("pos"), "market_value": euro_amount(item.get("mv")),
            "average_points": form.get(str(item["i"]), (None, 0))[0],
            "games": form.get(str(item["i"]), (None, 0))[1],
        }
        for item in squad
    }
    selected = actual_selection(payload, squad)
    if selected is None:
        return {"starters": None, "bench": None}
    return {
        "starters": [rows[pid] for pid in selected],
        "bench": [row for pid, row in rows.items() if pid not in selected],
    }


def trade_history(feed, own_name):
    history = []
    for entry in feed:
        if entry.get("t") != 15:
            continue
        trade = entry.get("data") or {}
        if own_name not in (trade.get("byr"), trade.get("slr")):
            continue
        history.append({
            "date": entry.get("dt"), "name": trade.get("pn") or str(trade.get("pi") or "Unbekannt"),
            "side": "buy" if trade.get("byr") == own_name else "sell", "amount": euro_amount(trade.get("trp")),
        })
    return sorted(history, key=lambda item: item["date"] or "", reverse=True)


def next_day_trend(history, current_value, today, *, allow_sparse=False):
    values = {}
    for item in history:
        try:
            value = euro_amount(item["mv"])
            day = date.fromisoformat(item["date"])
        except (KeyError, TypeError, ValueError):
            continue
        if value and day <= today:
            values[day] = value
    days = sorted(values)[-(5 if allow_sparse else 4):]
    if len(days) < 2 or (today - days[-1]).days > 2:
        return None
    max_gap = 3 if allow_sparse else 1
    changes = [(values[end] - values[start]) / (end - start).days
               for start, end in zip(days, days[1:]) if (end - start).days <= max_gap]
    return max(0, current_value + round(median(changes))) if len(changes) >= (1 if allow_sparse else 2) else None


def offer_list(payload):
    for field in OFFER_FIELDS:
        offers = payload.get(field)
        if isinstance(offers, list) and all(isinstance(offer, dict) for offer in offers):
            return offers
    return None


class Overview:
    def __init__(self, db, scope, competition, base):
        self.db = db
        self.scope = scope
        self.competition = competition
        self.base = base
        self.backoff_until = {}
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS overview_cache (
                scope TEXT NOT NULL, resource TEXT NOT NULL, checked INTEGER NOT NULL,
                payload TEXT NOT NULL, PRIMARY KEY (scope, resource)
            )
        """)
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS market_value_observations (
                scope TEXT NOT NULL, player TEXT NOT NULL, day TEXT NOT NULL, value INTEGER NOT NULL,
                PRIMARY KEY (scope, player, day)
            )
        """)
        self.db.commit()

    def cached(self, resource, ttl, fetch, now, deadline, *, stale=False, source="kickbase"):
        row = self.db.execute(
            "SELECT checked, payload FROM overview_cache WHERE scope = ? AND resource = ?",
            (self.scope, resource),
        ).fetchone()
        if row and now - row[0] < ttl:
            return json.loads(row[1]), row[0]
        if time.monotonic() < deadline and time.monotonic() >= self.backoff_until.get(source, 0):
            try:
                payload = fetch()
            except READ_ERRORS as error:
                if isinstance(error, requests.RequestException) and (
                    not isinstance(error, requests.HTTPError) or error.response is None
                    or error.response.status_code == 429 or error.response.status_code >= 500
                ):
                    self.backoff_until[source] = time.monotonic() + 600
            else:
                self.db.execute("INSERT OR REPLACE INTO overview_cache VALUES (?, ?, ?, ?)",
                                (self.scope, resource, now, json.dumps(payload)))
                return payload, now
        return (json.loads(row[1]), row[0]) if row and stale else (None, None)

    def forecasts(self, token, players, advisor, today, now, *, seconds=15):
        values = {str(player["i"]): value for player in players if (value := euro_amount(player.get("mv")))}
        oldest = (today - timedelta(days=7)).isoformat()
        self.db.execute("DELETE FROM market_value_observations WHERE scope = ? AND day < ?", (self.scope, oldest))
        self.db.executemany("""
            INSERT INTO market_value_observations (scope, player, day, value) VALUES (?, ?, ?, ?)
            ON CONFLICT (scope, player, day) DO UPDATE SET value = excluded.value
        """, ((self.scope, pid, today.isoformat(), value) for pid, value in values.items()))
        self.db.commit()
        observations = {}
        for pid, day, value in self.db.execute("""
            SELECT player, day, value FROM market_value_observations WHERE scope = ?
        """, (self.scope,)):
            observations.setdefault(pid, []).append({"date": day, "mv": value})

        deadline = time.monotonic() + seconds
        forecasts = {}
        for pid, value in values.items():
            if pid in advisor:
                forecasts[pid] = (round(advisor[pid]), "advisor")
                continue
            history, _ = self.cached(
                f"forecast-history:{self.competition}:{pid}", 21600,
                lambda: self.market_history(token, pid, value, today),
                now, deadline, stale=True,
            )
            samples = [*observations.get(pid, []), *(history or [])]
            estimate = next_day_trend(samples, value, today)
            if estimate is not None:
                forecasts[pid] = (estimate - value, "trend")
            else:
                estimate = next_day_trend(samples, value, today, allow_sparse=True)
                if estimate is not None:
                    forecasts[pid] = (estimate - value, "sparse_trend")
        self.db.commit()
        return forecasts

    def market_history(self, token, pid, value, today):
        player = quote(pid, safe="")
        league = self.base.rsplit("/", 1)[-1]
        try:
            history = get_player_market_value(token, self.competition, player, 7, league_id=league,
                                              timeframe=92, retry_rate_limits=False, timeout=3)
        except requests.HTTPError as error:
            if error.response is None or error.response.status_code not in (400, 403, 404):
                raise
            history = []
        if next_day_trend(history, value, today) is not None:
            return history
        try:
            competition_history = get_player_market_value(token, self.competition, player, 7,
                                                          timeframe=92, retry_rate_limits=False, timeout=3)
        except requests.HTTPError as error:
            if error.response is None or error.response.status_code not in (400, 403, 404):
                raise
            return history
        return [*competition_history, *history]

    def kickoff(self, token, today, now):
        deadline = time.monotonic() + 8
        data, _ = self.cached(
            f"matchdays:{self.competition}", 1800,
            lambda: get_json_with_token(f"{BASE_URL}/competitions/{self.competition}/matchdays", token,
                                        retry_rate_limits=False, timeout=3)["it"],
            now, deadline,
        )
        kickoff = next_matchday_start(
            ((match.get("day", group.get("day")), match.get("dt"))
             for group in data or [] if isinstance(group, dict)
             for match in group.get("it") or [] if isinstance(match, dict)), now,
        )
        if kickoff is None and self.competition == 1:
            season = today.year if today.month >= 7 else today.year - 1
            fixtures, _ = self.cached(f"fixtures:{season}", 1800, lambda: openliga("getmatchdata", season),
                                      now, deadline, source="openliga")
            kickoff = next_matchday_start(
                ((match.get("group", {}).get("groupOrderID"), match.get("matchDateTimeUTC"))
                 for match in fixtures or [] if isinstance(match, dict) and isinstance(match.get("group"), dict)), now,
            )
        self.db.commit()
        return kickoff

    def matchups(self, token, market, today, now):
        if self.competition != 1 or not market:
            return {}
        season = today.year if today.month >= 7 else today.year - 1
        deadline = time.monotonic() + 10

        matches, _ = self.cached(f"fixtures:{season}", 1800, lambda: openliga("getmatchdata", season),
                                 now, deadline, stale=True, source="openliga")
        table, _ = self.cached(f"standings:{season}", 21600, lambda: openliga("getbltable", season),
                               now, deadline, stale=True, source="openliga")
        fixtures = upcoming_matchups(table, matches, now)
        if not fixtures:
            self.db.commit()
            return {}
        clubs, _ = self.cached(
            "kickbase-clubs:1", 86400,
            lambda: get_json_with_token(f"{BASE_URL}/competitions/1/table", token,
                                        retry_rate_limits=False, timeout=3)["it"],
            now, deadline, stale=True,
        )
        names = {str(team.get("tid")): team.get("tn") for team in clubs or [] if isinstance(team, dict)}
        result = {}
        for player in {str(player["i"]): player for player in market}.values():
            pid = str(player["i"])
            upcoming = (fixtures.get(club_name(player.get("tn")))
                        or fixtures.get(club_name(names.get(str(player.get("tid", player.get("teamId")))))))
            if not upcoming:
                detail, _ = self.cached(
                    f"club:1:{pid}", 21600,
                    lambda: get_json_with_token(f"{BASE_URL}/competitions/1/players/{quote(pid, safe='')}",
                                                token, retry_rate_limits=False, timeout=3),
                    now, deadline, stale=True,
                )
                if isinstance(detail, dict):
                    upcoming = (fixtures.get(club_name(detail.get("tn")))
                                or fixtures.get(club_name(names.get(str(detail.get("tid", detail.get("teamId")))))))
            if upcoming:
                result[pid] = upcoming
        self.db.commit()
        return result

    def collect(self, token, current, squad, market, form, forecasts, active, now, *, fetch=True):
        # Competing reads are bounded separately from the transfer decisions.
        deadline = time.monotonic() + (10 if fetch else 0)

        def get(url):
            return get_json_with_token(url, token, retry_rate_limits=False, timeout=3)

        def get_history(own_name):
            feed = get(f"{self.base}/activitiesFeed?max=5000")["af"]
            return {"rows": trade_history(feed, own_name)[:100], "partial": len(feed) >= 5000}

        def get_owner():
            own = get(f"{BASE_URL}/user/settings")["u"]
            return {field: own.get(field) for field in ("i", "unm")}

        owner, _ = self.cached("owner", 21600, get_owner, now, deadline)
        owner = owner or {}
        own_name = owner.get("unm")
        history, history_at = (self.cached("trades", 600, lambda: get_history(own_name), now, deadline, stale=True)
                               if own_name else (None, None))

        bids = []
        bids_partial = False
        confirmed = set()
        inventory = []
        tracked = {pid: amount for kind, pid, amount in active if kind == "bid"}
        owned = {str(item["i"]) for item in squad}
        for item in market:
            pid = str(item["i"])
            offers = [] if pid in owned else offer_list(item)
            if pid not in owned and ((offers is None and (pid in tracked or item.get("ofc", 0)))
                                     or any(not (offer.get("i") or offer.get("id") or offer.get("oid"))
                                            for offer in offers or [])):
                detailed_offers, _ = self.cached(
                    f"offers:{pid}", 120,
                    lambda: offer_list(get(f"{self.base}/players/{quote(pid, safe='')}/transfers")),
                    now, deadline,
                )
                if detailed_offers is not None:
                    offers = detailed_offers
            if offers is None and item.get("ofc"):
                bids_partial = True
            for offer in offers or []:
                bidder = offer.get("u") or offer.get("uoid")
                is_own = (str(bidder) == str(owner["i"]) if bidder and owner.get("i") is not None
                          else bool(own_name) and offer.get("unm") == own_name)
                if not bidder and not offer.get("unm"):
                    bids_partial = True
                if is_own:
                    confirmed.add(pid)
                    offer_id = offer.get("i") or offer.get("id") or offer.get("oid")
                    bids.append({"id": pid, "player": player_name(item), "amount": euro_amount(offer.get("uop", offer.get("price"))),
                                 "expires": item.get("exs"), "source": "kickbase",
                                 "offer_id": str(offer_id) if offer_id else None})
            if pid in tracked and pid not in confirmed:
                bids.append({"id": pid, "player": player_name(item), "amount": tracked[pid],
                             "expires": item.get("exs"), "source": "journal"})

            value = euro_amount(item.get("mv"))
            inventory.append({
                "id": pid, "name": player_name(item), "market_value": value,
                "asking_price": euro_amount(item.get("prc", item.get("price"))),
                "expires": item.get("exs"), "forecast": None, "forecast_source": None,
            })
        for row in inventory:
            pid = row["id"]
            if row["name"] == pid or row["market_value"] is None:
                def get_details():
                    item = get(f"{BASE_URL}/competitions/{self.competition}/players/{quote(pid, safe='')}")
                    return {"name": player_name({"i": pid, **item}), "market_value": euro_amount(item.get("mv"))}

                details, _ = self.cached(f"player:{self.competition}:{pid}", 3600, get_details, now, deadline)
                if details:
                    if row["name"] == pid:
                        row["name"] = details["name"]
                    if row["market_value"] is None:
                        row["market_value"] = details["market_value"]
            value = row["market_value"]
            change, source = forecasts.get(pid, (None, None))
            if value is not None and change is not None:
                row["forecast"], row["forecast_source"] = max(0, value + change), source
            elif value:
                row["forecast"], row["forecast_source"] = value, "baseline"
        self.db.execute("DELETE FROM overview_cache WHERE scope = ? AND checked < ?",
                        (self.scope, now - 7 * 86400))
        self.db.commit()
        return {
            **squad_view(current, squad, form), "market": inventory, "bids": bids,
            "bids_identified": bool(own_name or owner.get("i") is not None), "bids_partial": bids_partial,
            "history": history, "history_at": history_at,
        }
