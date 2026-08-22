#!/usr/bin/env bash
# URKO chess watchdog — dijalankan tiap 15 menit oleh Hermes cron (no_agent).
# Stdout dikirim apa adanya ke Telegram. Tugas:
#   1. Pastikan control-server hidup (start ulang kalau mati).
#   2. Pastikan 3 worker chess hidup (restart via API dengan --continue-budget
#      kalau mati, KECUALI campaign 400 game sudah selesai).
#   3. Lapor status ringkas.
set -u
ROOT=/home/naufal-ananta/bot/urko
API=http://127.0.0.1:8787
ACCOUNTS=(akun2 akun3 default)
GAMES_TARGET=400
BET=50000
ENGINE=/home/naufal-ananta/.local/bin/stockfish18
NOW=$(date '+%d/%m %H:%M')
ACTIONS=()

# ---------- 1. control-server ----------
if curl -sf -m 5 "$API/api/health" >/dev/null 2>&1; then
  SRV="hidup"
else
  SRV="MATI"
  ( cd "$ROOT" && nohup ./web-control.sh start >/tmp/urko-web-control.log 2>&1 & ) >/dev/null 2>&1
  for _ in $(seq 1 20); do
    sleep 2
    curl -sf -m 5 "$API/api/health" >/dev/null 2>&1 && break
  done
  if curl -sf -m 5 "$API/api/health" >/dev/null 2>&1; then
    SRV="mati → sudah di-start ulang"
  else
    SRV="mati → GAGAL start ulang (cek: cd $ROOT && ./web-control.sh start)"
  fi
fi

# ---------- 2. workers ----------
STATE_DIR="$HOME/.hermes/cache/urko-watchdog"
mkdir -p "$STATE_DIR"
RUNNING=0
for a in "${ACCOUNTS[@]}"; do
  COUNTER="$STATE_DIR/${a}.count"
  if pgrep -f "urko_chess\.py --account ${a} " >/dev/null 2>&1; then
    RUNNING=$((RUNNING+1))
    echo 0 > "$COUNTER" 2>/dev/null
    continue
  fi
  CLAIMED=$(python3 - "$ROOT/data/.chess-state.${a}.json" "$GAMES_TARGET" <<'PYEOF' 2>/dev/null || echo 0
import json, sys
try:
    d = json.load(open(sys.argv[1]))
    claimed = int(d.get("games_claimed") or 0)
    print(min(claimed, int(sys.argv[2])))
except Exception:
    print(0)
PYEOF
)
  if [ "$CLAIMED" -ge "$GAMES_TARGET" ]; then
    ACTIONS+=("✅ $a: campaign $GAMES_TARGET game SELESAI — tidak di-restart")
    echo 0 > "$COUNTER" 2>/dev/null
    continue
  fi
  FAILS=$(cat "$COUNTER" 2>/dev/null || echo 0)
  case "$FAILS" in (*[!0-9]*|'') FAILS=0;; esac
  FAILS=$((FAILS+1))
  echo "$FAILS" > "$COUNTER" 2>/dev/null
  if [ "$FAILS" -gt 3 ]; then
    ACTIONS+=("🔴 $a MATI terus ($FAILS×) tanpa progres budget ${CLAIMED}/${GAMES_TARGET} — perlu dicek manual (kemungkinan Gold habis/auth kedaluwarsa)")
    continue
  fi
  RESP=$(curl -s -m 40 -X POST "$API/api/start/chess" -H 'Content-Type: application/json' \
    -d "{\"account\":\"${a}\",\"options\":{\"games\":${GAMES_TARGET},\"bet\":${BET},\"reserveGold\":0,\"engine\":\"${ENGINE}\",\"threads\":3,\"hashMb\":512,\"thinkSeconds\":5,\"pollSeconds\":1,\"gameTimeoutMinutes\":30,\"continueBudget\":true}}" 2>/dev/null)
  if printf '%s' "$RESP" | grep -q '"status":"starting"'; then
    ACTIONS+=("🔄 $a MATI → sudah di-restart (lanjut budget ${CLAIMED}/${GAMES_TARGET})")
  else
    ACTIONS+=("🔴 $a MATI → GAGAL restart: $(printf '%s' "$RESP" | head -c 140)")
  fi
done

# ---------- 3. laporan ----------
{
  echo "🤖 URKO Watchdog · $NOW"
  echo "Server: $SRV | Worker hidup: $RUNNING/${#ACCOUNTS[@]} | bet ${BET} × ${GAMES_TARGET} game"
  for a in "${ACCOUNTS[@]}"; do
    LINE=$(python3 - "$ROOT/data/.chess-state.${a}.json" "$ROOT/data/chess-history.${a}.jsonl" <<'PYEOF' 2>/dev/null || echo "data tidak terbaca"
import json, sys
try:
    st = json.load(open(sys.argv[1]))
    claimed, completed = int(st.get("games_claimed") or 0), int(st.get("games_completed") or 0)
except Exception:
    claimed = completed = 0
last = ""
try:
    with open(sys.argv[2], encoding="utf-8") as fh:
        rows = [json.loads(x) for x in fh if x.strip()]
    if rows:
        r = rows[-1]
        icon = {"win": "🟢", "loss": "🔴", "draw": "🟡"}.get(r.get("result"), "⚪")
        delta = int(r.get("gold_delta") or 0)
        last = f" | {icon} {r.get('result')} {delta:+,} ({int(r.get('moves') or 0)}dp)"
except Exception:
    pass
print(f"game {claimed}/400, selesai {completed}{last}")
PYEOF
)
    ALIVE="🟩"
    pgrep -f "urko_chess\.py --account ${a} " >/dev/null 2>&1 || ALIVE="🟥"
    echo "$ALIVE $a: $LINE"
  done
  if [ "${#ACTIONS[@]}" -gt 0 ]; then
    echo "Aksi:"
    for x in "${ACTIONS[@]}"; do echo "  $x"; done
  fi
}
