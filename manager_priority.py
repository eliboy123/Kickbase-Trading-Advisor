"""Authenticated transfer priorities stored per manager account and league."""

import re
import unicodedata


def read_priority(db, account, league):
    row = db.execute("""
        SELECT player, name FROM transfer_priority WHERE account = ? AND league = ?
    """, (account, league)).fetchone()
    return {"id": row[0], "name": row[1]} if row else None


def normalize(text):
    return "".join(char for char in unicodedata.normalize("NFKD", text.casefold())
                   if not unicodedata.combining(char))


def priority_command(text, market):
    """Recognize explicit commands and resolve a unique player from the latest market."""
    command = normalize(text).strip().rstrip(".!")
    if command in {"prioritat loschen", "transferprioritat loschen", "/prioritat aus"}:
        return "clear", None
    explicit = re.fullmatch(r"(?:transfer)?prioritat\s*:\s*(.+)|/prioritat\s+(.+)", command)
    imperative = re.match(r"^(?:bitte\s+)?(?:biete\b|priorisiere\b|sorge dafur\b.*\b(?:bietest|bietet|prioritat)\b|"
                          r"(?:setze|mach(?:e)?)\b.*\b(?:prioritat|nummer\s+1)\b)", command)
    if not explicit and (not imperative or command.endswith("?")
                         or re.search(r"\b(?:nicht|kein(?:e|en)?)\b", command)):
        return None, None
    if not explicit and re.search(r"\d|\b(?:wenn|falls|sofern|nur|bis|oder|hochstens|maximal|verkauf\w*)\b",
                                  re.sub(r"\bnummer\s+1\b", "", command)):
        return "unsupported", None
    target = next(value for value in explicit.groups() if value) if explicit else command
    matches = {}
    for player in market:
        pid = str(player["id"])
        name = normalize(player["name"]).strip()
        if not name:
            continue
        aliases = {name, name.split()[-1]}
        if (target in {*aliases, pid} if explicit else
                any(re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", target) for alias in aliases)):
            matches[pid] = player
    if len(matches) == 1:
        return "set", next(iter(matches.values()))
    return "ambiguous" if matches else "missing", None
