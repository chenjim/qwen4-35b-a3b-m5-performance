# oMLX + DFlash 对比实测（261230）

与生产栈（mlx-serve 26.12.2 + 内置 MTP + kv-quant 8）的对照实测：同一份 8bit 权重，oMLX 0.8.9 + DFlash 投机解码。隔离测试：oMLX 只监听 127.0.0.1:18905，生产 11234 全程未动。

## 环境与配置

- oMLX 0.8.9（源码安装：`~/venvs/omlx` + `~/Tools/omlx`），mlx 0.32.5
- 模型：`ddalcu/Qwen4-35B-A3B-MLX-Serve-8bit`（与生产同一目录，软链引入未复制）
- drafter：`incoai/Qwen4-35B-A3B-DFlash2`（ModelScope 0.74GB；47 个线性层自动 4bit group64；kind=dflash2，block=4，adaptive=True，target_layers=[19,23,27,31,35]）
- 关键配置：`dflash_enabled=true` 且显式 `mtp_enabled=false`、`vlm_mtp_enabled=false`（三者互斥，冲突时整个设置项被静默丢弃回落裸跑，见「口径与坑」）
- Qwen4 经 oMLX 自带 mlx-vlm qwen4_exp 补丁层加载；PLE 表 11GB 常驻；56GB 权重加载约 17s；enforcer ceiling 82.6–87.2GB，全程未触发限流/offload
- 基准：`scripts/bench.py` 三题（T1 表达式解析 15 用例 / T2 二进制串计数真值 151 / T3 0-1 背包真值 38），temp 0.6 / top_p 0.9，n=1

## 短上下文对比（64K 预算）

| 栈 | T1 解析 | T2 计数 | T3@64K |
|---|---|---|---|
| 生产 mlx-serve+MTP+kv8（:11236 测试实例，同生产参数） | ✅ 12.9s / 2219ct / 172.2 t/s | ✅ 10.2s / 2410ct / 235.2 t/s | ✅ 50.7s / 8798ct / 173.5 t/s |
| oMLX 裸奔（无投机解码） | ✅ 40.7s / 2205ct / 54.2（冷启动） | ✅ 18.2s / 2885ct / 158.4 t/s | ✅ 142.3s / 21455ct / 150.8 t/s |
| oMLX+DFlash（预热后） | ✅ 9.8s / 2083ct / 212.3 t/s | ✅ 8.5s / 3046ct / 357.7 t/s | ✅ 32.9s / 11553ct / 351.4 t/s |

- 结论：oMLX 裸奔比生产慢 13–33%（T2 −33%、T3@64K −13%）——只换引擎是负优化；oMLX+DFlash 长任务墙钟 1.5 倍、解码 2.0 倍优势
- T3@3072 三栈都截断（该题需 ~6–11K 词元；生产在 @8192 通过：32.7s / 6412ct / 196.0 t/s）
- drafter 统计（serve 日志 MTP 行）：T1 accept 83.7% / 3.39 tok·cycle⁻¹；T2 89.4% / 3.80；T3@3072 79.9% / 3.44；T3@64K 86.3% / 4.55，深层 d1–d7 接受率 84–90%；drafter 自身开销仅占总时间 1.6%（485.9ms / 30532ms backbone）；以上 MTP 行摘录见 `data/omlx-dflash-raw/serve-log-mtp-shortctx.txt`
- 生产 MTP 统计（T3@64K 窗口）：per_draft 72.1%，avg_per_round 3.6，depth 6（生产 mlx-serve.log 的 spec-stats 行，日志未入库）
- 词元数差异（11553 vs 8798）是 temp 0.6 下引擎采样轨迹差，两栈都到正确答案；墙钟受轨迹长度混杂，tok/s 是更干净的对比维度

## 长上下文梯度（64K / 128K / 180K / 256K / 320K）

语料：oMLX 源码+文档拼接（代码类语料 → 接受率属上界估计，自由散文会更低）；任务=基于语料解释 DFlash 自适应验证机制；max_tokens 2048（64K 冷/热与 128K 热请求 finish=stop，其余打满 finish=length，取稳态解码段）。各档 prompt：64K 64,957（21 文件）· 128K 130,497（26）· 180K 183,717（31）· 256K 261,545（50）· 320K 327,072（41）。每档全新 serve + 预热请求消掉模型加载，**且起服前先把 `~/.omlx/cache`（SSD 前缀缓存）移走**——各档语料共享文件前缀，不清会跨档命中（实测 180K 曾因命中旧缓存把冷 TTFT 假性降到 11.9s，真冷 26.65s）。热请求 = 同档冷请求之后立刻再发一次（命中刚写入的缓存）。

| 档 | prompt token | 请求 | TTFT | prefill 有效速率 | 解码 | accept | tok/cycle | 验证深度 |
|---|---|---|---|---|---|---|---|---|
| 64K | 64,957 | 冷 | 12.24s | 5,307 t/s | 141.1 t/s | 73.1% | 2.66 | d1–d3 为主（d4–d7 共 6 次） |
| 64K | | 热 | 1.09s | ~59.6K t/s | 209.0 t/s | 67.8% | 2.45 | d1–d3（finish=stop，1336ct） |
| 128K | 130,497 | 冷 | 17.83s | 7,321 t/s | 170.6 t/s | 71.3% | 2.82 | d1–d7 全活跃 |
| 128K | | 热 | 1.90s | ~68.9K t/s | 164.5 t/s | 73.8% | 2.30 | d1–d7 活跃（finish=stop，1592ct） |
| 180K | 183,717 | 冷 | 26.65s | 6,894 t/s | 158.8 t/s | 71.7% | 2.65 | d1–d3 为主（d4–d7 各 5–9 次） |
| 180K | | 热 | 2.54s | ~72.2K t/s | 164.0 t/s | 74.7% | 2.31 | d1–d3 |
| 256K | 261,545 | 冷 | 41.67s | 6,276 t/s | 154.8 t/s | 73.4% | 2.83 | d1–d3 为主（d4–d7 共 24 次） |
| 256K | | 热 | 3.61s | ~72.4K t/s | 154.4 t/s | 72.8% | 2.53 | d1–d3 |
| 320K | 327,072 | 冷 | 57.71s | 5,668 t/s | 163.9 t/s | 74.7% | 3.86 | d1–d3 为主（d4–d7 共 10 次） |
| 320K | | 热 | 4.45s | ~73.6K t/s | 160.6 t/s | 74.9% | 2.77 | d1–d3 |

- 解码 64K 141.1 / 128K 170.6 / 180K 158.8 / 256K 154.8 / 320K 163.9 t/s：无单调下降，180K 之后 150–165 走平（n=1，波动 ±10%）；accept 全程 68–75%，比短上下文 T3@64K 的 86.3% 低——任务与语料都换了（文档问答 vs 背包推理），不是纯上下文长度效应
- 64K 冷 141.1 vs 热 209.0 差得多：冷请求 finish=stop 只发 1325 token（热 1336），采样轨迹不同，解码速率不宜直接比
- 前缀缓存命中把 12–58s 的冷 prefill 压到 1.1–4.5s；热请求解码与冷同速（±5%）
- 验证深度：128K 冷请求 d1–d7 全活跃，其余各档 d1–d3 为主；320K 冷请求 tok/cycle 3.86 偏高（copy=705/1926，回答大段照抄语料 → 接受率高）
- 本轮 5 档均无 park 事件；上一轮 20:15 的 256K 冷请求出现过 1 次 park（drafter 在 71 token 后停飞 128 token → re-entry probe 成功 → 继续跑完 1802 token）
- **口径修正（20:15 那轮作废）**：那一轮没清 SSD 缓存——疑似 256K「冷」命中了 128K 的缓存（prefill 达 8,037 t/s，反而高于 128K 的 5,652，与趋势相反）；128K 的 135.3 t/s 也低于本轮 170.6（accept ~71–73%、tok/cycle ~2.8 接近，差在每周期 backbone 20.1ms→15.7ms，推测机器状态差异）。**梯度表以本轮（逐档清缓存、连续测）为准**
- 内存：320K 无 offload/swap/OOM；Metal cap 警告（240GB < 248GB ceiling）仅提示性
- prefill 内核验证：冷 prefill 5.3–7.3K t/s，比 libre-software 参考值（oMLX ~10.9–11.2K t/s @8K/128K）低约 30–50%，与「源码安装缺 Metal 内核 → prefill 慢 27%」的警告吻合；但受上下文长度与 TTFT 含首 token 的混杂，属「存疑未证实」。若需坐实：装官方 whl 对照冷 prefill

## 生产栈 mlx-serve + MTP 同口径长上下文梯度（64K / 128K / 180K / 256K / 320K）

同语料、同任务、同 max_tokens。测试实例与生产 plist 同参数，差异只有：端口 11236、不挂 `--prefix-cache-disk`（生产 11234 的 disk 缓存在 `~/.mlx-serve/kv-cache`，测试实例不碰它）：

`mlx-serve serve --model ~/.mlx-serve/models/ddalcu/Qwen4-35B-A3B-MLX-Serve-8bit --mtp --kv-quant 8 --mtp-head-kv-quant --prefix-cache-mem 60GB --prefix-cache-entries 64 --prefill-decode-share 0.5 --prefill-chunk 16384 --host 127.0.0.1 --port 11236`

每档起全新进程（RAM 热缓存清零）；MTP 统计取 serve 日志 `[spec-stats]` 行。

| 档 | prompt token（usage） | 请求 | TTFT | prefill 有效速率 | 解码 | per_draft | avg/round | depth |
|---|---|---|---|---|---|---|---|---|
| 64K | 65,161 | 冷 | 6.57s | 9,911 t/s | 151.6 t/s | 56.6% | 1.76 | 6 |
| 64K | | 热 | 0.07s | 缓存命中 | 153.4 t/s | 61.5% | 1.55 | 6 |
| 128K | 130,701 | 冷 | 21.80s | 5,995 t/s | 127.4 t/s | 68.0% | 2.90 | 6（中途自适应关 MTP→serial） |
| 128K | | 热 | 0.08s | 缓存命中 | 134.5 t/s | 66.9% | 1.95 | 6 |
| 180K | 183,921 | 冷 | 27.77s | 6,623 t/s | 167.3 t/s | 60.4% | 1.56 | 6 |
| 180K | | 热 | 0.11s | 缓存命中 | 156.7 t/s | 58.2% | 1.56 | 6 |
| 256K | 261,787 | 冷 | 29.63s | 8,836 t/s | 150.2 t/s | 54.5% | 1.40 | 6 |
| 256K | | 热 | 0.14s | 缓存命中 | 159.9 t/s | 55.7% | 1.61 | 6 |
| 320K | 327,304 | 冷 | 42.00s | 7,793 t/s | 174.3 t/s | 67.0% | 1.68 | 6 |
| 320K | | 热 | 0.16s | 缓存命中 | 167.1 t/s | 51.4% | 1.76 | 6 |

- 冷 prefill 6.0–9.9K t/s、TTFT 6.6–42.0s；热请求 TTFT 0.07–0.16s（60GB RAM 热缓存全命中）
- MTP per_draft 54–68%，depth 恒 6；**128K 那轮冷请求中途被自适应控制器关掉 MTP**（`runtime_disabled=true reason=adaptive` → serial），所以 127.4 t/s 是近串行速度
- 64K 档曾有一轮冷请求同样被自适应关 MTP（132.8 t/s），重跑后 MTP 全程在（151.6）
- 与 oMLX+DFlash 同批对照（冷请求解码）：64K 141.1 vs 151.6（mlx +7%）· 128K 170.6 vs 127.4（oMLX +34%，mlx 中途关了 MTP）· 180K 158.8 vs 167.3（mlx +5%）· 256K 154.8 vs 150.2（平）· 320K 163.9 vs 174.3（mlx +6%）→ 长上下文各档两栈基本同水平（130–175 t/s），短上下文那 2 倍解码优势没有延续到 64K+ 梯度任务
- prefill 两栈相近：oMLX 5.3–7.3K vs mlx 6.0–9.9K t/s（n=1，±20% 波动）

## 外部测评锚点

| 来源 | 硬件/口径 | 关键数字 |
|---|---|---|
| libre-software.net（261226 更新） | M5 Ultra 96GB，四引擎横评 | 750K 上下文：oMLX MTP=83 t/s（≈无草稿）vs DFlash2=119 t/s；oQ8e 解码 306/240/136 t/s @8K/128K/512K；oQ6e+DFlash2=309 t/s（峰值 52GB）；Splash Q6=354、Q4=390；llama.cpp Q4+MTP=163；oMLX prompt 加载 11.2K/10.9K t/s @8K/128K |
| oMLX 官方 release notes | M3 Ultra 512GB | 单请求 512 输出词元：MTP→DFlash 199.1→258.7 t/s；双并发 245.7→354.4；0.8.9 Qwen4 代码任务四并发 298→384 / 458→572；0.8.5+ 支持 Qwen4 MoE（#5921）、0.8.6rc1+ 支持 Qwen4 DFlash |
| zenn（mamezou） | Mac Studio 128GB | oQ4e+DFlash2 冷 prefill 6169 t/s 全场最快；122K 上下文 temp=0 时 thinking 易循环，需用接近官方的采样参数；llama.cpp+MTP 122K 冷 prefill 74.3s |
| llama.cpp issue #35260（2026-12-19，open） | — | prompt 超出草稿模型上下文时 DFlash-2 接受率 ~1.00→~0.30，长会话加速失效 |
| incoai/Qwen4-35B-A3B-DFlash2 | ModelScope / hf-mirror | base=RadixArk/Qwen4-35B-A3B-Dflash2（finetune），长上下文数据微调，0.74GB；无损宣称（greedy 精确一致 / 采样保分布） |
| koptev.me | 48GB MacBook | oMLX Lightning MTP greedy code 基线 99.7 t/s |

外部共同注意：DFlash 只加速单请求（2 并发起 oMLX 回退无草稿模式，仍比基线快 8–18%）；草稿收益依赖文本类型（代码/表格 > 自由散文）。

链接：<https://libre-software.net/ai/qwen4-35b-a3b-mac-studio-m5-ultra> · <https://github.com/jundot/omlx/releases> · <https://zenn.dev/mamezou/articles/mac-studio-qwen4-benchmark> · <https://github.com/ggml-org/llama.cpp/issues/35260> · <https://modelscope.cn/models/incoai/Qwen4-35B-A3B-DFlash2> · <https://koptev.me/writing/qwen4-35b-a3b-fast-48gb-macbook> · <https://qwen4.chat/benchmark/m3-ultra>

## 交叉参考：同栈 Glimmer-30B（4bit）

同一台机器、同一套 oMLX+DFlash 栈跑 Glimmer-1.5-30B（4bit，assistant drafter 5.2GB）：裸 mlx-lm 42–49 t/s，oMLX plain 53–58，oMLX+DFlash 126–283；T3@64K 49.7s / 205.1 t/s。同题对比 Qwen4+DFlash 更快（32.9s / 351.4 t/s）。

### Glimmer 长上下文梯度（同语料同任务，oMLX+DFlash）

模型 `~/omlx-models/Glimmer-1.5-30B-MLX-4bit`，drafter `~/omlx-dflash/assistant`（dflash2、adaptive），其余同 Qwen4 梯度（18905、每档清 `~/.omlx/cache`、max_tokens 2048）。各档 prompt：64K 64,930（20 文件）· 128K 130,470（23）· 180K 183,701（29）· 256K 261,532（32）· 320K 327,032（51）。

| 档 | prompt token | 请求 | TTFT | prefill 有效速率 | 解码 | accept | tok/cycle |
|---|---|---|---|---|---|---|---|
| 64K | 64,930 | 冷 | 32.75s | 1,982 t/s | 96.2 t/s | 70.3% | 3.18 |
| 64K | | 热 | 1.97s | ~32.9K t/s | 105.1 t/s | 72.0% | 3.28 |
| 128K | 130,470 | 冷 | 74.62s | 1,748 t/s | 103.7 t/s | 77.6% | 3.60 |
| 128K | | 热 | 3.16s | ~41.3K t/s | 119.2 t/s | 81.5% | 3.93 |
| 180K | 183,701 | 冷 | 114.65s | 1,602 t/s | 96.9 t/s | 78.0% | 3.51 |
| 180K | | 热 | 4.04s | ~45.5K t/s | 101.5 t/s | 77.8% | 3.53 |
| 256K | 261,532 | 冷 | 184.15s | 1,420 t/s | 86.8 t/s | 77.1% | 3.40 |
| 256K | | 热 | 5.41s | ~48.3K t/s | 87.6 t/s | 77.2% | 3.26 |
| 320K | 327,032 | 冷 | 252.06s | 1,298 t/s | 80.6 t/s | 72.8% | 3.23 |
| 320K | | 热 | 6.42s | ~50.9K t/s | 89.0 t/s | 78.9% | 3.54 |

- 与 Qwen4+DFlash 同档比：decode 80–104 vs 141–171 t/s（约一半）、prefill 1.3–2.0K vs 5.3–7.3K t/s（约 1/4）、冷 TTFT 33–252s vs 12–58s（约 3–4 倍慢）——Glimmer 是 dense 30B（52 层），Qwen4 是 MoE（A3B 激活）
- 接受率不比 Qwen4 差（70–81%，Qwen4 68–75%），验证深度还更深（d1–d15 全程活跃，Qwen4 多数档 d1–d3）
- 热请求 TTFT 2.0–6.4s（Qwen4 1.1–4.5s），热 decode 与冷同速；320K 无 OOM

## 结论（261230）

1. **比生产快吗**：短上下文（≤64K 预算）长任务墙钟 1.5 倍、解码 2 倍；短任务墙钟 1.2–1.3 倍。oMLX 裸奔反而慢 13–33%——增益全部来自 DFlash。
2. **为什么快**：drafter 接受率 86.3% vs 内置 MTP 72.1%，每周期 4.55 vs 3.55 词元，自适应深验证（d7 仍 90%），编译解码内核；drafter 开销仅 1.6%；KV 未量化（生产开 kv-quant 8）仍快 2 倍。
3. **长上下文会慢很多吗**：不会崩——64K–320K 冷请求解码 141–171 t/s（64K 141.1 / 128K 170.6 / 180K 158.8 / 256K 154.8 / 320K 163.9；accept 68–75%，验证深度多为 d1–d3），冷 prefill 12–58s、前缀缓存命中 1.1–4.5s、320K 无内存问题；外部 750K 数据显示内置 MTP 先崩（83 t/s ≈ 无草稿）而 DFlash2 仍 +43%。**生产栈 mlx-serve+MTP 同口径已补测（下节）**：180K 起两栈持平（150–174 t/s），oMLX+DFlash 只在 128K 占优（170.6 vs 127.4，且 mlx 那轮中途关了 MTP），64K 档 mlx 还略快（151.6 vs 141.1）。
4. **建议**：DFlash 仍属 experimental（0.8.9），先作第二通道并行观察，不直接替换生产。

## 口径与坑

- n=1、temp 0.6 采样：同题跨引擎词元数不同（轨迹差），都正确；tok/s 比墙钟更可跨栈对比。
- 梯度测试解码是「文档问答」任务，与短上下文 T3 背包题不同任务——351→~150 的下降混杂上下文长度与任务类型两个因素；梯度内看 64K→320K 无单调下降（150–165 走平）
- 长上下文梯度每档必须清 `~/.omlx/cache`（移走即可）：各档语料共享文件前缀，不清会跨档命中（180K 曾因命中旧缓存把冷 TTFT 假性降到 11.9s，真冷 26.65s）
- mlx-serve 测试实例不挂 `--prefix-cache-disk`（默认 off），不碰生产 `~/.mlx-serve/kv-cache`；每档起全新进程 → RAM 热缓存清零。该栈自适应控制器会在个别档把 MTP 判成比 serial 慢并中途关掉（`runtime_disabled=true reason=adaptive`），遇到时看 spec-stats 的 runtime_disabled / adaptive 字段，别直接当 MTP 数据用
- 代码类语料的接受率是上界；自由散文会更低（外部口径一致）。
- TTFT 含首 token 与调度开销，prefill 有效速率（token 数/TTFT）是略保守的近似。
- **配置冲突坑**：`mtp_enabled` 与 `dflash_enabled` 互斥，冲突时整个模型设置项被静默丢弃、回落裸跑（日志仅一条 WARNING）——首轮曾把裸跑当 DFlash 结果。修复：显式关全部 MTP + 起服后在日志验证 drafter 加载行 + 正式测前预热。
- oMLX 认证：0.8.9 回环路由也要 Bearer（`~/.omlx/settings.json` 的 `auth.api_key`）。本仓库脚本一律读 `OMLX_API_KEY` 环境变量，密钥不入库。
- 端口纪律：oMLX 测试实例用 18905+（18900 被 ASR 系统域服务占用）；绑前 lsof 查占用、杀前查归属。

## 原始数据

- `data/omlx-dflash-raw/`：results-qwen4.json（生产栈三题基线）、results-qwen4_t3b.json（生产栈 T3@8192）、results-qwen4_t3_64k.json（生产栈 T3@64K）、results-qwen4_omlx_plain{,_t3_64k}.json（裸奔）、results-qwen4_omlx_dflash{,_t3_64k}.json（DFlash）、results-glimmer{,_t3b,_t3_64k}.json 与 results-glimmer_omlx{,_dflash,_dflash_t3_64k}.json（Glimmer 各栈短上下文）、serve-log-mtp-shortctx.txt（短上下文 serve 日志的 DFlash/MTP 行摘录）、longctx-{64,128,180,256,320}k.json（oMLX+DFlash 梯度）、longctx-mlx-{64,128,180,256,320}k.json（mlx-serve+MTP 梯度）、longctx-glimmer-{64,128,180,256,320}k.json（Glimmer 同栈梯度）
- mac-studio 本机：`~/bench-glimmer-qwen4/`（同名 JSON + serve 日志 omlx-q4-serve.log / omlx-q4-dflash-serve.log / omlx-long{64,128,180,256,320}k-serve.log / omlx-longglimmer{64,128,180,256,320}k-serve.log / mlx-long{64,128,180,256,320}k-serve.log，MTP/spec-stats 统计在日志内）
- 脚本：`scripts/bench.py`（三题基准）、`scripts/longctx_probe.py` + `longctx-run.sh`（oMLX 梯度）、`scripts/longctx_probe_glimmer.py` + `longctx-run-glimmer.sh`（Glimmer 同栈梯度）、`scripts/longctx_probe_mlx.py` + `longctx-run-mlx.sh`（mlx-serve 梯度）、`scripts/qwen4-omlx-pipeline.sh`（裸奔驱动，显式关闭全部投机解码）、`scripts/qwen4-omlx-dflash-run.sh`（DFlash 驱动）