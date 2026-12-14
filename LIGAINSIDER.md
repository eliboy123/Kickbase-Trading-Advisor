# LigaInsider (experimental)

Set `LIGAINSIDER_DATA_FILE` to an absolute path to a private JSON file inside the runtime/container. Supply observations only from an authorized source. The adapter does not scrape or access LigaInsider accounts. Alternatively set `LIGAINSIDER_FEED_URL` to an authorized HTTPS service that returns the same JSON schema; optional `LIGAINSIDER_FEED_TOKEN` is a bearer token. No redirects, 2 MB response limit, connection/read timeout, and six-hour local cache (`LIGAINSIDER_CACHE_FILE`, default `data/ligainsider-feed.json`). A local file takes precedence. Do not configure an unverified endpoint or send Kickbase credentials. Without a file, or if data is stale, the original point calculation remains active.

Example schema (synthetic example, not a live forecast):

```json
[{"player_id":2897,"team":"Leipzig","matchday":14,"status":"starter","observed_at":"2026-12-14T22:00:00Z","source_url":"https://www.ligainsider.de/rocco-reitz_24546/"}]
```

Statuses: starter, bench, out, doubtful, unknown. Use Kickbase player IDs and verified team names. Observations expire after six hours. Existing Kickbase hard exclusions take precedence. Factors are experimental heuristics, not calibrated probabilities. The final squad and market forecast consume the observations, with the original expected points and delta recorded for comparison. Opponent rosters are matched by player ID and team and reported separately for P2P decisions. An actual authorized feed URL or local data producer is still required. The opponent endpoint and live integration must be verified against a real run before merging. Keep data outside the public repository: use an absolute cache path outside the working tree, mounted into the container if needed. The GitHub CI tests use mocked responses and no real credentials. Test with `python -m unittest discover -s tests -p test_ligainsider.py`.

## Direct public team-page mode (experimental)

Enable only for private use and when authorized: set `LIGAINSIDER_HTML=1` in your local runtime environment. Install updated requirements (`beautifulsoup4`). The reader checks robots.txt, uses a descriptive user agent, caches each team page for six hours and stops on HTTP 403/429. No authentication or access-control bypass. It requires the forecast heading, exact Kickbase fixture time/opponent, eleven position groups and a recent editorial update. Multiple candidates in a slot are alternatives, not certain starters. Only unambiguous exact name matches within a Kickbase team roster are used. Missing players remain unknown. HTML and normalized feed observations are separate; an explicit local/authorized JSON observation takes precedence. Raw HTML cache is ignored by Git; keep it private. Set `LIGAINSIDER_HTML_CACHE` to a persistent local directory if needed. No changes to market-value model. Check `LIGAINSIDER CONTEXT` in the output and compare the baseline forecast. Live validation is required before production deployment.
