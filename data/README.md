# 数据说明

## 文件

| 文件 | 内容 |
|---|---|
| `log-stats.json` | `scripts/parse_mlx_log.py` 从 mlx-serve 日志解析出的结构化数据：单流窗口、并发窗口、最慢请求、MTP spec-stats、缓存复用记录 |
| `summary.md` | 人工整理的表格与结论，博客里的数字都从这里取 |
| `omlx-dflash.md` | oMLX+DFlash 对比实测与长上下文梯度（261230）：短上下文三题、64K–320K 梯度（oMLX+DFlash、mlx-serve+MTP、Glimmer-30B 4bit 三组）、外部锚点、结论与口径 |
| `omlx-dflash-raw/` | 原始数据：短上下文 results-*.json（Qwen4 生产基线/裸奔/DFlash、Glimmer 各栈）、64K–320K 梯度 longctx-*.json（oMLX、mlx-serve、Glimmer）、`serve-log-mtp-shortctx.txt`（短上下文 serve 日志的 DFlash/MTP 行摘录） |
| `gateway-alias-deepseek.md` | 网关别名 alibaba/qwen4-35b-a3b 改路由到 deepseek-v4.1-flash（OpenCode Go）后的三题基准重测（261230）：三题 × 3 轮，64K 预算 |
| `gateway-alias-deepseek-raw/` | 上述实测原始 JSON（3 份，r1/r2/r3） |

## 窗口

| 名称 | 日志行号 | 时间 | 配置 | 负载 |
|---|---|---|---|---|
| `solo_streaming_0019` | 22800–23000 | 2026-12-11 00:19 | KV 不量化，缓存 25 GB / 32 条，chunk 8192 | 单个 OpenCode agent，流式，60k 上下文 |
| `streaming_overall_pre_tune` | 1–30000 | 2026-12-10 至 12-11 00:xx | 同上 | 所有流式请求，含并发时段 |
| `busy_post_tune` | 103000–109000 | 2026-12-11 11:15–11:30 | KV 8bit，缓存 60 GB + SSD 50 GB / 32 条，share 0.5 | hindsight refresh 批量（日志不记调用方，按特征识别），非流式，JSON schema，thinking=true |
| `concurrency_retest_20261227` | —（非日志行号） | 2026-12-27 21:46–21:59 | 同窗口 B + `--metrics` | 六路合成并发压测（随机填充词 prompt，三轮：上限 4 / 热缓存 / 上限 6 冷启），数据另取网关 logs 表与 `/metrics` 差值 |
| `omlx_dflash_20261230` | —（serve 日志） | 2026-12-30 19:45–20:16、21:11–21:45、21:57–22:13 | oMLX 0.8.9 + DFlash2（18905）与 mlx-serve 26.12.2 + MTP（11236 隔离实例）；另含 Glimmer-1.5-30B-MLX-4bit 同栈（drafter `~/omlx-dflash/assistant`） | 短上下文三题（temp 0.6，n=1）+ 64K–320K 梯度（oMLX 源码语料，文档问答任务，max_tokens 2048；oMLX 逐档清 SSD 缓存、mlx 每档全新进程）：Qwen4 两栈 + Glimmer 一组 |
| `gateway_alias_deepseek_20261230` | —（网关调用） | 2026-12-30 21:05–21:08 | 网关别名 alibaba/qwen4-35b-a3b → deepseek-v4.1-flash（OpenCode Go，渠道 #11） | 三题基准 3 轮（temp 0.6，max_tokens 65536） |

## 口径与注意事项

- t/s 是 mlx-serve 日志里的 decode 速率（生成阶段），不是网关面板的“完成 token / 总墙钟”。非流式请求的面板数值会更低，因为包含排队和 prefill。
- 这是生产日志观察，不是受控 benchmark：两个窗口的配置、上下文长度、并发量都不同，不能把差值直接当作某个参数的收益。
- 日志里不含 prompt 正文；`log-stats.json` 只有 token 数、缓存数、速率、行号。
- 行号对应当前 `~/Library/Logs/mlx-serve.log`；日志轮转（32 MB）后行号会变，窗口需要按时间或数值重新定位。
- 并发窗口里 153 条是“该时间段内完成的请求数”，不是同时在线数；高峰时同时排队的是几十条。
- 窗口 C 是合成压测数据：prompt 为随机英文填充词（无正文留存价值），落点与耗时取 new-api 网关 logs 表，Mac 侧取 `/metrics` 与每 6 s 采样；明细见 `summary.md` 的「窗口 C」节。
- oMLX 对照组是受控 benchmark 但 n=1、temp 0.6：同题跨引擎词元数不同（采样轨迹差），tok/s 比墙钟更可跨栈对比；梯度测试的解码是「文档问答」任务，与短上下文 T3 背包题任务不同，跨任务对比混杂了任务类型因素；代码类语料的接受率是上界。
- TTFT 含首 token 与调度开销，prefill 有效速率（token 数 / TTFT）是略保守的近似。
- 网关别名行（deepseek-v4.1-flash）：云端 API 不经本机，n=3 轮，统一 max_tokens 65536（T3 思考链长，小预算会中途截断）；tok/s=ct/墙钟受采样轨迹影响（T3 词元 2135–10300），看正确性与墙钟。

## 复现

```bash
python3 scripts/parse_mlx_log.py ~/Library/Logs/mlx-serve.log > data/log-stats.json
curl -s http://127.0.0.1:11234/props | python3 -m json.tool
```

`/props` 能看到当前 `kv_quant`、`prefill_chunk`、`prefill_decode_share`、`prefix_cache`、`memory.kv_cache_bytes`、`batching.max_group`、`mtp` 等运行时值。

oMLX 对照组复现见仓库 README「复现」节；脚本读 `OMLX_API_KEY` 环境变量，密钥不入库。

网关别名对照复现：`BENCH_API_KEY=<key> python3 scripts/bench.py --engine api --name deepseek-v4.1-flash-gateway --base https://tok.h89.cn/v1 --model alibaba/qwen4-35b-a3b`（密钥不入库）。