# 数据说明

## 文件

| 文件 | 内容 |
|---|---|
| `log-stats.json` | `scripts/parse_mlx_log.py` 从 mlx-serve 日志解析出的结构化数据：单流窗口、并发窗口、最慢请求、MTP spec-stats、缓存复用记录 |
| `summary.md` | 人工整理的表格与结论，博客里的数字都从这里取 |

## 窗口

| 名称 | 日志行号 | 时间 | 配置 | 负载 |
|---|---|---|---|---|
| `solo_streaming_0019` | 22800–23000 | 2026-12-11 00:19 | KV 不量化，缓存 25 GB / 32 条，chunk 8192 | 单个 OpenCode agent，流式，60k 上下文 |
| `streaming_overall_pre_tune` | 1–30000 | 2026-12-10 至 12-11 00:xx | 同上 | 所有流式请求，含并发时段 |
| `busy_post_tune` | 103000–109000 | 2026-12-11 11:15–11:30 | KV 8bit，缓存 60 GB + SSD 50 GB / 32 条，share 0.5 | hindsight refresh 批量（日志不记调用方，按特征识别），非流式，JSON schema，thinking=true |
| `concurrency_retest_20261227` | —（非日志行号） | 2026-12-27 21:46–21:59 | 同窗口 B + `--metrics` | 六路合成并发压测（随机填充词 prompt，三轮：上限 4 / 热缓存 / 上限 6 冷启），数据另取网关 logs 表与 `/metrics` 差值 |

## 口径与注意事项

- t/s 是 mlx-serve 日志里的 decode 速率（生成阶段），不是网关面板的“完成 token / 总墙钟”。非流式请求的面板数值会更低，因为包含排队和 prefill。
- 这是生产日志观察，不是受控 benchmark：两个窗口的配置、上下文长度、并发量都不同，不能把差值直接当作某个参数的收益。
- 日志里不含 prompt 正文；`log-stats.json` 只有 token 数、缓存数、速率、行号。
- 行号对应当前 `~/Library/Logs/mlx-serve.log`；日志轮转（32 MB）后行号会变，窗口需要按时间或数值重新定位。
- 并发窗口里 153 条是“该时间段内完成的请求数”，不是同时在线数；高峰时同时排队的是几十条。
- 窗口 C 是合成压测数据：prompt 为随机英文填充词（无正文留存价值），落点与耗时取 new-api 网关 logs 表，Mac 侧取 `/metrics` 与每 6 s 采样；明细见 `summary.md` 的「窗口 C」节。

## 复现

```bash
python3 scripts/parse_mlx_log.py ~/Library/Logs/mlx-serve.log > data/log-stats.json
curl -s http://127.0.0.1:11234/props | python3 -m json.tool
```

`/props` 能看到当前 `kv_quant`、`prefill_chunk`、`prefill_decode_share`、`prefix_cache`、`memory.kv_cache_bytes`、`batching.max_group`、`mtp` 等运行时值。
