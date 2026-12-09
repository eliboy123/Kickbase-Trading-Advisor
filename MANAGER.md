# Kickbase-Manager auf TrueNAS SCALE

Der Manager arbeitet für den konfigurierten Kickbase-Account und eine feste Liga-ID. Der erste Lauf startet sofort, danach läuft der Manager standardmäßig alle 45 Minuten. Der Container speichert Entscheidungen, laufende Gebote und das gewählte Intervall in SQLite unter `/data/manager.sqlite3`.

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

- Für Marktwert-Trades kann der Manager bis zu 33 % des aktuellen Kaderwerts als Minus einplanen. Bestätigte und noch nicht eindeutig bestätigte eigene Gebote zählen zum Risiko. Sportliche Käufe und Gebote, deren Auktion erst in der Spieltagsvorbereitung endet, brauchen freies Guthaben. Verkaufserlöse zählen nach Gutschrift durch Kickbase.
- Maßgeblich ist der erste Anstoß des nächsten Spieltags aus Kickbase mit OpenLigaDB als Bundesliga-Ersatzquelle. Der Manager plant zusätzlich einen Check 20 Minuten vorher. In den letzten 24 Stunden vor dem Start sperrt er neue Kreditkäufe, zieht bei Bedarf bestätigte eigene Gebote zurück und verkauft entbehrliche Spieler, bis der Kontostand einschließlich offener Gebote mindestens null beträgt. In dieser Phase schützt er verfügbare Startplätze und wählt die stärkste vollständige Elf nach Form, Einsatzzeit und nächstem Gegner. Bei fehlendem Spieltagstermin bleibt die Kreditlinie vorübergehend gesperrt.
- Außerhalb dieses Zeitraums können bestätigte Verletzungen, Reha, fehlende Teamzugehörigkeit und deutliche Marktwertverluste auch bei einem Kader unter zwölf Spielern zum Verkauf führen.
- Der Manager aktualisiert die Marktwertprognose standardmäßig einmal am Tag im Hintergrund mit der Random-Forest-Pipeline des Advisors. Der Job verwendet zwei Abruf-Threads und einen Kern für das Training. Bis eine gültige Prognose vorliegt, nutzt er verfügbare einfache Marktwert-Trends. Mit `KICK_ADVISOR_FORECAST=0` kannst du den Hintergrundjob abschalten und weiterhin eine aktuelle `forecast.csv` im Datenvolume bereitstellen.
- Nach einem nicht eindeutig bestätigten Schreibaufruf hält das Journal das Gebot oder die Aktion für die jeweilige Sperrzeit zurück. Prüfe dann den tatsächlichen Stand in Kickbase. Die App verwendet die in der [Community-Dokumentation](https://kevinskyba.github.io/kickbase-api-doc/) beschriebenen API-Aufrufe.

[TrueNAS-Dokumentation für Custom Apps](https://www.truenas.com/docs/scale/apps/installcustomappscreens/)

## Dashboard im Heimnetz

Das Dashboard zeigt die geplante Elf, den letzten Markt- und Kaderstand, die Entscheidungsquelle und das Aktionsjournal. Es aktualisiert die Ansicht alle 15 Sekunden. Die Kickbase- und Gemini-Zugangsdaten bleiben im Container.

Setze in der `.env` die lokale IP des TrueNAS bei `KICK_UI_BIND` ein, zum Beispiel `KICK_UI_BIND=192.168.178.20`. Der Standard `127.0.0.1` ist nur vom NAS aus erreichbar. Nach dem Neubau und Start der App öffnest du `http://<TrueNAS-LAN-IP>:8787`. Wenn Port 8787 belegt ist, wähle einen freien Port über `KICK_UI_PORT`. Verwende die Oberfläche im privaten Netz. Sie hat keine eigene Anmeldung für öffentlichen Zugriff.

Wenn die App schon installiert ist, aktualisiere den Branch mit `sudo git pull --ff-only` im Verzeichnis `/mnt/Elias/App-Storage/KickbaseManager/code`. Baue anschließend das lokale Image mit `sudo docker compose -f compose.manager.yaml build` im Checkout und speichere die App-Konfiguration in TrueNAS erneut, damit die App die neue Version und die Port-Einstellung übernimmt. Das SQLite-Volume bleibt dabei bestehen. Bei einer per Shell verwalteten Installation kannst du `sudo docker compose -f compose.manager.yaml up -d --build` im Checkout ausführen.

## Gemini für jeden zweiten Durchlauf

Hinterlege einen Schlüssel eines Gemini-API-Projekts ohne aktivierte Abrechnung als `KICK_GEMINI_API_KEY` in der lokalen `.env`. Der Manager nutzt Gemini 3.1 Flash-Lite. Free-Tier-Verfügbarkeit und Projektlimits können sich ändern und sind in Google AI Studio einsehbar. Das Manager-Journal begrenzt die Anfragen zusätzlich auf 16 innerhalb von 24 Stunden. Aktiviere keine Abrechnung, wenn ausschließlich kostenlose Nutzung gewünscht ist.

Bei jedem zweiten automatischen Durchlauf entscheidet Gemini über Aufstellung, Gebote und Direktverkauf, wenn eine Auswahl ansteht. Der Manager erstellt die zulässigen Optionen, prüft die ausgewählten Gebote gegen das gemeinsame Budget und führt die Auswahl im Live-Modus in Kickbase aus. Erhöhungen bestehender Gebote unter Marktwert laufen weiterhin nach den Preisregeln. Bei fehlendem Schlüssel, Limit, Zeitüberschreitung oder ungültiger Antwort übernimmt der regelbasierte Durchlauf. Der Takt zählt im SQLite-Journal über Neustarts hinweg für dieselbe Liga und denselben Account.

Im Dashboard zeigt **Spielaktionen → Entschieden von** die Quelle für jeden neuen Schreibaufruf. **Bestätigt** bedeutet, dass Kickbase die Aktion angenommen hat. Bei Geboten ist der Zuschlag erst in der Transferhistorie sichtbar. Frühere Journaleinträge haben eine leere Quellenangabe.

[Gemini API-Preise und Free Tier](https://ai.google.dev/gemini-api/docs/pricing) · [API-Schlüssel verwalten](https://aistudio.google.com/apikey)

### Durchlauf per Knopf

Setze `KICK_UI_CONTROL_TOKEN` in der lokalen `.env` auf einen eigenen zufälligen Zugriffscode. Einen solchen Code erzeugt `openssl rand -hex 16`. Nach erneuter Bereitstellung erscheint **Durchlauf starten**. Gib den Zugriffscode im Dialog ein und bestätige den Start. Verwende die private Dashboard-Verbindung.

Wähle **Mit Spielregeln starten** oder **Mit Gemini starten**. Der manuelle Durchlauf verwendet den aktuellen Test- oder Live-Modus. Wenn Gemini keine gültige Entscheidung liefert oder das Anfragelimit erreicht ist, zeigt der manuelle Gemini-Lauf den Grund an. In der Laufübersicht steht, wie viele Gemini-Aktionen Kickbase bestätigt hat oder im Testmodus simuliert wurden. Der nächste automatische Termin und der Wechsel zwischen Gemini und Spielregeln bleiben davon unabhängig. Ein weiterer Start ist erst möglich, wenn kein Durchlauf aussteht oder läuft.

Unter **Entscheidungen → Intervall ändern** kannst du mit demselben Zugriffscode eine ganze Minutenzahl von 1 bis 1.440 speichern. Bei einem neuen Intervall beginnt die Wartezeit ab dem Speichern. Ein laufender Zyklus endet regulär. Das Intervall bleibt nach einem Neustart für dieselbe Liga und denselben Account gespeichert.

## Gemini-Chat im Dashboard

Der Chat wird verfügbar, sobald `KICK_GEMINI_API_KEY` und `KICK_UI_CONTROL_TOKEN` gesetzt sind. Gib im Abschnitt **Gemini-Chat** denselben Dashboard-Zugriffscode wie für den manuellen Start ein. Du kannst zum Beispiel nach auffälligen Marktwertprognosen oder Gründen für eine Transferentscheidung fragen.

Mit jeder Frage erhält Gemini den letzten gespeicherten Stand deiner Liga, die jüngsten Läufe und Spielaktionen sowie bis zu drei vorherige Frage-Antwort-Paare. Der Chat berichtet über den Stand und die Entscheidungen des automatisch handelnden Managers. Das Gespräch bleibt im Browser-Tab und wird beim Neuladen geleert. Der Manager erlaubt bis zu acht Chat-Anfragen innerhalb von 24 Stunden, zusätzlich zu den 16 Anfragen für automatische und manuell gestartete Gemini-Entscheidungen. Beide nutzen das API-Kontingent desselben Gemini-Projekts.

Mit **„Priorität: Atubolu“** oder **„Biete auf Atubolu“** speichert der Chat einen Spieler aus dem aktuellen Transfermarktstand als Transferpriorität. Das Dashboard bestätigt die Speicherung. Der nächste Zyklus prüft das Gebot, auch über die Spielregeln bei ausgeschöpftem Gemini-Kontingent. Solange das Ziel am Markt und bezahlbar ist, kommt es vor anderen Käufen an die Reihe. Bei fehlendem Budget hält der Manager es für das Ziel zurück. Rechtzeitig auslaufende Gebote für fehlende Startplätze können in der Spieltagsvorbereitung Vorrang haben. Die Priorität endet bei Erwerb des Spielers oder mit **„Priorität löschen“**.

### Einsatzzeit-Schätzung für die Aufstellung

Für verfügbare Kaderspieler nutzt der Manager die Leistungsdaten des Kickbase-Wettbewerbs. Der Anteil der letzten bis zu fünf erfassten Spieltage mit mindestens 60 Minuten gewichtet den bisherigen Punkteschnitt. Der aktuelle Spieltag und ungültige Minutenangaben bleiben außen vor. Fehlt die Historie, gilt der bisherige Punkteschnitt. Das Dashboard zeigt verfügbare Prozentwerte neben den geplanten Spielern. Gemini erhält dieselbe Schätzung und den gewichteten Wert für seine Formationsauswahl.

Die Daten der Kandidaten werden pro Spieler und Tag im SQLite-Volume zwischengespeichert. Standard ist die Bundesliga (`KICK_COMPETITION_ID=1`).

### Kader, Markt und Transfers im Dashboard

**Aktuelle Startelf** und **Bank** zeigen die in Kickbase gespeicherte Aufstellung. Die separate geplante Elf zeigt die Auswahl des Managers. Der Punkteschnitt verwendet bis zu fünf erfasste Spieltage vor dem aktuellen Kalendertag. Die Zahl der verfügbaren Spiele steht neben dem Schnitt.

Der Transfermarkt zeigt den aktuellen Marktwert, den Angebotspreis und die tatsächlich erzielten Punkte der letzten bis zu fünf abgeschlossenen Spiele. Die Punkte stehen einzeln, mit dem jüngsten Spiel zuerst. Der Punktescore bleibt eine separate Bewertung.

Für den Marktwert von morgen hat eine aktuelle Prognose aus `forecast.csv` Vorrang. Für weitere Spieler kombiniert der Manager die Kickbase-Historie aus der Liga oder dem Wettbewerb mit eigenen täglichen Marktwertbeobachtungen. Die Quelle steht pro Spieler in der Tabelle. Bei wenigen Messwerten erscheint ein entsprechend gekennzeichneter Trend nur im Dashboard. Falls kein Trend ableitbar ist, zeigt das Dashboard den aktuellen Marktwert als Basiswert an.

Die Bewertung erfasst auch Spieler außerhalb des aktuellen Gebotsbudgets und Spieler mit offenen eigenen Geboten. Der angezeigte Trading-Score basiert auf dem höheren Wert aus Marktwert und Angebotspreis. Der Manager prüft seine tatsächlichen Gebote separat mit dem vorgesehenen Aufschlag. Die Spalte **Gebotsstatus** zeigt, warum ein Spieler im aktuellen Zyklus als Kaufkandidat infrage kommt oder herausfällt.

Offene eigene Gebote werden aus den verfügbaren Kickbase-Angebotsdaten zugeordnet. Ein lokal erfasstes Gebot ohne Bestätigung im Markt ist entsprechend gekennzeichnet. Die Historie zeigt bis zu 100 eigene abgeschlossene Transfers aus der Kickbase-Aktivitätsliste. Die Datenansicht aktualisiert sich mit dem nächsten Manager-Durchlauf.

### Gewichtung und Verkaufssignale

Die sportliche Kaufbewertung vergibt bis zu 100 Punkte. Die Rohpunkte der letzten bis zu fünf Spiele zählen 45 %, die nächsten zwei Gegner 25 %, die Einsatzzeit-Schätzung 20 % und der erwartete Gewinn für die Startelf 10 %. Die Gegnerbewertung der Bundesliga verwendet die Tabelle und den Spielplan von OpenLigaDB mit einem leichten Heimvorteil. Fehlende Gegnerdaten zählen neutral. Fehlen Rohpunkte, verwendet der Manager den allgemeinen Kickbase-Punkteschnitt.

Ein Marktwert-Trade setzt eine steigende Advisor-Prognose und mindestens 50.000 € sowie 2 % prognostizierten Abstand zum Gebot voraus. Die relative Marge zählt 65 % und die absolute Marge 35 %. Die volle Bewertung dieser Anteile liegt bei 10 % beziehungsweise 500.000 € prognostiziertem Abstand. Die Tabelle zeigt die Bewertungen der infrage kommenden Spieler.

Für ein Gebot zieht der Manager einen gleichverteilten Aufschlag in Schritten von 0,01 Prozentpunkten. Unter 5 Mio. € Marktwert liegt die Basis bei 1–3 %, ab 5 Mio. € bei 3–9 %, ab 12,5 Mio. € bei 3–7,5 % und ab 28 Mio. € bei 2–7,5 %. Sportliche Verstärkungen erhalten die Priorität **High**. Bei **Top Priority** erhöhen gute Rohpunkte und zwei leichte Gegner die Obergrenze um 5,5 Prozentpunkte. **Mid**-Trades begrenzen den Aufschlag auf ihre prognostizierte Marge. Der Manager bietet mindestens den aktuellen Marktwert und den Angebotspreis, sofern das Budget reicht. Ein bestätigtes eigenes Gebot unter Marktwert wird nach erfolgreicher Rücknahme durch ein höheres Gebot ersetzt.

Als deutlich fallend gelten mindestens 25.000 € Rückgang und mindestens 2 % bei einer Advisor-Prognose oder 3 % beim einfachen Marktwert-Trend. Der Manager verwendet für solche Spieler und erkannte Ausfälle den Kickbase-Sofortverkauf. Der Marktwert im Aktionsjournal dient dabei als Schätzung. Das tatsächliche Guthaben wird im nächsten Zyklus erneut abgerufen.

Für Liga `17735581` aktiviert `KICK_GITHUB_TOKEN` den Prognoselauf im privaten Repo `faranacha-create/kickbase-manager-forecast`. Der Token braucht für dieses Repo **Actions: Read and write**. Der Manager wartet im Hintergrund auf den passenden Lauf und übernimmt dessen validierte CSV. Sobald im Log **GitHub-Advisor: … Marktwertprognosen … übernommen** steht, verwendet der nächste Manager-Durchlauf die neue Datei. Der Schalter `KICK_ADVISOR_FORECAST=0` deaktiviert die automatische Aktualisierung auch für GitHub.
