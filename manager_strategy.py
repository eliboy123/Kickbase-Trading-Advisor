"""Rank points and market-value transfers for the Kickbase manager."""

from dataclasses import dataclass
from statistics import median
from urllib.parse import quote

FORMATIONS = ((3, 4, 3), (3, 5, 2), (4, 3, 3), (4, 4, 2), (4, 5, 1),
              (5, 2, 3), (5, 3, 2), (5, 4, 1))
POINTS_WEIGHTS = {"recent_form": 45, "matchups": 25, "playing_time": 20, "squad_upgrade": 10}
TRADE_WEIGHTS = {"relative_profit": 65, "absolute_profit": 35}
BID_SETTLEMENT_BUFFER = 45 * 60
RECOVERY_WINDOW_SECONDS = 24 * 60 * 60


@dataclass(frozen=True)
class Action:
    kind: str
    key: str
    path: str
    body: dict | None
    amount: int = 0
    hold_seconds: int = 0


@dataclass(frozen=True)
class Transfer:
    action: Action
    metrics: dict
    reason: str


def clamp(value):
    return min(1, max(0, value))


def lineup_options(squad, playing_time=None, form=None, matchups=None):
    playing_time = playing_time or {}
    form = form or {}
    matchups = matchups or {}

    def weighted_points(player):
        pid = str(player["i"])
        percentage, _ = playing_time.get(pid, (None, 0))
        fallback = player.get("ap")
        average, _ = form.get(pid, (fallback if type(fallback) in (int, float) else 0, 0))
        expected = average if percentage is None else average * percentage / 100
        fixtures = matchups.get(pid)
        if fixtures:
            expected += abs(expected) * .2 * (fixtures[0]["ease"] - .5)
        return expected

    by_position = {position: [] for position in range(1, 5)}
    for player in squad:
        if player.get("st") == 0 and player.get("pos") in by_position:
            by_position[player["pos"]].append(player)
    for players in by_position.values():
        players.sort(key=lambda player: (weighted_points(player), player.get("mv") or 0), reverse=True)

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


def squad_value(squad):
    return sum(player["mv"] for player in squad if type(player.get("mv")) is int and player["mv"] > 0)


def trading_credit_limit(value):
    return value * 33 // 100


def trading_credit(value, kickoff, now):
    if kickoff is None or kickoff - now <= RECOVERY_WINDOW_SECONDS:
        return 0
    return trading_credit_limit(value)


def lineup_slots(squad):
    counts = [sum(player.get("st") == 0 and player.get("pos") == position for player in squad)
              for position in range(1, 5)]
    return max(sum(min(have, need) for have, need in zip(counts, (1, *formation)))
               for formation in FORMATIONS)


def market_candidates(market, owned, pending_ids, available):
    for player in market:
        pid = str(player["i"])
        if pid in owned or pid in pending_ids or player.get("st") != 0 or player.get("pos") not in range(1, 5):
            continue
        value, price, expiry = player.get("mv"), player.get("prc", player.get("price")), player.get("exs")
        if all(type(field) is int and field > 0 for field in (value, price, expiry)):
            if available is None or max(value, price) <= available:
                yield player


def overpay_band(value):
    """Return the default limits in hundredths of a percentage point."""
    if value < 5_000_000:
        return 100, 300
    if value < 12_500_000:
        return 300, 900
    if value < 28_000_000:
        return 300, 750
    return 200, 750


def bid_price(value, asking_price, roll, priority, limit):
    low, high = overpay_band(value)
    if priority == "top":
        high += 550
    bps = low + int(roll * (high - low + 1))
    minimum = max(value, asking_price)
    if limit < minimum:
        return None
    return min(limit, max(minimum, (value * (10_000 + bps) + 9999) // 10_000))


def overpay_percentage(amount, value):
    return round(100 * (amount - value) / value, 2)


def sporting_rating(player, selectable, form, playing_time, matchups, options, slots):
    pid = str(player["i"])
    average = player.get("ap")
    fallback = average if type(average) in (int, float) else None
    recent, games = form.get(pid, (fallback, 0))
    has_form = recent is not None
    recent = recent if has_form else 0
    minutes, minute_games = playing_time.get(pid, (None, 0))
    fixtures = matchups.get(pid, [])
    difficulty = (sum(match["ease"] for match in fixtures) + .5 * (2 - len(fixtures))) / 2
    extended = selectable if any(str(p["i"]) == pid for p in selectable) else [*selectable, player]
    trial = lineup_options(extended, playing_time, form)
    gain = trial[0][1] - options[0][1] if trial and options else 0
    adds_slot = slots < 11 and lineup_slots(extended) > slots
    position_scores = [form.get(str(p["i"]), (p.get("ap") or 0, 0))[0]
                       for p in selectable if p.get("st") == 0 and p.get("pos") == player.get("pos")]
    depth = bool(games and recent >= max(100, median(position_scores) + 10 if position_scores else 0))
    components = {
        "recent_form": clamp(recent / 200),
        "matchups": difficulty,
        "playing_time": minutes / 100 if minutes is not None else .5,
        "squad_upgrade": 1 if adds_slot else clamp(gain / 40),
    }
    points = round(sum(POINTS_WEIGHTS[key] * factor for key, factor in components.items()), 1)
    return {
        "points_score": points, "form_available": has_form, "adds_depth": depth, "fills_lineup_slot": adds_slot,
        "fixtures": fixtures, "position": player.get("pos"),
        "last5_points": recent if games else None, "point_games": games,
        "fallback_average": fallback if not games else None, "playing_time_pct": minutes,
        "playing_time_games": minute_games, "lineup_gain": gain,
        "components": {key: round(factor * POINTS_WEIGHTS[key], 1) for key, factor in components.items()},
    }


def trading_score(price, margin):
    return round(65 * clamp(margin / price / .10) + 35 * clamp(margin / 500_000), 1)


def market_ratings(market, selectable, form, playing_time, forecasts, matchups):
    options = lineup_options(selectable, playing_time, form)
    slots = lineup_slots(selectable)
    ratings = {}
    for player in market:
        pid = str(player["i"])
        rating = sporting_rating(player, selectable, form, playing_time, matchups, options, slots)
        value, ask = player.get("mv"), player.get("prc", player.get("price"))
        forecast, _ = forecasts.get(pid, (None, None))
        score = None
        if forecast is not None and all(type(amount) is int and amount > 0 for amount in (value, ask)):
            price = max(value, ask)
            score = trading_score(price, value + forecast - price)
        ratings[pid] = {
            "points_score": rating["points_score"] if rating["form_available"] else None,
            "trade_score": score, "fixtures": rating["fixtures"],
        }
    return ratings


def bid_options(market, selectable, form, playing_time, forecasts, matchups, rolls, available,
                seconds_to_checkpoint=None, *, cash=None, credit_until=None, priority_id=None):
    cash = available if cash is None else min(available, cash)
    options = lineup_options(selectable, playing_time, form)
    slots = lineup_slots(selectable)
    bids = []
    for player in market:
        pid = str(player["i"])
        preferred = pid == priority_id
        value = player["mv"]
        ask = player.get("prc", player.get("price"))
        forecast, source = forecasts.get(pid, (None, None))
        rating = sporting_rating(player, selectable, form, playing_time, matchups, options, slots)
        points = rating["points_score"]
        adds_slot = rating["fills_lineup_slot"]
        gain = rating["lineup_gain"]
        recent = rating["last5_points"]
        games = rating["point_games"]
        fixtures = rating["fixtures"]
        depth = rating["adds_depth"]
        points_score = points if preferred or adds_slot or gain >= 5 or (depth and points >= 60) else None
        top = (points_score is not None and points >= 75 and games >= 3 and recent >= 130
               and len(fixtures) >= 2 and all(match["ease"] >= .65 for match in fixtures))
        sport_priority = "top" if top or preferred else "high"
        sport_price = bid_price(value, ask, rolls[pid], sport_priority, cash) if points_score is not None else None
        trade, trade_price = None, None
        if source == "advisor" and forecast is not None and forecast > 0:
            expected_value = value + forecast
            trade_budget = cash if credit_until is not None and player["exs"] > credit_until else available
            limit = min(trade_budget, int(expected_value - 50_000), int(expected_value * 100 // 102))
            trade_price = bid_price(value, ask, rolls[pid], "mid", limit)
            if trade_price is not None:
                margin = expected_value - trade_price
                trade = trading_score(trade_price, margin)
        if sport_price is None and trade_price is None:
            continue
        if sport_price is not None and (preferred or adds_slot or top or trade is None or points_score >= trade):
            kind, priority, amount, score = "points", sport_priority, sport_price, points_score
        else:
            kind, priority, amount, score = "trade", "mid", trade_price, trade
        margin = value + forecast - amount if forecast is not None else None
        reason = ("Transferpriorität aus dem Chat" if preferred else
                  "Füllt einen fehlenden Platz in der Startelf" if adds_slot else
                  f"Sportliche Verstärkung mit {points:.1f}/100 Punkten" if kind == "points" else
                  f"Marktwert-Trade mit {margin:+,} € prognostiziertem Abstand zum Gebot".replace(",", "."))
        metrics = {
            **rating, "score": score, "purchase_type": kind, "priority": priority, "trade_score": trade,
            "user_priority": preferred,
            "requires_cash": kind != "trade" or credit_until is not None and player["exs"] > credit_until,
            "overpay_pct": overpay_percentage(amount, value),
            "expires_in": player["exs"], "price": amount, "market_value": value,
            "forecast_change": forecast, "forecast_source": source, "projected_value_above_bid": margin,
        }
        action = Action("bid", pid, f"market/{quote(pid, safe='')}/offers", {"price": amount}, amount,
                        player["exs"] + BID_SETTLEMENT_BUFFER)
        bids.append(Transfer(action, metrics, reason))
    return sorted(bids, key=lambda bid: (
        bid.metrics["fills_lineup_slot"] and seconds_to_checkpoint is not None
        and bid.metrics["expires_in"] <= seconds_to_checkpoint,
        bid.metrics["user_priority"],
        bid.metrics["fills_lineup_slot"],
        bid.metrics["priority"] == "top", bid.metrics["priority"] == "high",
        bid.metrics["score"], -bid.action.amount,
    ), reverse=True)


def sales_options(squad, selectable, playing_time, form, forecasts, protected, debt, matchups=None):
    slots = lineup_slots(selectable)
    projected_elf = lineup_options(selectable, playing_time, form, matchups)
    protected_ids = set(projected_elf[0][0]["players"]) if projected_elf else set()
    sales = []
    for player in squad:
        pid = str(player["i"])
        value, status = player.get("mv"), player.get("st")
        if type(value) is not int or value <= 0:
            continue
        removal = [p for p in selectable if str(p["i"]) != pid]
        if protected and lineup_slots(removal) < slots:
            continue
        forecast, source = forecasts.get(pid, (None, None))
        injured = type(status) is int and status >= 0 and bool(status & (1 | 4 | 64 | 128))
        declining = forecast is not None and forecast <= -max(25_000, value * (.02 if source == "advisor" else .03))
        if not (injured or declining or debt):
            continue
        action = Action("sell", pid, f"market/{quote(pid, safe='')}/sell", None, value, hold_seconds=3 * 86400)
        reason = "Verletzt, in Reha oder ohne Team" if injured else (
            "Deutlich fallende Marktwertprognose" if declining else "Konto für den Spieltag ins Plus bringen")
        metrics = {"status": status, "injured": injured, "forecast_change": forecast, "forecast_source": source,
                   "market_value": value, "lineup_player": pid in protected_ids}
        sales.append(Transfer(action, metrics, reason))
    return sorted(sales, key=lambda sale: (
        not sale.metrics["lineup_player"] if debt else False,
        sale.action.amount >= debt if debt else False,
        sale.metrics["injured"],
        not sale.metrics["lineup_player"], -(sale.metrics["forecast_change"] or 0) / sale.metrics["market_value"],
        sale.action.amount), reverse=True)
