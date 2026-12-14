# LigaInsider (experimental)

Set `LIGAINSIDER_DATA_FILE` to an absolute path to a private JSON file inside the runtime/container. Supply observations only from an authorized source. The adapter does not scrape or access LigaInsider accounts. Without a file, or if data is stale, the original point calculation remains active.

Example schema (synthetic example, not a live forecast):

```json
[{"player_id":2897,"team":"Leipzig","matchday":14,"status":"starter","observed_at":"2026-12-14T22:00:00Z","source_url":"https://www.ligainsider.de/rocco-reitz_24546/"}]
```

Statuses: starter, bench, out, doubtful, unknown. Use Kickbase player IDs and verified team names. Observations expire after six hours. Existing Kickbase hard exclusions take precedence. Factors are experimental heuristics, not calibrated probabilities. Currently the final squad and market forecast consume the observations; opponent roster integration and authorized live ingestion remain outstanding. Keep data outside the public repository. Test with `python -m unittest discover -s tests -p test_ligainsider.py`.
