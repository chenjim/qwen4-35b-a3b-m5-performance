# Qwen4-35B-A3B M5 Studio 部署实录：MTP、KV 量化、前缀缓存与并发的真相

[TOC]

> 本文首发地址 <https://h89.cn/archives/910.html>  
> 完整代码、数据与复现脚本：<https://github.com/chenjim/qwen4-35b-a3b-m5-performance>

## 一、结论先行

这台机器上，Qwen4-35B-A3B 的 8bit 包 + MTP 已经能提供相当可用的本地推理：

- **单流、60k 上下文、99% 前缀命中**：首字大多 0.1–0.2 s，decode 中位数 **180 t/s**（范围 136–263）。
- **1M 上下文可用**：一次 1,048,462 token 的请求 210.7 s 跑完，首尾埋针全部命中（2026-12-10 实测）。
- **KV 8bit 很划算**：KV 占用从约 39.8 GB 降到 2.1 GB（空闲）/ 5–12 GB（有会话），可用内存从 65.5 GB 回到 150 GB 以上。
- **并发不是线性的**：hindsight refresh 的后台高峰窗口内完成 153 条请求，decode 中位数只有 **14.6 t/s**；单条 8,916 token 的请求跑了 703.6 s。
- **JSON schema 是并发杀手**：带 grammar 的请求全部走 `slot serial: grammar` 串行槽，不参与批解码。
- **并发复测（12-27）**：hindsight 关闭 JSON mode、去掉串行源后，6 路并发冷大 prompt（54.9K–228.8K token）全部成功，聚合 prefill ≈ 6.3K tok/s，零拒绝；网关并发上限提到 6，无悬崖。「并发不是线性」只适用于 grammar 串行场景（第十四节）。
- **`--prefill-chunk 16384` 实际无效**：它只是上限，运行时自适应宽度多数停在 2048，从没用满，已在 plist 里加注释。

一句话：**单流很快，长上下文能跑，内存调优有效；hindsight refresh 这类后台批量任务在 grammar 串行场景下会把交互拖慢——12-27 复测去掉串行源后，6 路并发冷大 prompt 无悬崖，网关并发上限定为 6（第十四节）。**

![Qwen4-35B-A3B 实测水位：单流 180 t/s、KV 量化省内存、1M 上下文能跑、并发批量拖垮](https://blog-chenjim.oss-cn-shanghai.aliyuncs.com/2026/261211-qwen4-mlx-performance.png-blog)

## 二、机器、模型与运行时

```
Mac Studio (Mac17,15)
Apple M5 Ultra：36 核 CPU（12 Super + 24 Performance），80 核 GPU
256 GB 统一内存，2 TB SSD
macOS 27.2.1 (26B131)

mlx-serve 26.12.2 (fast)
MLX 0.33.0
```

模型是 `ddalcu/Qwen4-35B-A3B-MLX-Serve-8bit`：

- 40 层 `qwen4_moe`，35B 总参数、3B 激活；
- 8bit affine（group 64），router 和视觉塔保持 bf16；
- 1M token 上下文，支持图片/视频输入；
- 自带 1 层 MTP 头（约 0.9 GB，8bit）；
- 21.8 GB 的 n-gram（Engram）表（日志打印 20.3 GB，为 GiB 口径），mmap 在 CPU 侧按 token 读取。

选 8bit 而不是 4bit，是为了工具调用、JSON 输出和长链推理的稳定性。256 GB 内存足够，没必要用质量换显存。

## 三、部署：一个 LaunchDaemon + 一个网关渠道

服务由系统级 LaunchDaemon 托管，开机自启、崩溃自动拉起：

```xml
<key>ProgramArguments</key><array>
  <string>/opt/homebrew/bin/mlx-serve</string>
  <string>serve</string>
  <string>--model</string><string>/Users/chen/.mlx-serve/models/ddalcu/Qwen4-35B-A3B-MLX-Serve-8bit</string>
  <string>--mtp</string>
  <string>--kv-quant</string><string>8</string>
  <string>--mtp-head-kv-quant</string>
  <string>--prefix-cache-mem</string><string>60GB</string>
  <string>--prefix-cache-disk</string><string>50GB</string>
  <string>--prefix-cache-entries</string><string>64</string>
  <string>--prefill-decode-share</string><string>0.5</string>
  <!-- 仅为上限：实际自适应宽度多数是 2048，模型还会再收紧 -->
  <string>--prefill-chunk</string><string>16384</string>
  <string>--host</string><string>0.0.0.0</string>
  <string>--port</string><string>11234</string>
</array>
```

完整文件见仓库 [`deploy/local.mlx-serve.plist`](https://github.com/chenjim/qwen4-35b-a3b-m5-performance/blob/main/deploy/local.mlx-serve.plist)。

对外通过 new-api 暴露为 OpenAI 兼容渠道：

- 渠道 #4「Mac-Qwen4」，OpenAI 协议，`http://<mac>:11234`；
- 模型别名 `qwen4-35b-a3b`，映射到 `ddalcu/Qwen4-35B-A3B-MLX-Serve-8bit`；
- 优先级 100，独占本机模型流量；
- 客户端（OpenCode）侧 `limit.context` 是 307,200，`limit.output` 65,536（与服务端 `agent_budget.output` 一致）。

为什么客户端只给约 300k：1M 能跑，但一次 1M 请求的 body 有 5.17 MB，耗时 210.7 s，日常 agent 会话用不到，限制住可以避免误用和超时。

## 四、基线：单流到底多快

先看一组干净的单流数据：2026-12-11 00:19，单个 OpenCode agent，流式，60k 上下文，间隔数秒，前缀缓存命中约 99%。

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

汇总：10 条请求，decode 中位数 **180.1 t/s**，范围 136.3–262.7；缓存命中率中位数 **99.4%**，剩余 prefill 几十到两千多 token（多数在几百以内），首字大多 0.1–0.2 s。

作为对照，模型作者 README 在 M5 Ultra 上的数字是：2k–8k 上下文 decode 118–127 t/s，2k 首轮 prefill 2,994 t/s，开 MTP 后代码 202–233 t/s、散文 175 t/s。本机单流数据与这个量级一致。

再看大范围：调优前所有流式请求（548 条，含并发时段）decode 中位数 133.9 t/s，p75 179 t/s，最大 377.7 t/s。**单流和并发混在一起时，中位数会被拉到 130 左右**，这也是后面要解释的。

## 五、MTP：值不值

MTP（Multi-Token Prediction）是模型自带的一个小预测头：每轮先草拟最多 6 个 token，主干做一次前向一起验证，猜对的直接采用，猜错的按概率重采样。

- 贪心解码下输出**逐字节相同**；
- 采样解码下输出分布**数学等价**；
- 代价是多 0.9 GB 头和一轮 verify 计算。

官方 8bit 包的 A/B（M5 Ultra，贪心，400 token 代码答案）：

| | decode t/s | 草稿接受率 |
|---|---:|---:|
| 关 MTP | 136–141 | — |
| 开 MTP | **202–233** | 68% |
| 开 MTP，散文 | 175（关时 130） | 44% |

本机日志里的 `[spec-stats]` 覆盖了不同内容：

| 接受率 | 每轮 token | 备注 |
|---:|---:|---|
| 86.7% | 4.33 | 短上下文、重复性内容 |
| 75.5% | 2.74 | 长上下文 |
| 74.1% | 4.00 | 32–64k |
| 72.7% | 2.88 | 长上下文 |
| 67.7% | 3.50 | 32–64k |
| 50.0% | 2.50 | 中等 |
| 27.8% | 0.71 | 新颖内容，基本没赚到 |

结论：**MTP 值得开**，尤其是代码编辑、引用、agent 循环这类“后面内容可预测”的场景；接受率低时它自己的控制器会降深度甚至临时退回串行，不会硬亏。

需要绝对保真时，请求体里 `"enable_mtp": false` 可以单条关闭；全局开关是 `--no-mtp`。另外，官方还有两个**有损**的接受判据开关 `--mtp-typical` / `--mtp-tokenv3`，能进一步提接受率，但输出不再逐字节等价，本机没有启用。

## 六、KV 量化：省内存，也有代价

这是这次调优里收益最直接的一项。

Qwen4 的 KV 在 f16 下约 **3.6 GB / 64k token**，1M 上下文理论上是 57 GB 量级。`--kv-quant 8` 把 K/V 压到 affine 8bit（group 64），理论减半。

实测 `/props` 的 `memory.kv_cache_bytes`：

| 时间点 | 配置 | KV 占用 | 可用内存 |
|---|---|---:|---:|
| 调优前 | KV 不量化，1M 上下文 | 39.8 GB | 65.5 GB |
| 调优后重启，空闲 | `--kv-quant 8` | 2.1 GB | 151.7 GB |
| 承载会话后 | `--kv-quant 8` | 5.0–12.0 GB | 135–153 GB |

**代价**：KV 量化是 lossy 的。K/V 有微小误差，不是逐字节等价。我做了一个 34.8k token 的对照：同一提示，默认 kv8 vs 请求级 `"kv_quant": "off"`，贪心输出逐字相同（访问码和算术都对）。但这只是一个样本，不能证明所有任务零差异；对精确 JSON、评测复现这类场景，单条请求传 `"kv_quant": "off"` 即可走无损路径。

另外，`--mtp-head-kv-quant` 让 MTP 头自己的 KV 也跟随 `--kv-quant`，日志确认：`MTP head KV: following --kv-quant`。

### macmon 录屏佐证：同样满载，功耗档位不一样

调优前后各录了一段 macmon 监控（原片不入库），两段录屏期间 hindsight refresh 都一直在跑，差异变量只有 mlx-serve 配置。每 5 秒抽 1 帧直读（前 10 帧、后 8 帧，逐帧表见 [`data/macmon-compare.md`](https://github.com/chenjim/qwen4-35b-a3b-m5-performance/blob/main/data/macmon-compare.md)）：

| 指标 | 优化前 | 优化后 |
|---|---:|---:|
| GPU 利用率 均值 / 中位 | 94.0% / 94% | 85.0% / 87% |
| GPU 功耗 均值 / 中位 | 42.1 W / 30.6 W | 60.6 W / 66.5 W |
| Total 功耗 均值 | 161.1 W | 177.7 W |
| RAM 占用 | 167.0 GB（65.3%） | 154.9 GB（60.5%） |

两点值得说清：

- **「优化后 GPU 利用率更高」不成立**——两段都在高位，优化前读数甚至更高。真正变化的是功耗档位：优化前多数帧卡在 30W 低功耗档（decode 串行、算力没吃满），优化后稳定压在 60W+ 档，GPU 功耗中位数翻倍（30.6 → 66.5 W）。同样的 GPU% 下干的活更多，这才是该看的指标。
- **RAM 少占约 12 GB**（167.0 → 154.9 GB），与 KV 8bit 省内存的口径吻合。

局限照例写明：8–10 帧瞬时读数不是连续均值，两段间隔约 2 小时、其他进程不完全相同。

## 七、前缀缓存：RAM 是主力，SSD 是重启后的保险

前缀缓存不是“磁盘缓存”，而是两层：

| 层 | 参数 | 作用 |
|---|---|---|
| RAM（一级） | `--prefix-cache-mem 60GB` | 空闲条目的常驻额度（日志原文 `the IDLE allowance`，活跃会话另算）；命中就是最快的 |
| SSD（二级） | `--prefix-cache-disk 50GB` | RAM 淘汰后、以及服务重启后从磁盘恢复，避免重新 prefill |

条目数由 `--prefix-cache-entries` 控制。原来的 32 条经常先满：

```
[hot-cache] evicted LRU entry (count cap; key=...; was 35464 tokens, 791.39 MB)
[hot-cache] resident=18597.70 / 75520.08 MB (32/32 entries)
```

图中 18.6 GB 是驱逐发生后的瞬时读数。32 条时期 resident 的峰值只有约 25.4 GB，而这个窗口的缓存预算读数是 75.5 GB——日志自己拆过账：`SSD-first budget 75520 MB = one session at the working context (14080 MB) + 61440 MB idle`，也就是 60 GB 空闲额度加 14 GB 单会话，25.4 GB 连一半都没吃到，**瓶颈是条数不是字节**。单流窗口的额度只有 25.6 GB，25.2 GB 的 resident 基本贴顶；两个窗口的条数上限都是 32，提到 64 条发生在窗口结束之后的重启，下面是重启后的启动日志：

```
Hot prefix cache: ENABLED (capacity=64, mem-cap=61440.0 MB)
```

缓存效果：

- 单流 agent：命中 62,927 / 63,715（98.8%），剩余 prefill 788 token，约 0.18 s；
- hindsight refresh 的批量请求：命中中位数 79.8%，常见 24,576 / 32,877（74.8%）、32,768 / 40,974（80.0%）、49,152 / 54,172（90.7%）；
- 重启后 SSD 层能恢复条目：`[disk-cache] restored 24576/30220 tokens from SSD in 35ms`、`restored 40960/48178 tokens from SSD in 51ms`；闲置条目也会落盘，如 `SSD-first: wrote 29 idle entries to disk, evicted 0`。

**但缓存只能减少 prefill 和 TTFT，不能提高 decode 速度。** hindsight refresh 高峰里很多请求命中 32k，decode 仍然只有 10–15 t/s，原因在下一节。

## 八、prefill / decode 平衡，以及一个“假参数”

`--prefill-decode-share 0.5`（默认 0.25）表示：另一个请求在 prefill 时，目标留给 decode 的墙钟比例。把它提到 0.5，是为了在长 prompt 不断涌入时保护正在解码的请求。它改善的是“解码不被 prefill 挤死”，不是总吞吐。

`--prefill-chunk 16384` 则是这次调优里唯一一个**看起来生效、实际没有**的参数：

- 帮助原文就写明它是天花板：`Max tokens forwarded per prefill chunk (default: 8192). Auto-capped further per model ... this flag is the ceiling, not a floor.`；
- 日志里的 `[prefill] width` 共 26,395 条变宽记录，其中 26,383 条停在 `1024 -> 2048`，只有 6 条到 4096、6 条到 8192（都是 12-10 的长上下文测试、内存 headroom 很大时），从没出现过 16384；
- disk-cache 也按 1024 token 一个 chunk 落盘：`8192 tokens, 8 chunks, 1 ssm-cp`、`16384 tokens, 16 chunks, 2 ssm-cp`、`24576 tokens, 24 chunks, 3 ssm-cp`。

所以 `/props` 显示 16384 只是你设的上限：模型会再收紧，运行时又按内存 headroom 自适应，实际 chunk 多数是 2048。它不会带来额外收益，也不会破坏缓存粒度；plist 里已经加了 XML 注释，避免以后误读。

prefill 本身的速率并不差：hindsight refresh 窗口里（prompt 中位数 32.8k）prefill 中位数 **6,793 t/s**，最高 8,016 t/s；此前长上下文测试里 ≤128k 约 10k t/s，1M 约 5.0k t/s。

## 九、并发：为什么 3 条不是 3 倍（hindsight refresh 场景）

先把 `--max-concurrent` 说清楚。它**不是**硬并发上限：

- 它决定请求队列长度（n + 32 个等待位）；
- 它限制“长 prefill 进行时，允许几个 decoder 让新请求插进来”（默认 1）；
- 并发请求**仍然会一起批解码**，批组上限是 32（`batching.max_group`）。

真正的问题是 **JSON schema / grammar 请求**。这批请求的日志里都带：

```
[batched] slot serial: grammar (model=ddalcu/Qwen4-35B-A3B-MLX-Serve-8bit)
```

它们走串行槽，不能批解码。hindsight refresh 一次几十条 3–7 万 token 的请求排队（prompt 中位数 32.8k），GPU 在 prefill 和串行 decode 之间来回切，单条 decode 就被摊薄到 10–15 t/s。

这批请求来自 NAS 上的 hindsight refresh 管线，不是普通用户流量。mlx-serve 日志不记录调用方身份，这批请求靠特征识别：全部非流式、JSON schema、`thinking=true`、`max_tokens=16000`，消息数以 8–16 条居多（实测范围 2–20），prompt 中位数 **32,812** token。对后台任务来说，它不需要低延迟，但会把同一张卡上的交互请求一起拖慢。

hindsight refresh 高峰窗口的数据（153 条完成请求）：

| 指标 | 值 |
|---|---|
| 输出 token 合计 | 138,309 |
| prompt 中位数 / 最大 | 32,812 / 73,315 |
| 冷 prefill / 有缓存 | 75 / 78 |
| prefill 中位数 | 6,793 t/s |
| **decode 中位数** | **14.6 t/s** |
| decode p25 / p75 | 12.1 / 17.3 t/s |

最慢的几条：

| prompt | completion | 耗时 | decode t/s |
|---:|---:|---:|---:|
| 48,608 | 8,916 | 703.6 s | 16.6 |
| 45,412 | 8,397 | 607.7 s | 18.1 |
| 43,929 | 5,411 | 510.2 s | 13.9 |
| 43,929 | 6,029 | 496.8 s | 15.7 |
| 73,315 | 6,004 | 490.7 s | 16.7 |

这些请求里不少是 `thinking=true`、`max_tokens=16000`，输出 5,000–9,000 token，大部分是推理内容。即使按单流 180 t/s 的理想速度，138k 输出也要十几分钟纯解码；GPU 本身就是满的。

顺带解释一个“面板看起来更慢”的现象：网关的 `t/s` 是“完成 token / 总墙钟”，非流式请求把排队和 prefill 都算进去。比如服务端日志是 `28459+203 tokens (36405ms) [decode 11.7 t/s]`，面板显示 `203/36 ≈ 5.6 t/s`。流式请求首字 0.1 s，面板值就接近真实 decode。

结论：

- 对**交互**：保持单流/低并发，缓存和稳定前缀能让首字保持在 0.1–0.2 s 的量级；
- 对**后台批量（如 hindsight refresh）**：客户端并发压到 1–2，关掉不必要的思考，缩小 recall 上下文和 `max_tokens`；能换云端就换云端，别和交互抢同一张卡；
- 想靠 `--max-concurrent` 调大来提速是反的：JSON schema 本来就串行，调大只会增加排队和 prefill 争抢。

> 2026-12-27 更新：本节结论的适用范围是 JSON schema / grammar 串行场景。hindsight 已改用 `HINDSIGHT_API_LLM_OPENAI_COMPATIBLE_JSON_MODE=false`（12-25），不再产生 grammar 请求；之后的 6 路并发冷大 prompt 复测无悬崖，网关并发上限提到 6，见第十四节。

## 十、踩坑清单

1. **推理模型的小 `max_tokens` 会返回空 content**：思考先吃预算，至少给 2,000；实测 10 会空。
2. **1M 请求的 body 很大**：5.17 MB，210.7 s；网关和客户端都要给足超时。
3. **JSON schema 请求走串行槽**：`[batched] slot serial: grammar`，不要指望它批解码；并发上限要放在调用方。
4. **`--max-concurrent` 不是硬上限**：它管队列准入门槛，不管批解码。
5. **前缀缓存的条数上限比字节上限更早触发**：hindsight 窗口 32 条时 resident 峰值只有 25.4 GB，不到 75.5 GB 预算的一半；调到 64 条后 resident 升到约 50 GB（峰值 55.8 GB），仍然是先撞 64/64 条数上限，预算没吃满。
6. **`--prefill-chunk` 只是上限**：模型还会再收紧，日志里自适应宽度多数停在 2048（最多到 8192），设 16384 不改变 chunk 和缓存粒度。
7. **重启会中断所有会话**：改 plist 要挑时间窗口；SSD 缓存能减少重启后的冷 prefill。
8. **媒体模型和聊天共用一张 GPU**：H3 视频峰值约 70 GB，和长上下文会话同时跑会互相拖慢。
9. **KV 量化是 lossy**：需要无损时用请求级 `"kv_quant": "off"`，不要直接关全局。
10. **MTP 的有损开关**：`--mtp-typical` / `--mtp-tokenv3` 能提接受率，但输出不再逐字节等价；默认的 exact 更适合 agent。

## 十一、最终配置

```bash
mlx-serve serve \
  --model ~/.mlx-serve/models/ddalcu/Qwen4-35B-A3B-MLX-Serve-8bit \
  --mtp \
  --kv-quant 8 \
  --mtp-head-kv-quant \
  --prefix-cache-mem 60GB \
  --prefix-cache-disk 50GB \
  --prefix-cache-entries 64 \
  --prefill-decode-share 0.5 \
  --prefill-chunk 16384 \
  --host 0.0.0.0 --port 11234
```

使用建议：

- **交互/agent**：单流，prompt 保持稳定前缀（system + 历史在前，新内容追加），流式；客户端上下文 307,200 足够。
- **hindsight refresh / 后台批处理**：并发 1–2，`thinking=false` / `reasoning_effort=none`，`max_tokens` ≤ 4,000，缩小 recall 上下文；最好走云端。
- **监控**：`/props` 看 `memory.kv_cache_bytes`、`available_bytes`、`prefix_cache`；日志看 `[hot-cache]`、`[spec-stats]`、`slot serial: grammar`。

## 十二、数据与复现

完整仓库：<https://github.com/chenjim/qwen4-35b-a3b-m5-performance>

- [`data/summary.md`](https://github.com/chenjim/qwen4-35b-a3b-m5-performance/blob/main/data/summary.md)：本文所有表格的整理版；
- [`data/macmon-compare.md`](https://github.com/chenjim/qwen4-35b-a3b-m5-performance/blob/main/data/macmon-compare.md)：macmon 录屏逐帧对比；
- [`data/log-stats.json`](https://github.com/chenjim/qwen4-35b-a3b-m5-performance/blob/main/data/log-stats.json)：从日志解析出的结构化数据（不含 prompt 正文）；
- [`scripts/parse_mlx_log.py`](https://github.com/chenjim/qwen4-35b-a3b-m5-performance/blob/main/scripts/parse_mlx_log.py)：解析脚本；
- [`deploy/local.mlx-serve.plist`](https://github.com/chenjim/qwen4-35b-a3b-m5-performance/blob/main/deploy/local.mlx-serve.plist)：本机实际使用的 LaunchDaemon。
- 第十四节的 2026-12-27 六路并发复测数据整理在 [`data/summary.md`](https://github.com/chenjim/qwen4-35b-a3b-m5-performance/blob/main/data/summary.md) 窗口 C；压测脚本 [`scripts/concurrency_retest.py`](https://github.com/chenjim/qwen4-35b-a3b-m5-performance/blob/main/scripts/concurrency_retest.py)。

```bash
python3 scripts/parse_mlx_log.py ~/Library/Logs/mlx-serve.log > data/log-stats.json
curl -s http://127.0.0.1:11234/props | python3 -m json.tool
```

最后提醒一句：这些是**生产日志的观察值**，两个窗口的配置和外部负载不同，不能把差值直接当成某个参数的收益。真正要比较 MTP、KV 量化或缓存的收益，需要在同一负载下做 A/B；本文的价值在于给出这台机器上的真实水位和边界。

## 十三、后记：同机换装 DeepSeek-V4.1-Flash-1214

本文数据采完两周后，这台机器又换了一次模型：Qwen4-35B-A3B 下线，换上 `mlx-community/DeepSeek-V4.1-Flash-1214-oQ2e-mtp`。552B 主干 + 196.6B Engram n-gram 表，合计 763B 逻辑参数；oQ2e 混合精度，不含 Engram 有效 2.688 bit/weight；包体 291.754 GiB、54 个文件 sha256 全过，ModelScope 直连 95–110 MB/s 拉了约一小时。加载后 resident 177.6 GiB、1M 上下文，35 秒就绪。顺带纠正一个旧认知：本机 `max_recommended_working_set_size` 实测 240 GiB（93.75%），不是旧资料里的 75%（192 GiB）。

| 项目 | 实测（2026-12-24 晚，生产日志观察值） |
|---|---|
| 单流 | 约 60 t/s：171 token 回答 2.72 s；流式 TTFT 0.17 s、生成段 60.5 t/s |
| 并发 | 4–5 个 100k–180k token 长上下文会话挤一张卡，decode 掉到 28.8–38.9 t/s |
| 网关一小时内 83 条成功请求 | use_time 中位 22 s、p90 122 s、最大 984 s（那条生成了 28,034 token） |

结论与第九节呼应：**瓶颈还是单卡并发，不是网关**。100k+ 上下文的 KV 装不下超过 3–4 个并发，日志里 15+ 次 `[admission] held` 排队，首字被拉到 14–67 s。两个加重因素：一是前缀热缓存只给了 8 GB，单个 100k+ 会话状态 277–535 MB，三四个会话来回切换就触发 LRU 驱逐，命中率从约 99% 掉到 56%–91%，触发重 prefill；二是 DSpark 投机解码并发下接受率只有 0.06–0.15，基本只剩开销。网关侧路由耗时 11–22 ms、无重试、无 5xx，不背锅。

**256 GB 装得下 500B 级 MoE，单流 60 t/s 实用；但「多并发长上下文还要快」已经贴近单机物理边界。**代价是 Qwen4 180 t/s 的约三分之一，换更大容量（官方 Terminal-Bench 4.1 = 61.1）。缓解方向在调用方：并发长会话压到 1–2 个、降 `max_tokens`、关子请求的 thinking；机器侧停掉图像模型预载（Qwen-Image-2.1-Turbo 常驻约 22 GiB，内存已到 208 GB、swap 4.6/5 GB 接近满）、`--prefix-cache-mem` 从 8 GB 提到 16–24 GB 也能缓一些。这组数字来自现场日志与网关库导出，未做受控 benchmark。

## 十四、2026-12-27 更新：换回 Qwen4，去掉串行源后的六路并发复测

背景三件事：

1. **机器已换回 Qwen4-35B-A3B**。后记的 DeepSeek 换装实验之后，当前 mlx-serve 进程自 12-24 19:59 持续运行，配置与第十一节一致，另加 `--metrics`（Prometheus 采样）。
2. **第九节的并发问题根因已拆除**。hindsight 的 JSON mode 请求走 grammar 串行槽，是当时「并发一高全部拖慢到超时」的根因；12-25 hindsight 改用 `HINDSIGHT_API_LLM_OPENAI_COMPATIBLE_JSON_MODE=false`，不再产生 grammar 请求。
3. **网关并发上限从 4 提到 6**。new-api 的 `ModelConcurrencyLimits` 按模型名独立计数（`qwen4-35b-a3b` 与 `alibaba/qwen4-35b-a3b` 两个 key 同改），非阻塞 try-acquire，超限自动 fallback 到 `deepseek-v4.1-flash` 并改写模型名；改 options 表后 60 s 内热加载，无需重启。

测试方法：6 路并发，随机英文填充词，每路独立随机种子（避免前缀缓存命中和路间前缀复用），prompt 54.9K–228.8K token，`max_tokens=512`，barrier 同发。冷启轮用全新种子（cached=0）；热缓存对照轮重打同一 prompt。completion 只有十几到四十 token（回一个「OK」），测的是 prefill 路径。

### 六路冷 prefill（21:57:36–21:59:40）

| 目标 | 实际 prompt | 耗时 |
|---:|---:|---:|
| 60K | 54,923 | 14.2 s |
| 100K | 91,519 | 27.5 s |
| 120K | 109,817 | 43.8 s |
| 140K | 128,115 | 63.2 s |
| 180K | 164,712 | 88.2 s |
| 250K | 228,756 | 124.1 s |

6/6 成功，耗时随 prompt 大小近似线性；合计 778K token、124 s 窗口，**聚合 prefill ≈ 6.3K tok/s**。同窗口有真实的 fn-oc 大会话（246K / 248K prompt，缓存命中约 99%，7 s / 10 s）共存，未受压测影响。

Mac 侧（每 6 s 采样 + `/metrics` 差值）：GPU 88–98%，running 峰值 7 / waiting 峰值 3（mlx-serve 自己的队列），live KV 峰值 3.2 GB，`request_rejected_total` 与 `request_failed_total` 均为 0，成功 +7。

### 两个对照

- **硬件余量**：21:46 那轮（网关上限当时还是 4）6 路同样全部成功（最慢 228.8K 用 140.9 s），超出的 3 路靠 fallback + 重试接住，Mac running 峰值 7 / waiting 峰值 5、零拒绝。Mac 本身扛得住 6–7 路并发大 prefill——旧的「悬崖」（12-22～23 坏时段 p90 187 s、max 1668 s）不是硬件容量问题。
- **热缓存路径**：同一 prompt 重复打、前缀命中 99.99% 时，228.8K token 只需 2.0 s（冷启 124.1 s）。对反复携带大上下文的场景（agent 会话、hindsight），前缀缓存是最大的并发放大器。

### 网关闸门行为验证

- 10 路并发探针（到达离散 4 ms）：6 通过 + 4 降级，网关日志 `reached max concurrency 6`，上限精确为 6；
- 复测中自然发生一次 fallback（fn-oc 真实请求占住槽位）：fallback → 渠道 2（opencode.ai）403 → 按 `RetryTimes` 重试 → 回到本机渠道成功。注意这个 403（Cloudflare 1010）只出现在缺 session header 的合成请求上，真实流量同时段全部正常。

### 结论

- 去掉 grammar 串行源后，6 路并发冷大 prompt 无悬崖。第九节「并发不是线性」的结论只适用于 JSON schema 场景，适用范围已相应收窄；
- **并发上限定为 6**：Mac 有富余（实测扛住 7 路），但没有证据表明真实峰值并发会超过 6，不建议再提；
- 测试结束后 hindsight 的 5 个请求 16–29 s 完成、全部成功——关闭 JSON mode 后的 hindsight 流量健康。

局限照例写明：单轮合成压测，prompt 是填充词、completion 只有十几到四十 token，测的是 prefill 路径，不代表真实长输出任务的 decode 负载；fn-oc 真实流量干扰存在但已记录；本轮是观察值，不是受控 benchmark。

## 来源与参考

- 本文全部数字来自 `~/Library/Logs/mlx-serve.log` 生产日志，经 `scripts/parse_mlx_log.py` 解析为 `data/log-stats.json`，表格整理版在 [`data/summary.md`](https://github.com/chenjim/qwen4-35b-a3b-m5-performance/blob/main/data/summary.md)；
- MTP 开/关对照数字引自模型作者 `ddalcu/Qwen4-35B-A3B-MLX-Serve-8bit` 的 Hugging Face 页面 README（M5 Ultra 贪心 A/B）；
- `--prefill-chunk` 行为（`ceiling, not a floor`、按模型自动收紧）引自 mlx-serve 命令帮助原文与日志 SSM checkpoint 序列；
- 后记（十三）的 DeepSeek 数据来自同机 `mlx-serve` 生产日志与 new-api 网关库（2026-12-24 晚），观察值、未做受控 benchmark。
- 第十四节的六路并发复测来自 2026-12-27 晚的合成压测（脚本 `scripts/concurrency_retest.py`）：落点与耗时取 new-api 网关 logs 表，Mac 侧取 `mlx-serve.log` 窗口提取与 `/metrics` 差值，整理版在 [`data/summary.md`](https://github.com/chenjim/qwen4-35b-a3b-m5-performance/blob/main/data/summary.md) 窗口 C；观察值。
