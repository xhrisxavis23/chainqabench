#!/usr/bin/env bash
# Full collection of all 12 datasets for one week — runs detached from the terminal (setsid). Same setup as W26.
#   Group A (sequential, in dependency order): blocks → receipts → logs → contracts → state → poolbal → accounts
#   Group B (sequential):                      traces → calltrace → statediff → fourbyte → beacon
#   The two groups run in parallel. API keys are read from the environment variable CHAINQA_ARCHIVE_TOKEN (optional).
#
# Start:   for g in A B; do setsid nohup bash run_week.sh w26 w26_full $g > w26_full/logs/run_week_$g.out 2>&1 < /dev/null & done
# Status:  python3 w26_collect.py --status --out w26_full
# Stop:    kill $(cat w26_full/state/run_week_A.pid) $(cat w26_full/state/run_week_B.pid)
# Restart: same command. Completed chunks are skipped.
set -u
cd "$(dirname "$0")"
WEEK="${1:?week (w26|w31)}"; OUT="${2:?output directory}"; GROUP="${3:?group (A|B)}"
CHUNK=500; MIN_FREE_GB=60
mkdir -p "$OUT/state" "$OUT/logs"; echo $$ > "$OUT/state/run_week_$GROUP.pid"
ts() { date '+%F %T'; }
free_gb() { df -BG --output=avail "$OUT" | tail -1 | tr -dc '0-9'; }
# block range → number of chunks
read LO HI < <(python3 -c "import re;s=open('w26_collect.py').read();import ast
m=re.search(r'\"$WEEK\":\s*\(([\d_]+),\s*([\d_]+)\)',s);print(int(m.group(1).replace('_','')),int(m.group(2).replace('_','')))")
TOTAL_CHUNKS=$(( (HI-LO+CHUNK) / CHUNK ))
echo "$(ts) [run_week:$GROUP] $WEEK blocks $LO~$HI · chunks $TOTAL_CHUNKS · output $OUT · free $(free_gb)GB"

run_block_ds() {   # $1=dataset, rest=extra arguments
  local d="$1"; shift
  for pass in $(seq 1 10); do
    if [ "$(free_gb)" -lt "$MIN_FREE_GB" ]; then echo "$(ts) [run_week:$GROUP] free disk $(free_gb)GB < ${MIN_FREE_GB}GB → stopping"; exit 3; fi
    local n; n=$(grep -c . "$OUT/state/$d.progress" 2>/dev/null || echo 0)
    [ "$n" -ge "$TOTAL_CHUNKS" ] && { echo "$(ts) [run_week:$GROUP] $d already done ($n/$TOTAL_CHUNKS)"; return 0; }
    echo "$(ts) [run_week:$GROUP] $d pass $pass start (chunks done $n/$TOTAL_CHUNKS · free $(free_gb)GB)"
    python3 w26_collect.py --week "$WEEK" --datasets "$d" --chunk $CHUNK --retries 10 --yes --out "$OUT" "$@"
    local rc=$?; n=$(grep -c . "$OUT/state/$d.progress" 2>/dev/null || echo 0)
    echo "$(ts) [run_week:$GROUP] $d pass $pass end (rc=$rc) · chunks done $n/$TOTAL_CHUNKS"
    [ "$n" -ge "$TOTAL_CHUNKS" ] && { echo "$(ts) [run_week:$GROUP] $d fully done"; return 0; }
    sleep 120
  done
  echo "$(ts) [run_week:$GROUP] $d incomplete after 10 passes"; return 1
}
run_addr_ds() {    # $1=dataset(contracts|accounts), rest=extra arguments. If failures remain, up to 3 passes with --resume
  local d="$1"; shift
  for pass in 1 2 3; do
    echo "$(ts) [run_week:$GROUP] $d pass $pass start"
    python3 w26_collect.py --week "$WEEK" --datasets "$d" --resume --yes --out "$OUT" "$@"; local rc=$?
    echo "$(ts) [run_week:$GROUP] $d pass $pass end (rc=$rc) · rows $(zcat "$OUT/data/$d.jsonl.gz" 2>/dev/null | wc -l)"
    if [ "$rc" -eq 0 ] && [ ! -s "$OUT/failed/$d.failures.jsonl" ]; then echo "$(ts) [run_week:$GROUP] $d done"; return 0; fi
    [ -s "$OUT/failed/$d.failures.jsonl" ] && mv "$OUT/failed/$d.failures.jsonl" "$OUT/failed/$d.failures.pass$pass.jsonl"
    sleep 60
  done
}
case "$GROUP" in
  A)
    run_block_ds blocks   --workers 16
    run_block_ds receipts --workers 16
    run_block_ds logs     --workers 12
    run_addr_ds  contracts --batch-size 50
    run_block_ds state    --workers 12 --batch-size 100 --state-top 200
    run_block_ds poolbal  --workers 12 --batch-size 100 --state-top 200
    run_addr_ds  accounts --batch-size 50 ;;
  B)
    run_block_ds traces    --workers 24 --timeout 180
    run_block_ds calltrace --workers 24 --timeout 180
    run_block_ds statediff --workers 16 --timeout 180
    run_block_ds fourbyte  --workers 16 --timeout 180
    run_block_ds beacon    --workers 12 --timeout 120 ;;
  *) echo "group must be A or B"; exit 2 ;;
esac
rm -f "$OUT/state/run_week_$GROUP.pid"; echo "$(ts) [run_week:$GROUP] finished · free $(free_gb)GB"
