#!/bin/bash
# Qwen4-35B oMLX 裸奔基线驱动（261230）：显式关闭全部投机解码（dflash/mtp/vlm_mtp），不依赖互斥回落
# 首轮曾只设 dflash_enabled=True 而没关 mtp，设置项被静默丢弃 → 才落到裸奔；那版不可复现，已改成显式全关
# 对照基线：mlx-serve+MTP 生产口径 172-235 t/s（results-qwen4*.json）
# 端口 18905，生产 11234 不动；测试完停实例
set -x
cd "$HOME/bench-glimmer-qwen4" || exit 1
LOGDIR="$HOME/bench-glimmer-qwen4"
exec > "$LOGDIR/qwen4-omlx-pipeline.log" 2>&1

MODEL_DIR="$HOME/omlx-models-q4"
SETTINGS="$HOME/.omlx/model_settings.json"
PORT=18905
KEY="${OMLX_API_KEY:?set OMLX_API_KEY first}"
SERVE_LOG="$LOGDIR/omlx-q4-serve.log"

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

# 1) 模型目录（软链本地 8bit 权重，不复制）
mkdir -p "$MODEL_DIR"
ln -sfn "$HOME/.mlx-serve/models/ddalcu/Qwen4-35B-A3B-MLX-Serve-8bit" "$MODEL_DIR/Qwen4-35B-A3B-8bit"

# 2) 一段启动：让 oMLX 自动注册模型，拿真实 model id
start_serve || { echo "SERVE_START_FAILED"; stop_serve; exit 3; }
MODEL_ID=$(python3 -c "
import json
d = json.load(open('$SETTINGS'))
ks = [k for k in d.get('models', {}) if 'wen4' in k.lower()]
print(ks[0] if ks else '')
")
echo "MODEL_ID=$MODEL_ID"
curl -s --max-time 5 -H "Authorization: Bearer $KEY" "http://127.0.0.1:$PORT/v1/models" | head -c 300; echo

# 3) 显式关闭全部投机解码（裸奔）后重启（避免注册覆盖）
python3 - <<EOF
import json
p = "$SETTINGS"
d = json.load(open(p))
m = d["models"]["$MODEL_ID"]
m["mtp_enabled"] = False
m["vlm_mtp_enabled"] = False
m["dflash_enabled"] = False
m.pop("dflash_draft_model", None)
json.dump(d, open(p, "w"), ensure_ascii=False, indent=2)
print("spec off for", "$MODEL_ID", {k: m.get(k) for k in ("mtp_enabled", "vlm_mtp_enabled", "dflash_enabled")})
EOF
stop_serve
start_serve || { echo "SERVE_RESTART_FAILED"; exit 4; }
# 确认没有 drafter 生效（裸奔基线）：不应出现 "DFlash enabled"
if grep -qi "dflash enabled\|DFlash drafter loaded" "$SERVE_LOG"; then
  echo "DFLASH_STILL_ACTIVE"
  stop_serve
  exit 4
fi

# 4) 基准：三题 @3072 + T3@64K
BENCH_API_KEY="${OMLX_API_KEY:?set OMLX_API_KEY first}" python3 bench.py --engine api --name qwen4_omlx --base "http://127.0.0.1:$PORT/v1" 2>&1 | tail -6
BENCH_API_KEY="${OMLX_API_KEY:?set OMLX_API_KEY first}" python3 bench.py --engine api --name qwen4_omlx_t3_64k --base "http://127.0.0.1:$PORT/v1" --only T3 --max-tok 65536 2>&1 | tail -3

# 5) 清理测试实例
stop_serve
echo "PIPELINE_DONE"
