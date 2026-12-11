# 数据摘要

所有数字来自 `~/Library/Logs/mlx-serve.log` 与 `/props`，由 `scripts/parse_mlx_log.py` 解析。**不包含 prompt 正文**，只有 token 数、缓存命中、prefill/decode 速率。

> 口径：GB 按 10^9 字节计；t/s 为服务端日志里的 decode tok/s，不是网关面板的“完成 token / 总墙钟”。
>
> 这是生产日志的观察值，不是受控 benchmark。两个窗口的配置和外部负载不同，不能直接相减当成“调优收益”。

## 环境

| 项目 | 值 |
|---|---|
| 机器 | Mac Studio (Mac17,15) |
| 芯片 | Apple M5 Ultra，36 核 CPU（12 Super + 24 Performance），80 核 GPU |
| 内存 | 256 GB 统一内存 |
| 系统 | macOS 27.2.1 (26B131) |
| 运行时 | mlx-serve 26.12.2 (fast)，MLX 0.33.0 |
| 模型 | ddalcu/Qwen4-35B-A3B-MLX-Serve-8bit，磁盘 60.8 GB（56.7 GiB） |
| 上下文 | 1,048,576 token |

## 窗口 A：单流 agent（调优前，2026-12-11 00:19）

配置：8bit + MTP，KV 不量化，前缀缓存 25 GB / 32 条，prefill chunk 8192。
负载：单个 OpenCode agent，流式，60k 上下文，间隔数秒。

| prompt | cached | 命中率 | completion | decode t/s |
|---:|---:|---:|---:|---:|
| 55,469 | 55,392 | 99.9% | 365 | 201.8 |
| 56,113 | 55,836 | 99.5% | 2,037 | 177.5 |
| 58,688 | 58,151 | 99.1% | 1,466 | 189.0 |
| 60,319 | 60,154 | 99.7% | 247 | 214.0 |
| 60,948 | 60,568 | 99.4% | 339 | 262.7 |
| 61,613 | 61,287 | 99.5% | 1,298 | 149.0 |
| 62,958 | 62,913 | 99.9% | 734 | 137.4 |
| 63,715 | 62,927 | 98.8% | 1,300 | 136.3 |
| 65,040 | 63,684 | 97.9% | 209 | 149.6 |
| 67,905 | 65,251 | 96.1% | 1,901 | 182.6 |

汇总：10 条，命中率中位数 **99.4%**，decode 中位数 **180.1 t/s**（范围 136.3–262.7），剩余 prefill 几十到两千多 token（多数在几百以内），首字大多 0.1–0.2 s。

## 窗口 B：hindsight refresh 后台批量（调优后，2026-12-11 11:15–11:30）

配置：8bit + MTP，KV 8bit，前缀缓存 60 GB + SSD 50 GB / 32 条，prefill chunk 16384（实际多数 2048），`--prefill-decode-share 0.5`。
负载：NAS 上的 hindsight refresh 管线（日志不记录调用方，按特征识别），非流式，8–16 条消息居多（实测 2–20），JSON schema，`thinking=true`，`max_tokens=16000`，prompt 中位数 32.8k。

汇总（153 条完成请求）：

| 指标 | 值 |
|---|---|
| 完成请求数 | 153 |
| 输出 token 合计 | 138,309 |
| prompt 中位数 / 最大 | 32,812 / 73,315 |
| 冷 prefill / 有缓存 | 75 / 78 |
| 缓存命中率中位数（有缓存者） | 79.8% |
| prefill 速率中位数 | 6,793 t/s |
| **decode 中位数** | **14.6 t/s** |
| decode p25 / p75 | 12.1 / 17.3 t/s |
| decode 最大 | 47.7 t/s |

最慢的 8 条：

| prompt | completion | 耗时 | decode t/s | 缓存 |
|---:|---:|---:|---:|---:|
| 48,608 | 8,916 | 703.6 s | 16.6 | 冷 |
| 45,412 | 8,397 | 607.7 s | 18.1 | 冷 |
| 43,929 | 5,411 | 510.2 s | 13.9 | 冷 |
| 43,929 | 6,029 | 496.8 s | 15.7 | 冷 |
| 73,315 | 6,004 | 490.7 s | 16.7 | 冷 |
| 34,664 | 5,378 | 465.0 s | 15.0 | 冷 |
| 46,186 | 4,348 | 402.8 s | 14.5 | 冷 |
| 46,186 | 4,249 | 398.9 s | 13.9 | 冷 |

> 高峰时段抽查的 68 条请求，68/68 条都带 JSON schema，日志全部是 `[batched] slot serial: grammar`，走串行槽，不参与批解码。

## MTP 观测

`/props`：`mtp.loaded=true / default_on=true / acceptance=exact / depth=6 / adaptive=true / max_ctx=0`。

日志里的 `[spec-stats]`（不同请求、不同上下文）：

| 接受率 | 每轮 token | 备注 |
|---:|---:|---|
| 86.7% | 4.33 | 短上下文、重复性内容 |
| 75.5% | 2.74 | 长上下文 |
| 74.1% | 4.00 | 32–64k |
| 72.7% | 2.88 | 长上下文 |
| 67.7% | 3.50 | 32–64k |
| 50.0% | 2.50 | 中等 |
| 27.8% | 0.71 | 新颖内容，MTP 基本没赚到 |

官方 8bit 包 README 的 A/B（M5 Ultra，贪心）：代码 202–233 t/s（开 MTP）vs 136–141 t/s（关），接受率 68%；散文 175 vs 130，接受率 44%。

## KV 内存

`/props` 的 `memory.kv_cache_bytes`：

| 时间点 | 配置 | KV 占用 | 可用内存 |
|---|---|---:|---:|
| 调优前 | KV 不量化，1M 上下文 | 39.8 GB | 65.5 GB |
| 调优后重启，空闲 | `--kv-quant 8` | 2.1 GB | 151.7 GB |
| 承载会话后 | `--kv-quant 8` | 5.0–12.0 GB | 135–153 GB |

模型权重运行时计账约 62.8 GB；n-gram 表 21.8 GB 常驻页缓存（日志打印 20.3 GB，GiB 口径；`ngram_warm` 满载）。

## 缓存

- 单流 agent：命中 62,927 / 63,715（98.8%），剩余 prefill 788 token，约 0.18 s。
- hindsight refresh 批量：命中中位数 79.8%，常见 24,576 / 32,877（74.8%）、32,768 / 40,974（80.0%）、49,152 / 54,172（90.7%）。
- 条目数上限 32 时日志频繁出现 `evicted LRU entry (count cap; ...)` 和 `32/32 entries`；resident 峰值约 25.4 GB，而该窗口预算读数 75.5 GB（日志：`SSD-first budget 75520 MB = one session at the working context (14080 MB) + 61440 MB idle`，即 60 GB 空闲额度 + 14 GB 单会话）——瓶颈是条数，不是字节。
- 提到 64 条后：`Hot prefix cache: ENABLED (capacity=64, mem-cap=61440.0 MB)`，resident 峰值升到 55.8 GB，仍是 64/64 先满。
- SSD 层在重启后恢复条目：日志有 `[disk-cache] restored 24576/30220 tokens from SSD in 35ms`、`restored 40960/48178 tokens from SSD in 51ms`；闲置条目落盘见 `SSD-first: wrote 29 idle entries to disk, evicted 0`。

## prefill-chunk

配置 16384，`/props` 也显示 16384，但实际从未用满：

- `--prefill-chunk` 帮助原文：`ceiling, not a floor`，模型会再按 attention 分数预算收紧；
- 日志 `[prefill] width` 共 26,395 条变宽记录：26,383 条停在 `1024 -> 2048`，6 条到 4096、6 条到 8192（12-10 长上下文、headroom 大时），没有 16384；
- disk-cache 按 1024 token 一个 chunk 落盘：`8192 tokens, 8 chunks`、`16384 tokens, 16 chunks`、`24576 tokens, 24 chunks`。

结论：这个参数目前是“无害但不生效”，plist 里已加注释说明。
