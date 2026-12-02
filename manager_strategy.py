"""Rank market candidates and only submit transfers that preserve squad coverage."""

from collections import Counter
from dataclasses import dataclass
from statistics import median
from urllib.parse import quote

FORMATIONS = ((3, 4, 3), (3, 5, 2), (4, 3, 3), (4, 4, 2), (4, 5, 1),
              (5, 2, 3), (5, 3, 2), (5, 4, 1))
BID_WEIGHTS = {"recent_form": 40, "playing_time": 30, "market_forecast": 15,
               "squad_upgrade": 10, "price": 5}
BID_SETTLEMENT_BUFFER = 45 * 60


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


def lineup_options(squad, playing_time=None, form=None):
    playing_time = playing_time or {}
    form = form or {}

    def weighted_points(player):
        pid = str(player["i"])
        percentage, _ = playing_time.get(pid, (None, 0))
        average, _ = form.get(pid, (player.get("ap") or 0, 0))
        return average if percentage is None else average * percentage / 100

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


def market_candidates(market, owned, available, max_bid):
    for player in market:
        if str(player["i"]) in owned or player.get("st") != 0 or player.get("pos") not in range(1, 5):
            continue
        value, price, expiry = player.get("mv"), player.get("prc", player.get("price")), player.get("exs")
        if all(type(field) is int and field > 0 for field in (value, price, expiry)):
            if expiry >= 90 and max(value, price) <= min(available, max_bid):
                yield player


def bid_options(market, squad, selectable, options, form, playing_time, forecasts, available, max_bid, target):
    owned = {str(player["i"]) for player in squad}
    roles = Counter(player.get("pos") for player in selectable if player.get("st") == 0)
    starter_score = options[0][1] if options else None
    if len(squad) >= target + 2 or (len(squad) >= target + 1 and options):
        return []

    bids = []
    for player in market_candidates(market, owned, available, max_bid):
        pid = str(player["i"])
        value, price = player["mv"], player.get("prc", player.get("price"))
        amount = max(value, price)
        forecast, source = forecasts.get(pid, (None, None))
        relative = forecast / value if forecast is not None else None
        recent, games = form.get(pid, (player.get("ap") or 0, 0))
        playing_pct, playing_games = playing_time.get(pid, (None, 0))
        trial = lineup_options([*selectable, player], playing_time, form)
        gain = trial[0][1] - starter_score if trial and starter_score is not None else 0
        completes = bool(trial and not options)
        coverage = roles[player["pos"]] < (1, 3, 3, 1)[player["pos"] - 1]
        emergency = completes or (not options and coverage)
        margin = value + forecast - amount if forecast is not None else None
        trading = (source == "advisor" and margin is not None
                   and margin >= max(75_000, amount * .02))
        if not emergency and not trading and (recent <= 0 or gain < 5 and not (len(squad) < target and coverage)):
            continue
        if not emergency and relative is not None and relative <= -0.02 and gain < 20:
            continue
        # A small overpay needs an actual upgrade and a positive Advisor forecast.
        premium = min(max(forecast or 0, 0), value * 0.05) if gain >= 10 and source == "advisor" else 0
        if amount > value + premium and not trading:
            continue
        factors = {
            "recent_form": clamp(recent / 200),
            "playing_time": playing_pct / 100 if playing_pct is not None else .5,
            "market_forecast": .5 if relative is None else clamp(.5 + relative * 10),
            "squad_upgrade": 1 if emergency else clamp(gain / 40),
            "price": clamp(1 - max(0, (amount - value) / value) * 10),
        }
        total = round(sum(BID_WEIGHTS[key] * factor for key, factor in factors.items()), 1)
        if not emergency and not trading and total < 45:
            continue
        metrics = {
            "score": total, "emergency": emergency, "position": player["pos"], "price": amount,
            "market_value": value, "last5_points": recent if games else None, "point_games": games,
            "fallback_average": (player.get("ap") or 0) if not games else None, "playing_time_pct": playing_pct,
            "playing_time_games": playing_games, "forecast_change": forecast, "forecast_source": source,
            "lineup_gain": round(gain, 1), "market_trade": trading,
            "projected_value_above_bid": margin, "components": {key: round(factor * BID_WEIGHTS[key], 1)
                                                         for key, factor in factors.items()},
        }
        reason = "Schließt eine Lücke in der Startelf" if emergency else f"Startelf {gain:+.1f} gewichtete Punkte"
        if trading and not emergency and gain < 5:
            reason = f"Marktwert-Trade mit {margin:+,} € prognostiziertem Abstand zum Gebot".replace(",", ".")
        action = Action("bid", pid, f"market/{quote(pid, safe='')}/offers", {"price": amount}, amount,
                        player["exs"] + BID_SETTLEMENT_BUFFER)
        bids.append(Transfer(action, metrics, reason))
    return sorted(bids, key=lambda option: (option.metrics["emergency"], option.metrics["lineup_gain"] >= 5,
                                            option.metrics["market_trade"],
                                            option.metrics["score"], -option.action.amount), reverse=True)


def sales_options(market, squad, selectable, options, form, playing_time, forecasts, target, injury_days, sale_offers):
    listings = {str(player["i"]): player for player in market}
    owned = {str(player["i"]): player for player in squad}
    pending_ids = listings.keys() & owned.keys()
    squad_without_listings = [player for pid, player in owned.items() if pid not in pending_ids]
    protected = set(options[0][0]["players"]) if options else set()
    typical_points = median([form.get(pid, (player.get("ap") or 0, 0))[0]
                             for pid, player in owned.items()] or [0])
    sales = []
    for pid, player in owned.items():
        value = player.get("mv")
        status = player.get("st")
        if pid in protected or type(value) is not int or value <= 0 or type(status) is not int or status < 0 or status & ~511:
            continue
        other = [p for p in squad_without_listings if str(p["i"]) != pid]
        if len(other) < 11 or not any(p.get("pos") == player.get("pos") for p in other):
            continue
        available_after = [p for p in selectable if str(p["i"]) != pid]
        if options and not lineup_options(available_after, playing_time, form):
            continue
        if not options and status == 0 and pid not in pending_ids:
            continue

        recent, games = form.get(pid, (player.get("ap") or 0, 0))
        playing_pct, playing_games = playing_time.get(pid, (None, 0))
        forecast, source = forecasts.get(pid, (None, None))
        decline = (forecast / value) if forecast is not None else 0
        injury = bool(status & (1 | 4)) and not bool(status & ~(1 | 2 | 4))
        long_absence = bool(status & (64 | 128)) or (injury and injury_days.get(pid, 0) >= 7)
        low_use = playing_pct is not None and playing_pct < 50 and playing_games >= 3
        weak = (games >= 3 and recent < typical_points) or low_use
        sportingly_expendable = (status == 0 or injury or long_absence)
        serious_decline = decline <= (-.02 if source == "advisor" else -.03)
        if long_absence:
            reason, priority = "Längerer Ausfall oder aktuell ohne Team", 3
        elif serious_decline and sportingly_expendable and (weak or injury):
            reason, priority = "Deutlich negativer Marktwerttrend und geringer Kadernutzen", 2
        elif weak and status == 0 and (
            len(squad_without_listings) > target
            or (len(squad_without_listings) == target and forecast is not None and forecast <= 0)
        ):
            reason, priority = "Schwache Reserve verkauft, um Geld und einen Kaderplatz freizumachen", 1
        else:
            continue

        sale_floor = max(1, round(value * .97), value + round(forecast)) if source == "advisor" and serious_decline else value
        metrics = {
            "priority": priority, "position": player.get("pos"), "status": status, "injury_days": injury_days.get(pid),
            "market_value": value, "minimum_price": sale_floor, "last5_points": recent if games else None,
            "point_games": games, "playing_time_pct": playing_pct, "forecast_change": forecast,
            "forecast_source": source,
        }
        if pid in pending_ids:
            offers = sale_offers.get(pid, [])
            priced = [(offer.get("uop", offer.get("price")), offer.get("i", offer.get("id")))
                      for offer in offers if isinstance(offer, dict)]
            valid = [(price, oid) for price, oid in priced if type(price) is int and price >= sale_floor and oid]
            if not valid:
                continue
            price, offer_id = max(valid, key=lambda item: item[0])
            route = f"market/{quote(pid, safe='')}/offers/{quote(str(offer_id), safe='')}/accept"
            action = Action("accept", pid, route, None, price, hold_seconds=3 * 86400)
        else:
            action = Action("list", pid, "market", {"pi": pid, "prc": sale_floor}, sale_floor,
                            hold_seconds=3 * 86400)
        sales.append(Transfer(action, metrics, reason))
    return sorted(sales, key=lambda option: (option.metrics["priority"], option.action.kind == "accept",
                                             -(option.metrics["forecast_change"] or 0) / option.metrics["market_value"],
                                             option.action.amount), reverse=True)
