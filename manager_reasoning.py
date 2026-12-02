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
                "nummerierten, bereits geprüften Optionen. Die Gebote sind nach Gesamtbewertung sortiert; "
                "die Gewichte und Beiträge stehen im Kontext. Traden ist auch Kapitalaufbau: Ein voller Kader "
                "oder eine gute Formation sind allein kein Grund, geprüfte Marktwert-Trades abzulehnen. "
                "Bei market_trade prüfe projected_value_above_bid als erwarteten Abstand, keinen sicheren Gewinn. "
                "Nutze gute Verkaufskandidaten zur Rotation. Bei -1 nenne ein konkretes Hindernis. "
                "Bevorzuge eine vollständige Elf und danach "
                "höheren Punktgewinn in der Startelf. Niedrige Preise sind nur ein kleiner Zusatzvorteil. "
                "Unbekannte Werte sind keine schlechten Beobachtungen. Bevorzuge bei Verkäufen länger "
                "ausfallende Spieler, schwache Bankspieler mit sinkendem Marktwert und gute Angebote für "
                "solche Spieler. Vermeide Verkäufe ohne sachliches Signal. Zähle erwartete Erlöse erst nach "
                "dem Verkauf zum Budget. Wähle -1 für kein Gebot, keinen Verkauf oder bei fehlenden "
                "Formationen. Begründe die Wahl in einem kurzen deutschen Satz."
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
                        "sale": {"type": "integer"},
                        "reason": {"type": "string"},
                    },
                    "required": ["formation", "bid", "sale", "reason"],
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
    formation, bid, sale, reason = (decision[field] for field in ("formation", "bid", "sale", "reason"))
    formations = context["formations"]
    if (type(formation) is not int
            or (not 0 <= formation < len(formations) if formations else formation != -1)
            or type(bid) is not int or not -1 <= bid < len(context["bids"])
            or type(sale) is not int or not -1 <= sale < len(context["sales"])
            or not isinstance(reason, str) or not reason.strip()):
        raise ValueError("Gemini hat eine ungültige Aktion gewählt")
    return formation, bid, sale, " ".join(reason.split())[:300]
