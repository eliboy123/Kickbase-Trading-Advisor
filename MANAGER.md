# Kickbase-Manager auf TrueNAS SCALE

Der Manager arbeitet für den konfigurierten Kickbase-Account und eine feste Liga-ID. Der erste Lauf startet sofort, danach läuft der Manager rund um die Uhr alle 10 Minuten. Der Container speichert Entscheidungen und laufende Gebote in SQLite unter `/data/manager.sqlite3`.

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

- Gebote werden nach letzter Form, Einsatzzeit, Marktwertprognose, Startelfgewinn und Angebotspreis bewertet. Der Manager hält höchstens ein eigenes ausstehendes Gebot und zieht dafür eine Budgetreserve ab. Die Standards sind 1 Mio. € Reserve, 5 Mio. € pro Gebot und eine Kadergröße von 15. Diese Werte sind in `.env` einstellbar.
- Die Startelf entsteht aus verfügbaren Kaderspielern, die aktuell nicht zum Verkauf stehen. Der Manager vergleicht gängige Formationen nach dem bisherigen Punkteschnitt und setzt nur vollständige Startelfen.
- Verkäufe können auch am Kaderziel stattfinden. Der Manager prüft bestätigte länger ausfallende Spieler, schwache Bankspieler mit sinkendem Marktwert und schwache Reserven bei Kaderüberschuss. Die nutzbare Aufstellung und ein Mindestkader von elf Spielern bleiben abgesichert. Ein eindeutig zuordenbares Angebot kann ab dem festgelegten Mindestpreis angenommen werden.
- Der Manager aktualisiert die Marktwertprognose standardmäßig einmal am Tag im Hintergrund mit der Random-Forest-Pipeline des Advisors. Der Job verwendet zwei Abruf-Threads und einen Kern für das Training. Bis eine gültige Prognose vorliegt, nutzt er verfügbare einfache Marktwert-Trends. Mit `KICK_ADVISOR_FORECAST=0` kannst du den Hintergrundjob abschalten und weiterhin eine aktuelle `forecast.csv` im Datenvolume bereitstellen.
- Nach einem nicht eindeutig bestätigten Schreibaufruf hält das Journal das Gebot oder die Aktion für die jeweilige Sperrzeit zurück. Prüfe dann den tatsächlichen Stand in Kickbase. Die App verwendet die in der [Community-Dokumentation](https://kevinskyba.github.io/kickbase-api-doc/) beschriebenen API-Aufrufe.

[TrueNAS-Dokumentation für Custom Apps](https://www.truenas.com/docs/scale/apps/installcustomappscreens/)

## Dashboard im Heimnetz

Das Dashboard zeigt die geplante Elf, den letzten Markt- und Kaderstand, die Entscheidungsquelle und das Aktionsjournal. Es aktualisiert die Ansicht alle 15 Sekunden. Die Kickbase- und Gemini-Zugangsdaten bleiben im Container.

Setze in der `.env` die lokale IP des TrueNAS bei `KICK_UI_BIND` ein, zum Beispiel `KICK_UI_BIND=192.168.178.20`. Der Standard `127.0.0.1` ist nur vom NAS aus erreichbar. Nach dem Neubau und Start der App öffnest du `http://<TrueNAS-LAN-IP>:8787`. Wenn Port 8787 belegt ist, wähle einen freien Port über `KICK_UI_PORT`. Verwende die Oberfläche im privaten Netz. Sie hat keine eigene Anmeldung für öffentlichen Zugriff.

Wenn die App schon installiert ist, aktualisiere den Branch mit `sudo git pull --ff-only` im Verzeichnis `/mnt/Elias/App-Storage/KickbaseManager/code`. Baue anschließend das lokale Image mit `sudo docker compose -f compose.manager.yaml build` im Checkout und speichere die App-Konfiguration in TrueNAS erneut, damit die App die neue Version und die Port-Einstellung übernimmt. Das SQLite-Volume bleibt dabei bestehen. Bei einer per Shell verwalteten Installation kannst du `sudo docker compose -f compose.manager.yaml up -d --build` im Checkout ausführen.

## Gemini für jeden zweiten Durchlauf

Hinterlege einen Schlüssel eines Gemini-API-Projekts ohne aktivierte Abrechnung als `KICK_GEMINI_API_KEY` in der lokalen `.env`. Der Manager nutzt Gemini 3.1 Flash-Lite. Free-Tier-Verfügbarkeit und Projektlimits können sich ändern und sind in Google AI Studio einsehbar. Das Manager-Journal begrenzt die Anfragen zusätzlich auf 16 innerhalb von 24 Stunden. Aktiviere keine Abrechnung, wenn ausschließlich kostenlose Nutzung gewünscht ist.

Beim ersten und dann jedem zweiten automatischen Durchlauf entscheiden die Spielregeln. Dazwischen kann Gemini aus den geprüften Aufstellungen und Geboten wählen und die vorgeschlagene Verkaufsaktion bestätigen oder auslassen. Preis- und Kadergrenzen gelten weiterhin. Die Anfrage enthält nur die für diese Auswahl nötigen Spielwerte und nummerierten Optionen. Bei fehlendem Schlüssel, Limit, Zeitüberschreitung oder ungültiger Antwort laufen die Spielregeln weiter. Der Takt zählt im SQLite-Journal über Neustarts hinweg für dieselbe Liga und denselben Account.

[Gemini API-Preise und Free Tier](https://ai.google.dev/gemini-api/docs/pricing) · [API-Schlüssel verwalten](https://aistudio.google.com/apikey)

### Durchlauf per Knopf

Setze `KICK_UI_CONTROL_TOKEN` in der lokalen `.env` auf einen eigenen zufälligen Zugriffscode. Einen solchen Code erzeugt `openssl rand -hex 16`. Nach erneuter Bereitstellung erscheint **Durchlauf starten**. Gib den Zugriffscode im Dialog ein und bestätige den Start. Verwende die private Dashboard-Verbindung.

Der manuelle Durchlauf verwendet den aktuellen Test- oder Live-Modus und entscheidet nach den Spielregeln. Der nächste automatische Termin und der Wechsel zwischen Gemini und Spielregeln bleiben davon unabhängig. Ein weiterer Start ist erst möglich, wenn kein Durchlauf aussteht oder läuft.

## Gemini-Chat im Dashboard

Der Chat wird verfügbar, sobald `KICK_GEMINI_API_KEY` und `KICK_UI_CONTROL_TOKEN` gesetzt sind. Gib im Abschnitt **Gemini-Chat** denselben Dashboard-Zugriffscode wie für den manuellen Start ein. Du kannst zum Beispiel nach auffälligen Marktwertprognosen oder Gründen für eine Transferentscheidung fragen.

Mit jeder Frage erhält Gemini den letzten gespeicherten Stand deiner Liga, die jüngsten Läufe und Spielaktionen sowie bis zu drei vorherige Frage-Antwort-Paare. Der Chat hat ausschließlich lesenden Zugriff auf die Ligadaten. Das Gespräch bleibt im Browser-Tab und wird beim Neuladen geleert. Der Manager erlaubt bis zu acht Chat-Anfragen innerhalb von 24 Stunden, zusätzlich zu den 16 Anfragen für automatische Entscheidungen. Beide nutzen das API-Kontingent desselben Gemini-Projekts.

### Einsatzzeit-Schätzung für die Aufstellung

Für verfügbare Kaderspieler nutzt der Manager die Leistungsdaten des Kickbase-Wettbewerbs. Der Anteil der letzten bis zu fünf erfassten Spieltage mit mindestens 60 Minuten gewichtet den bisherigen Punkteschnitt. Der aktuelle Spieltag und ungültige Minutenangaben bleiben außen vor. Fehlt die Historie, gilt der bisherige Punkteschnitt. Das Dashboard zeigt verfügbare Prozentwerte neben den geplanten Spielern. Gemini erhält dieselbe Schätzung und den gewichteten Wert für seine Formationsauswahl.

Die Daten der Kandidaten werden pro Spieler und Tag im SQLite-Volume zwischengespeichert. Standard ist die Bundesliga (`KICK_COMPETITION_ID=1`).

### Kader, Markt und Transfers im Dashboard

**Aktuelle Startelf** und **Bank** zeigen die in Kickbase gespeicherte Aufstellung. Die separate geplante Elf zeigt die Auswahl des Managers. Der Punkteschnitt verwendet bis zu fünf erfasste Spieltage vor dem aktuellen Kalendertag. Die Zahl der verfügbaren Spiele steht neben dem Schnitt.

Der Transfermarkt zeigt den aktuellen Marktwert, den Angebotspreis und den geschätzten Marktwert für morgen. Eine aktuelle Prognose aus `forecast.csv` hat Vorrang. Wenn sie fehlt, wird der aktuelle Marktwert mit dem Median der letzten aufeinanderfolgenden Tagesänderungen fortgeschrieben. Bei zu wenig Historie bleibt die Anzeige leer. Diese Trend-Schätzung dient der Anzeige. Die Quelle steht pro Spieler in der Tabelle.

Offene eigene Gebote werden aus den verfügbaren Kickbase-Angebotsdaten zugeordnet. Ein lokal erfasstes Gebot ohne Bestätigung im Markt ist entsprechend gekennzeichnet. Die Historie zeigt bis zu 100 eigene abgeschlossene Transfers aus der Kickbase-Aktivitätsliste. Die Datenansicht aktualisiert sich mit dem nächsten Manager-Durchlauf.

### Gewichtung und Verkaufssignale

Die Gebotsbewertung gewichtet die Punkte der letzten bis zu fünf Spiele mit 40 %, die Einsatzzeit-Schätzung mit 30 %, die Marktwertprognose mit 15 %, den Startelfgewinn mit 10 % und den Angebotspreis mit 5 %. Fehlende Formdaten werden durch den allgemeinen Punkteschnitt ersetzt, fehlende Einsatzzeit und Prognose gehen neutral in die Bewertung ein. Gebote brauchen eine Lücke, eine Verbesserung der Elf oder einen belegbaren Bedarf an Kaderbreite. Einstellbare Budgetgrenzen und offene Gebote werden vor der Auswahl berücksichtigt.

Ein länger beobachteter Ausfall oder eine bestätigte fehlende Teamzugehörigkeit kann einen Verkauf unterhalb des Kaderziels auslösen. Bei einem schwachen Ersatzspieler oder verletzten Spieler ist auch ein deutlicher negativer Marktwerttrend ein Verkaufssignal. Als deutlich gelten mindestens 2 % Rückgang in einer Advisor-Prognose oder 3 % im einfachen Marktwert-Trend. Ein Preis unter Marktwert wird nur bei einer entsprechend negativen Advisor-Prognose angesetzt und liegt mindestens bei 97 % des aktuellen Marktwerts. Angebote werden erst nach einem erfolgreichen Verkauf als Geld wirksam. Die Mindestpreisregel verhindert sofortige Verkäufe über den Kickbase-Sofortverkaufsaufruf.

Gemini erhält die Bewertungen, Eingabewerte und Gründe der bereits geprüften Kandidaten. Der Manager begrenzt seine Auswahl auf diese Optionen. Das Dashboard zeigt die Gründe der ausgewählten Transfers.

Für Liga `17735581` aktiviert `KICK_GITHUB_TOKEN` den Prognoselauf im privaten Repo `faranacha-create/kickbase-manager-forecast`. Der Token braucht für dieses Repo **Actions: Read and write**. Der Manager wartet im Hintergrund auf den passenden Lauf und übernimmt dessen validierte CSV. Sobald im Log **GitHub-Advisor: … Marktwertprognosen … übernommen** steht, verwendet der nächste Manager-Durchlauf die neue Datei. Der Schalter `KICK_ADVISOR_FORECAST=0` deaktiviert die automatische Aktualisierung auch für GitHub.

Marktwert-Trades sind auch ohne direkte Verbesserung der Startelf möglich. Dafür muss die Advisor-Prognose mindestens 75.000 € und mindestens 2 % über dem Gebot liegen. Die Budgetgrenzen und das Limit für offene Gebote gelten weiter. Ein schwacher Ersatzspieler mit stagnierender oder negativer Prognose kann bereits am Kaderziel zum Verkauf stehen, sofern die Positionsabdeckung und die Startelf gesichert sind.
