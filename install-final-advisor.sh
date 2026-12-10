#!/usr/bin/env bash
# Install only version-pinned additive advisor modules; never overwrite local daily_predictions.py wholesale.
set -euo pipefail
cd "$(dirname "$0")"
stamp="$(date +%Y%m%d-%H%M%S)"
backup=".advisor-backups/$stamp"
mkdir -p "$backup" tests
for f in daily_predictions.py features/matchday_tracker.py features/individual_points.py features/espn_workload.py features/final_advisor.py tests/test_espn_workload.py; do
  if [ -f "$f" ]; then mkdir -p "$backup/$(dirname "$f")"; cp "$f" "$backup/$f"; fi
done
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
base="https://raw.githubusercontent.com/eliboy123/Kickbase-Trading-Advisor"
fetch() {
  mkdir -p "$stage/$(dirname "$2")"
  curl --retry 2 -fsSL "$base/$1/$2" -o "$stage/$2"
}
fetch 108ba87feaf8aff28057dbc2532df6da153ea6f0 features/espn_workload.py
fetch 3dc1693a88b727a719a1939a270d1faecfd80d05 features/individual_points.py
fetch 14984c66f9b45bad4208c3729815c598c7dec0d1 features/matchday_tracker.py
fetch fb110e9878cdd5ad67083ee4d8b62f9c97d35ee7 features/final_advisor.py
fetch 457f5897174cbfdb32501a646e1ac567c0c31e9f tests/test_espn_workload.py
python3 - "$stage" <<'PY'
import ast, pathlib, sys
stage=pathlib.Path(sys.argv[1])
for path in stage.rglob("*.py"):
    compile(path.read_text(),str(path),"exec")
src=pathlib.Path("daily_predictions.py").read_text()
tree=ast.parse(src)
calls=[n for n in ast.walk(tree) if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id=="run_matchday_tracker"]
if len(calls)!=1:
    raise SystemExit("Expected exactly one existing tracker call; no files installed.")
call=calls[0]
if not any(k.arg=="market_df" for k in call.keywords):
    # AST offsets are UTF-8 bytes.
    lines=src.encode().splitlines(keepends=True)
    end=sum(len(line) for line in lines[:call.end_lineno-1])+call.end_col_offset
    data=src.encode()
    if data[end-1:end]!=b")":
        raise SystemExit("Tracker call ending not recognized.")
    prefix=data[:end-1].rstrip()
    sep=b" " if prefix.endswith(b",") else b", "
    src=(prefix+sep+b'market_df=locals().get("full_market_df")'+data[end-1:]).decode()
compile(src,"daily_predictions.py","exec")
(stage/"daily_predictions.py").write_text(src)
PY
for f in features/espn_workload.py features/individual_points.py features/matchday_tracker.py features/final_advisor.py tests/test_espn_workload.py daily_predictions.py; do
  cp "$stage/$f" "$f"
done
cat > run-advisor.sh <<'SH'
#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p logs
exec 9>.manual-advisor.lock
flock -n 9 || { echo "A manual advisor run is already active."; exit 1; }
log="logs/advisor-$(date +%Y%m%d-%H%M%S).log"
sudo docker exec -w /app ix-kickbase-advisor-kickbase-1 python -u daily_predictions.py 2>&1 | tee "$log"
echo "Log: $log"
if grep -E 'Final advisor unavailable|Individual points model unavailable|Matchday tracker unavailable' "$log"; then
  echo "WARNING: advisor submodule reported an error; review log."
  exit 2
fi
SH
chmod +x run-advisor.sh
sudo docker exec -w /app ix-kickbase-advisor-kickbase-1 python -m unittest discover -s tests -p test_espn_workload.py -v
echo "Installed. Backup: $backup"
echo "Start with: ./run-advisor.sh"
