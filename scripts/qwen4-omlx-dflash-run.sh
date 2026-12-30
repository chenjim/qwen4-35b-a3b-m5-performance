#!/bin/bash
# Qwen4-35B oMLX + DFlash 正式实测（Run 2，261230）
# Run 1 教训：mtp 与 dflash 互斥导致设置项整体被拒 → 跑成裸奔基线（150-158 t/s）
# 本轮：显式关全部 MTP 只留 DFlash；起服先查冲突；预热消冷启动；日志验证生效后才开测
set -x
cd "$HOME/bench-glimmer-qwen4" || exit 1
LOGDIR="$HOME/bench-glimmer-qwen4"
exec > "$LOGDIR/qwen4-omlx-dflash-run.log" 2>&1

MODEL_DIR="$HOME/omlx-models-q4"
SETTINGS="$HOME/.omlx/model_settings.json"
DRAFT="$HOME/omlx-dflash-q4"
PORT=18905
KEY="${OMLX_API_KEY:?set OMLX_API_KEY first}"
SERVE_LOG="$LOGDIR/omlx-q4-dflash-serve.log"

# Run 1 结果改名保留（裸奔基线）
[ -f results-qwen4_omlx.json ] && mv -f results-qwen4_omlx.json results-qwen4_omlx_plain.json
[ -f results-qwen4_omlx_t3_64k.json ] && mv -f results-qwen4_omlx_t3_64k.json results-qwen4_omlx_plain_t3_64k.json

start_serve() {
  nohup "$HOME/venvs/omlx/bin/omlx" serve --model-dir "$MODEL_DIR" --port $PORT > "$SERVE_LOG" 2>&1 &
  for i in $(seq 1 90); do
    curl -sf --max-time 2 -H "Authorization: Bearer $KEY" "http://127.0.0.1:$PORT/v1/models" >/dev/null 2>&1 && return 0
    sleep 2
  done
  return 1
}
stop_serve() {
  local p
  p=$(lsof -nP -iTCP:$PORT -sTCP:LISTEN -t 2>/dev/null | head -1)
  [ -n "$p" ] && kill $p
  sleep 3
}

# 1) 解互斥：MTP 全关，只留 DFlash
python3 - <<EOF
import json
p = "$SETTINGS"
d = json.load(open(p))
m = d["models"]["Qwen4-35B-A3B-8bit"]
m["mtp_enabled"] = False
m["vlm_mtp_enabled"] = False
m["dflash_enabled"] = True
m["dflash_draft_model"] = "$DRAFT"
json.dump(d, open(p, "w"), ensure_ascii=False, indent=2)
print("spec keys now:", {k: m.get(k) for k in ("mtp_enabled", "vlm_mtp_enabled", "dflash_enabled")})
EOF

# 2) 起服：先确认设置不再冲突
start_serve || { echo "SERVE_START_FAILED"; stop_serve; exit 3; }
sleep 2
if grep -qi "cannot both" "$SERVE_LOG"; then
  echo "STILL_CONFLICT"
  grep -i "cannot both" "$SERVE_LOG" | head -2
  stop_serve
  exit 5
fi

# 3) 预热：触发模型+drafter 加载，消掉 T1 冷启动污染
curl -s --max-time 600 -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  "http://127.0.0.1:$PORT/v1/chat/completions" \
  -d '{"model":"Qwen4-35B-A3B-8bit","messages":[{"role":"user","content":"hi"}],"max_tokens":16,"temperature":0.6}' | head -c 120; echo

# 4) 验证 DFlash 真生效，未生效立即中止
grep -iE "dflash" "$SERVE_LOG" | head -8
if ! grep -qiE "dflash (enabled|drafter)" "$SERVE_LOG"; then
  echo "DFLASH_NOT_ACTIVE"
  stop_serve
  exit 4
fi

# 5) 基准：三题 @3072 + T3@64K
BENCH_API_KEY="${OMLX_API_KEY:?set OMLX_API_KEY first}" python3 bench.py --engine api --name qwen4_omlx_dflash --base "http://127.0.0.1:$PORT/v1" 2>&1 | tail -6
BENCH_API_KEY="${OMLX_API_KEY:?set OMLX_API_KEY first}" python3 bench.py --engine api --name qwen4_omlx_dflash_t3_64k --base "http://127.0.0.1:$PORT/v1" --only T3 --max-tok 65536 2>&1 | tail -3

# 6) drafter 接受率统计
grep -iE "accept|tok/cycle" "$SERVE_LOG" | tail -8

# 7) 清理
stop_serve
echo "PIPELINE2_DONE"
