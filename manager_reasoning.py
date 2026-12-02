"""Ask Gemini to choose among actions that the manager has already checked."""

import json

import requests

MODEL = "gemini-3.1-flash-lite"
DAILY_REQUEST_LIMIT = 16


def choose(api_key, context):
    response = requests.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent",
        headers={"x-goog-api-key": api_key},
        json={
            "systemInstruction": {"parts": [{"text": (
                "Du betreust ein Fantasy-Fußballteam. Wähle ausschließlich aus den "
                "nummerierten Optionen. Maximiere erwartete Punkte, berücksichtige "
                "Positionsbedarf, Budget und Preis-Leistung. Die Formation mit den "
                "meisten nach Einsatzzeit gewichteten Punkten ist normalerweise sinnvoll. "
                "Wähle -1 für kein Gebot oder, wenn keine Formation verfügbar ist, "
                "für keine Aufstellung. Entscheide, ob die vorgeschlagene Verkaufsaktion "
                "sinnvoll ist. Begründe die Entscheidung in einem kurzen deutschen Satz."
            )}]},
            "contents": [{"parts": [{"text": json.dumps(context, ensure_ascii=False)}]}],
            "generationConfig": {
                "thinkingConfig": {"thinkingLevel": "LOW"},
                "maxOutputTokens": 1024,
                "responseMimeType": "application/json",
                "responseJsonSchema": {
                    "type": "object",
                    "properties": {
                        "formation": {"type": "integer"},
                        "bid": {"type": "integer"},
                        "sell": {"type": "boolean"},
                        "reason": {"type": "string"},
                    },
                    "required": ["formation", "bid", "sell", "reason"],
                },
            },
        },
        timeout=(5, 25),
        allow_redirects=False,
    )
    if response.status_code != 200:
        raise ValueError(f"Gemini HTTP {response.status_code}")
    candidate = response.json()["candidates"][0]
    if candidate["finishReason"] != "STOP":
        raise ValueError("Gemini-Antwort unvollständig")
    parts = candidate["content"]["parts"]
    decision = json.loads("".join(part["text"] for part in parts if not part.get("thought")))
    formation, bid, sell, reason = (decision[field] for field in ("formation", "bid", "sell", "reason"))
    formations = context["formations"]
    if (type(formation) is not int
            or (not 0 <= formation < len(formations) if formations else formation != -1)
            or type(bid) is not int or not -1 <= bid < len(context["bids"])
            or type(sell) is not bool or not isinstance(reason, str) or not reason.strip()):
        raise ValueError("Gemini hat eine ungültige Aktion gewählt")
    return formation, bid, sell, " ".join(reason.split())[:300]
