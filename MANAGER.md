# Kickbase-Manager auf TrueNAS SCALE

Der Manager arbeitet für den konfigurierten Kickbase-Account und eine feste Liga-ID. Der erste Lauf startet sofort, danach startet alle 45 Minuten ein neuer Durchlauf. Der Container speichert Entscheidungen und laufende Gebote in SQLite unter `/data/manager.sqlite3`.

## Installation

1. Lege den Repository-Ordner auf einem TrueNAS-Dataset ab, zum Beispiel unter `/mnt/tank/apps/kickbase-manager`.
2. Kopiere `.env.manager.example` nach `.env` und beschränke die Dateirechte auf deinen Admin-Account. Trage dort E-Mail und Passwort des Manager-Accounts sowie seine Liga-ID ein. Die interne Liga-ID steht im Feld `i` der Liga-Auswahl `/v4/leagues/selection`. Der Account muss der Liga bereits beigetreten sein.
3. Verwende in **Apps → Discover Apps → Install via YAML** einen App-Namen wie `kickbase-manager` und die folgende Konfiguration. Ersetze den Pfad durch den absoluten Pfad zu deinem Repository.

   ```yaml
   include:
     - /mnt/tank/apps/kickbase-manager/compose.manager.yaml
   ```

   Mit Docker Compose im Repository-Ordner kannst du dieselbe App auch über `docker compose -f compose.manager.yaml up -d --build` starten. Einmaliger Testlauf über `docker compose -f compose.manager.yaml run --rm kickbase --once`, solange kein Dauerlauf dasselbe Datenvolume verwendet.

4. Prüfe im App-Log einen vollständigen Durchlauf im voreingestellten Modus `dry-run`. Darin liest der Manager aus Kickbase und protokolliert die geplanten Aktionen. Stelle anschließend in `.env` auf `KICK_MODE=live` und lasse die App mit der aktualisierten Konfiguration neu erstellen. Verwende nur eine Instanz für den Account.

## Spielstrategie

- Gebote werden nach Positionsbedarf und durchschnittlichen Punkten pro Million bewertet. Der Manager hält höchstens ein eigenes ausstehendes Gebot und zieht dafür eine Budgetreserve ab. Die Standards sind 1 Mio. € Reserve, 5 Mio. € pro Gebot und eine Kadergröße von 15. Diese Werte sind in `.env` einstellbar.
- Die Startelf entsteht aus verfügbaren Kaderspielern, die aktuell nicht zum Verkauf stehen. Der Manager vergleicht gängige Formationen nach dem bisherigen Punkteschnitt und setzt nur vollständige Startelfen.
- Bei Kaderüberschuss stellt der Manager einen Ersatzspieler auf den Markt. Wenn die Marktantwort eindeutig zuordenbare Angebote mit ID und Preis enthält, akzeptiert er Angebote ab Marktwert für ungeschützte Spieler. Die tatsächlich ausgelieferten Felder können je nach API-Antwort abweichen. Fehlende Angebotsdaten lassen den Spieler auf der Liste stehen.
- Optional kann der bestehende Advisor seine Prognose über `KICK_FORECAST_FILE` als `forecast.csv` im Datenvolume bereitstellen. Laufzeit des Advisors und Speicherverbrauch hängen von Historienabruf und Training ab. Der Manager läuft ohne Prognosedatei mit den aktuellen Markt- und Punktedaten.
- Nach einem nicht eindeutig bestätigten Schreibaufruf hält das Journal das Gebot oder die Aktion für die jeweilige Sperrzeit zurück. Prüfe dann den tatsächlichen Stand in Kickbase. Die App verwendet die in der [Community-Dokumentation](https://kevinskyba.github.io/kickbase-api-doc/) beschriebenen API-Aufrufe.

[TrueNAS-Dokumentation für Custom Apps](https://www.truenas.com/docs/scale/apps/installcustomappscreens/)
