#!/Users/chen/venvs/omlx/bin/python
# -*- coding: utf-8 -*-
"""mlx-serve + MTP 长上下文梯度探针（261230）：冷/热 prefill + 解码速度 + 词元数
用法: longctx_probe_mlx.py <120|128|180|240|256>   （对 11236 测试实例各发两个请求；MTP 统计从 serve 日志 [spec-stats] 行另取）
语料同 oMLX 梯度（~/Tools/omlx 源码+文档，代码类语料 → 接受率属上界估计）
"""
import glob
import json
import os
import sys
import time
import urllib.request

SIZE_K = int(sys.argv[1])
TARGET = SIZE_K * 1024
PORT = 11236
BASE = "http://127.0.0.1:%d/v1" % PORT
MODEL = os.environ.get("MLX_MODEL", "")
MODEL_DIR = os.path.expanduser("~/omlx-models-q4/Qwen4-35B-A3B-8bit")
CORPUS_ROOT = os.path.expanduser("~/Tools/omlx")
OUT = os.path.expanduser("~/bench-glimmer-qwen4/longctx-mlx-%dk.json" % SIZE_K)


def resolve_model():
    global MODEL
    if MODEL:
        return MODEL
    req = urllib.request.Request(BASE + "/models", headers={"Authorization": "Bearer local"})
    with urllib.request.urlopen(req, timeout=15) as r:
        js = json.load(r)
    ids = [m.get("id") for m in js.get("data", [])]
    if not ids:
        raise SystemExit("no model id in /v1/models")
    MODEL = ids[0]
    return MODEL


def run_once(prompt, actual_tokens):
    payload = {
        "model": MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 2048, "temperature": 0.6, "top_p": 0.9,
        "stream": True, "stream_options": {"include_usage": True},
    }
    req = urllib.request.Request(
        BASE + "/chat/completions", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer local", "Accept": "text/event-stream"})
    t0 = time.time()
    t_first = None
    ct = None
    pt = None
    nchar = 0
    finish = None
    with urllib.request.urlopen(req, timeout=7200) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                obj = json.loads(data)
            except Exception:
                continue
            if obj.get("usage"):
                ct = obj["usage"].get("completion_tokens")
                pt = obj["usage"].get("prompt_tokens")
            for ch in obj.get("choices") or []:
                if ch.get("finish_reason"):
                    finish = ch["finish_reason"]
                d = ch.get("delta") or {}
                piece = d.get("content") or d.get("reasoning_content") or ""
                if piece:
                    if t_first is None:
                        t_first = time.time()
                    nchar += len(piece)
    t_end = time.time()
    if t_first is None:
        return {"error": "no_stream_content"}
    decode_s = max(t_end - t_first, 1e-6)
    pre_tokens = pt or actual_tokens
    return {
        "ttft_s": round(t_first - t0, 2),
        "total_s": round(t_end - t0, 2),
        "completion_tokens": ct,
        "prompt_tokens_usage": pt,
        "chars": nchar,
        "finish": finish,
        "decode_tps": round((ct - 1) / decode_s, 1) if ct and ct > 1 else None,
        "prefill_tps": round(pre_tokens / (t_first - t0), 1) if t_first > t0 else None,
    }


def main():
    from transformers import AutoTokenizer
    tok = AutoTokenizer.from_pretrained(MODEL_DIR)
    files = sorted(set(
        glob.glob(CORPUS_ROOT + "/omlx/**/*.py", recursive=True)
        + glob.glob(CORPUS_ROOT + "/omlx/**/*.md", recursive=True)))
    files = [f for f in files if "/.git/" not in f]
    q = ("\n\n=== 任务 ===\n上面是 oMLX 的源码与文档。请基于它说明 DFlash 的自适应验证深度机制"
         "（如何决定验证多少步、不确定时怎么办），列出相关参数名与默认值。逐步思考。\n")
    parts, total = [], 0
    for f in files:
        try:
            text = open(f, encoding="utf-8", errors="replace").read()
        except Exception:
            continue
        seg = "\n\n=== FILE: %s ===\n" % os.path.relpath(f, CORPUS_ROOT) + text
        n = len(tok.encode(seg))
        if total + n > TARGET - 600:
            continue
        parts.append(seg)
        total += n
    prompt = "".join(parts) + q
    actual = len(tok.encode(prompt))
    resolve_model()
    print("[build] size=%dK target=%d actual=%d files=%d model=%s" % (SIZE_K, TARGET, actual, len(parts), MODEL), flush=True)
    res = {"size_k": SIZE_K, "prompt_tokens": actual, "files_used": len(parts), "model": MODEL, "runs": {}}
    for tag in ("cold", "warm"):
        t = run_once(prompt, actual)
        res["runs"][tag] = t
        print("[%s] %s" % (tag, json.dumps(t, ensure_ascii=False)), flush=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    print("WROTE", OUT, flush=True)


if __name__ == "__main__":
    main()
