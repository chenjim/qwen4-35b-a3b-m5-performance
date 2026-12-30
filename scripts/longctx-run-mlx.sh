#!/bin/bash
# mlx-serve + MTP（生产栈同参数，隔离端口 11236）长上下文梯度驱动（261230）
# 用法：longctx-run-mlx.sh 120 128 180 240 256
# 每档起全新 serve（进程内 RAM 热缓存清零）；不传 --prefix-cache-disk（默认 off）：
#   生产实例的 disk 层在 ~/.mlx-serve/kv-cache，测试实例不碰它，避免互相干扰
set -x
cd "$HOME/bench-glimmer-qwen4" || exit 1
exec > "$HOME/bench-glimmer-qwen4/longctx-mlx-run.log" 2>&1

PORT=11236
MODEL="$HOME/.mlx-serve/models/ddalcu/Qwen4-35B-A3B-MLX-Serve-8bit"
BIN=/opt/homebrew/bin/mlx-serve

start_serve() {
  local log="$1"
  nohup "$BIN" serve --model "$MODEL" --mtp --kv-quant 8 --mtp-head-kv-quant \
    --prefix-cache-mem 60GB --prefix-cache-entries 64 \
    --prefill-decode-share 0.5 --prefill-chunk 16384 \
    --host 127.0.0.1 --port $PORT > "$log" 2>&1 &
  for i in $(seq 1 150); do
    curl -sf --max-time 2 "http://127.0.0.1:$PORT/v1/models" >/dev/null 2>&1 && return 0
    sleep 2
  done
  return 1
}
stop_serve() {
  local p
  p=$(lsof -nP -iTCP:$PORT -sTCP:LISTEN -t 2>/dev/null | head -1)
  [ -n "$p" ] && kill $p
  sleep 4
}

for SIZE in "$@"; do
  LOG="$HOME/bench-glimmer-qwen4/mlx-long${SIZE}k-serve.log"
  echo "########## SIZE=${SIZE}K ##########"
  start_serve "$LOG" || { echo "SERVE_FAILED_${SIZE}"; continue; }
  sleep 2
  echo "--- models ---"
  curl -s --max-time 5 "http://127.0.0.1:$PORT/v1/models" | head -c 300; echo
  # 预热：触发模型加载（不计入冷 prefill）
  curl -s --max-time 900 -H "Content-Type: application/json" \
    "http://127.0.0.1:$PORT/v1/chat/completions" \
    -d '{"model":"Qwen4-35B-A3B-8bit","messages":[{"role":"user","content":"hi"}],"max_tokens":8,"temperature":0.6}' | head -c 200; echo
  "$HOME/venvs/omlx/bin/python" longctx_probe_mlx.py $SIZE
  echo "--- spec-stats / 请求行 ---"
  grep -E "spec-stats|^  <-" "$LOG" | tail -10
  echo "--- 内存告警 ---"
  grep -iE "pressure|offload|swap|OOM|exceed" "$LOG" | tail -3
  stop_serve
done
echo "MLXLONGCTX_DONE"
