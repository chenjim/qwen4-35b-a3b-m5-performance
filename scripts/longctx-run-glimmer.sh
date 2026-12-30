#!/bin/bash
# oMLX+DFlash 长上下文梯度驱动 · Glimmer-1.5-30B-MLX-4bit（261230）：用法同 longctx-run.sh <档...>
# 每档：预热(消模型加载) -> 冷请求(真冷 prefill) -> 热请求(前缀缓存命中) -> 提取 MTP 接受率/内存告警
# 注意：每档起服前必须先移走 ~/.omlx/cache（SSD 前缀缓存），否则各档共享语料前缀会跨档命中、冷 TTFT 假性降低
set -x
cd "$HOME/bench-glimmer-qwen4" || exit 1
exec > "$HOME/bench-glimmer-qwen4/longctx-glimmer-run.log" 2>&1

PORT=18905
KEY="${OMLX_API_KEY:?set OMLX_API_KEY first}"
MODEL_DIR="$HOME/omlx-models"

start_serve() {
  local log="$1"
  nohup "$HOME/venvs/omlx/bin/omlx" serve --model-dir "$MODEL_DIR" --port $PORT > "$log" 2>&1 &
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

for SIZE in "$@"; do
  LOG="$HOME/bench-glimmer-qwen4/omlx-longglimmer${SIZE}k-serve.log"
  echo "########## SIZE=${SIZE}K ##########"
  [ -d "$HOME/.omlx/cache" ] && mv "$HOME/.omlx/cache" "$HOME/.omlx/cache-glimmer-bak-${SIZE}-261230"
  start_serve "$LOG" || { echo "SERVE_FAILED_${SIZE}"; continue; }
  sleep 2
  grep -iE "dflash (enabled|drafter)" "$LOG" | head -3
  # 预热：触发模型加载与 drafter 挂载，避免计入冷 prefill
  curl -s --max-time 600 -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
    "http://127.0.0.1:$PORT/v1/chat/completions" \
    -d '{"model":"Glimmer-1.5-30B-MLX-4bit","messages":[{"role":"user","content":"hi"}],"max_tokens":8,"temperature":0.6}' | head -c 80; echo
  "$HOME/venvs/omlx/bin/python" longctx_probe_glimmer.py $SIZE
  echo "--- MTP/drafter 逐轮统计（MTP[0]=预热 MTP[1]=冷 MTP[2]=热）---"
  grep -E "MTP\[|drafter" "$LOG" | tail -8
  echo "--- 内存/enforcer 告警 ---"
  grep -iE "enforcer|wired|memory pressure|offload|swap|OOM|exceed" "$LOG" | tail -5
  stop_serve
done
echo "GLIMMER_LONGCTX_DONE"