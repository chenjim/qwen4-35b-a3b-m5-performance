#!/usr/bin/env python3
"""从 mlx-serve 日志里提取结构化性能数据（不包含任何 prompt 正文）。

用法:
  python3 scripts/parse_mlx_log.py ~/Library/Logs/mlx-serve.log > data/log-stats.json
"""
import json
import re
import sys

DONE = re.compile(
    r"<-\s*(\d+)\+(\d+) tokens(?: streamed)?(?: \((\d+)ms\))? "
    r"\[prefill:\s*([\d.]+) tok/s(?: \((\d+) cached / (\d+) total\))?, decode:\s*([\d.]+) tok/s\]"
)
SPEC = re.compile(
    r"\[spec-stats\] mode=(\w+) attempts=(\d+) accepts=(\d+) avg_per_round=([\d.]+) "
    r"per_draft_pct=([\d.]+)% depth=(\d+) drafted=(\d+).*?round_ms=([\d.]+)"
)
REUSE = re.compile(r"\[hot-cache\] reused (\d+)/(\d+) tokens")


def percentile(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (k - lo), 2)


def agg(rows):
    dec = [r["decode_tps"] for r in rows]
    pre = [r["prefill_tps"] for r in rows]
    out = [r["completion"] for r in rows]
    hits = [r["cached"] / r["prompt"] for r in rows if r["cached"]]
    return {
        "requests": len(rows),
        "completion_tokens": sum(out),
        "decode_tps": {
            "min": min(dec) if dec else None,
            "p25": percentile(dec, 0.25),
            "p50": percentile(dec, 0.5),
            "p75": percentile(dec, 0.75),
            "max": max(dec) if dec else None,
        },
        "prefill_tps": {
            "p50": percentile(pre, 0.5),
            "max": max(pre) if pre else None,
        },
        "cold_prefill": sum(1 for r in rows if r["cached"] is None),
        "warm_prefill": sum(1 for r in rows if r["cached"] is not None),
        "p50_prompt": percentile([r["prompt"] for r in rows], 0.5),
        "max_prompt": max((r["prompt"] for r in rows), default=None),
        # 命中率按百分比取中位数：先乘 100 再算，避免 percentile 内部按 2 位小数
        # 四舍五入（0.994 -> 0.99）把中位数压成 99.0%
        "p50_cache_hit": round(percentile([h * 100 for h in hits], 0.5), 1) if hits else None,
    }


def main(path):
    lines = open(path, errors="ignore").read().splitlines()
    rows = []
    spec = []
    reuse = []
    for i, line in enumerate(lines):
        m = DONE.search(line)
        if m:
            prompt, comp, ms, pre, cached, total, dec = m.groups()
            rows.append(
                {
                    "line": i + 1,
                    "prompt": int(prompt),
                    "completion": int(comp),
                    "elapsed_ms": int(ms) if ms else None,
                    "prefill_tps": float(pre),
                    "cached": int(cached) if cached else None,
                    "decode_tps": float(dec),
                    "streamed": "streamed" in line,
                }
            )
        sm = SPEC.search(line)
        if sm and sm.group(1) == "mtp":
            spec.append(
                {
                    "line": i + 1,
                    "attempts": int(sm.group(2)),
                    "accepts": int(sm.group(3)),
                    "tokens_per_round": float(sm.group(4)),
                    "draft_accept_pct": float(sm.group(5)),
                    "depth": int(sm.group(6)),
                    "round_ms": float(sm.group(8)),
                }
            )
        rm = REUSE.search(line)
        if rm:
            reuse.append(
                {"line": i + 1, "reused": int(rm.group(1)), "total": int(rm.group(2))}
            )

    # 两个观察窗口：调优前的单流 agent 请求、调优后的并发后台请求
    solo = [r for r in rows if 22800 <= r["line"] < 23000 and r["streamed"]]
    solo_all = [r for r in rows if r["line"] < 30000 and r["streamed"]]
    busy = [r for r in rows if 103000 <= r["line"] < 109000]

    out = {
        "source": path,
        "solo_streaming_0019": {"window_lines": "22800-23000", **agg(solo)},
        "streaming_overall_pre_tune": {"window_lines": "1-30000", **agg(solo_all)},
        "busy_post_tune": {"window_lines": "103000-109000", **agg(busy)},
        "solo_requests": solo,
        "busy_slowest": sorted(
            busy, key=lambda r: (r["elapsed_ms"] or 0), reverse=True
        )[:8],
        "mtp_spec": spec[-12:],
        "cache_reuse": reuse[-20:],
    }
    json.dump(out, sys.stdout, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "mlx-serve.log")
