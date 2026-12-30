# oMLX+DFlash Glimmer 1.5 Qwen4 35B 实测对比

[TOC]

> 完整数据、原始 JSON 与复现脚本：<https://github.com/chenjim/qwen4-35b-a3b-m5-performance>  
> 本文首发地址 <https://h89.cn/archives/943.html>

想把生产上的 mlx-serve + MTP 换成 oMLX + DFlash，起因是一张短题对照表：T3 背包题 32.9 秒 vs 50.7 秒，解码 351.4 vs 173.5 t/s，正好 2 倍。真到动手前，我把两边的长上下文补测了一遍，64K 到 320K 五档，同一份语料、同一个问题：两栈打平，64K 和 320K 还是 mlx-serve 略快。顺手把另一套权重 Glimmer-1.5-30B 4bit 放进同一个梯度里，数字更难看——解码只有 Qwen4 的一半，prefill 只有四分之一。

![oMLX+DFlash Glimmer Qwen4 实测：短题快 2 倍，64K 之后打平](https://blog-chenjim.oss-cn-shanghai.aliyuncs.com/2026/261230-qwen4-omlx-dflash-html.png-blog?v=223519)


## 一、三套东西，一台机器

三组对照都在 Mac Studio（M5 Ultra，256GB 统一内存，macOS 27.2.1）上跑，生产 11234 端口全程没动：

- **mlx-serve 26.12.2 + 内置 MTP + kv-quant 8**：Qwen4-35B-A3B 8bit，生产同参数，测试实例 11236
- **oMLX 0.8.9 + DFlash2 drafter**：同一份 8bit 权重，隔离端口 18905
- **oMLX 0.8.9 + DFlash + Glimmer-1.5-30B-MLX-4bit**：dense 30B（52 层），assistant drafter 5.2GB

oMLX 是源码装的（mlx 0.32.5），drafter 是 incoai 的 `Qwen4-35B-A3B-DFlash2`，0.74GB，47 个线性层自动量化到 4bit。有个必须显式写对的开关：MTP 和 DFlash 互斥，三个开关要这样配：

```json
{
  "models": {
    "Qwen4-35B-A3B-8bit": {
      "mtp_enabled": false,
      "vlm_mtp_enabled": false,
      "dflash_enabled": true,
      "dflash_draft_model": "/Users/chen/omlx-dflash-q4"
    }
  }
}
```

（`~/.omlx/model_settings.json`）起服命令两条：

```bash
# oMLX + DFlash，隔离端口
~/venvs/omlx/bin/omlx serve --model-dir ~/omlx-models-q4 --port 18905

# mlx-serve 测试实例：参数同生产，只改端口、不挂 disk 缓存
mlx-serve serve --model ~/.mlx-serve/models/ddalcu/Qwen4-35B-A3B-MLX-Serve-8bit \
  --mtp --kv-quant 8 --mtp-head-kv-quant \
  --prefix-cache-mem 60GB --prefix-cache-entries 64 \
  --prefill-decode-share 0.5 --prefill-chunk 16384 \
  --host 127.0.0.1 --port 11236
```

不挂 `--prefix-cache-disk` 是有意的：生产的 disk 缓存在 `~/.mlx-serve/kv-cache`，测试实例碰它会污染下一档的「冷」数据。

## 二、短上下文：DFlash 赢得干净，裸 oMLX 反而输

三道题，64K 预算，temp 0.6，n=1：

| 栈 | T1 表达式解析 | T2 二进制串计数 | T3 背包@64K |
|---|---|---|---|
| mlx-serve+MTP+kv8 | 12.9s / 172.2 t/s | 10.2s / 235.2 t/s | 50.7s / 173.5 t/s |
| oMLX 裸奔 | 40.7s / 54.2 t/s（冷） | 18.2s / 158.4 t/s | 142.3s / 150.8 t/s |
| oMLX+DFlash | 9.8s / 212.3 t/s | 8.5s / 357.7 t/s | 32.9s / 351.4 t/s |

注意第二行：只换引擎、不开投机解码，oMLX 比生产慢 13–33%。省下的全在 drafter 上——DFlash 在 T3@64K 的接受率 86.3%，内置 MTP 72.1%，每周期 4.55 个词元（内置 MTP 约 3.6），drafter 自身开销只占总时间 1.6%。两栈答案都对，词元数不同（11553 vs 8798）是采样轨迹差异，所以解码速率比墙钟更适合跨栈比。

## 三、长上下文梯度：同语料、同问题，两栈打平

语料是 oMLX 自己的源码加文档（python / md 按文件名排序拼接），问题固定「基于语料说明 DFlash 的自适应验证深度机制，列出参数名与默认值」，`max_tokens=2048`、temp 0.6。五档 prompt：64K 64,957 词元，128K 130,497，180K 183,717，256K 261,545，320K 327,072。

每档起一次全新 serve 加一次预热，消掉模型加载；**驱动脚本在每档起服前会把 `~/.omlx/cache` 移成备份**（`cache-bak-<档>-261230`，Glimmer 版是 `cache-glimmer-bak-<档>-261230`），否则各档语料共享前缀，冷请求会命中上一档的缓存：

```bash
# 循环里自带 mv；不移走会跨档命中（180K 曾因此把冷 TTFT 从 26.65s 假性降到 11.9s）
bash scripts/longctx-run.sh 64 128 180 256 320
```

冷请求（每档第一条）的解码速度：

| 档 | oMLX+DFlash（Qwen4） | mlx-serve+MTP | Glimmer-30B 4bit |
|---|---|---|---|
| 64K | 141.1 t/s · accept 73.1% | 151.6 t/s · 56.6% | 96.2 t/s · 70.3% |
| 128K | 170.6 t/s · 71.3% | 127.4 t/s · 68.0%¹ | 103.7 t/s · 77.6% |
| 180K | 158.8 t/s · 71.7% | 167.3 t/s · 60.4% | 96.9 t/s · 78.0% |
| 256K | 154.8 t/s · 73.4% | 150.2 t/s · 54.5% | 86.8 t/s · 77.1% |
| 320K | 163.9 t/s · 74.7% | 174.3 t/s · 67.0% | 80.6 t/s · 72.8% |

¹ 128K 那轮 mlx-serve 的自适应控制器中途判定 MTP 不如串行（日志 `runtime_disabled=true reason=adaptive`），127.4 是接近串行的速度。64K 的首轮也被同样关掉过（132.8 t/s），重跑才回到 151.6。

冷 prefill 与首字延迟：

| 档 | oMLX+DFlash 冷 TTFT / prefill | mlx-serve+MTP | Glimmer |
|---|---|---|---|
| 64K | 12.24s / 5,307 t/s | 6.57s / 9,911 t/s | 32.75s / 1,982 t/s |
| 128K | 17.83s / 7,321 t/s | 21.80s / 5,995 t/s | 74.62s / 1,748 t/s |
| 180K | 26.65s / 6,894 t/s | 27.77s / 6,623 t/s | 114.65s / 1,602 t/s |
| 256K | 41.67s / 6,276 t/s | 29.63s / 8,836 t/s | 184.15s / 1,420 t/s |
| 320K | 57.71s / 5,668 t/s | 42.00s / 7,793 t/s | 252.06s / 1,298 t/s |

热请求（同档冷请求之后立刻再发一次，命中刚写入的缓存）：oMLX TTFT 1.09–4.45s、mlx-serve 0.07–0.16s、Glimmer 1.97–6.42s；解码速度和冷请求差不多（±5%）。三组 320K 都没有 OOM 或 offload。

几个细节：

- 解码没有随上下文单调下降，180K 之后在 150–165 区间走平；n=1，波动约 ±10%。
- 验证深度收缩：128K 冷请求 d1–d7 全活跃，其余各档 d1–d3 为主。
- 320K 的 tok/cycle 3.86 偏高，是回答里大段照抄语料（日志 copy=705/1926），不算机制变强。

## 四、为什么短题 2 倍，到长上下文就没了

最明显的差别是接受率：短上下文 T3 那一题 accept 86.3%，梯度任务里 oMLX 掉到 68–75%、mlx-serve 54–68%。同一套 drafter，换个任务类型和语料，每周期吐出的词元少了三成，2 倍优势自然蒸发。外部说法也一致：草稿收益依赖文本类型，代码和表格大于自由散文；我这份梯度语料是 oMLX 源码，已经算偏容易的一端。

另外，这个对比口径其实对 oMLX 有利：它的 KV 没量化，mlx-serve 开着 kv-quant 8，长上下文仍然只打成平手。

## 五、同栈换上 Glimmer-1.5-30B 4bit：更慢

同一个 oMLX+DFlash 栈、同样五档，权重换成 dense 30B 的 Glimmer：

- 短题：DFlash 下 T1 125.8 t/s、T2 174.9 t/s、T3@64K 49.7s / 205.1 t/s（Qwen4+DFlash 是 351.4）；比它自己的 oMLX 裸奔（52–58 t/s）翻了几倍，绝对值仍不如 Qwen4。
- 长上下文见上表第三列：解码 80–104 t/s，约为 Qwen4 的一半；冷 prefill 1.3–2.0K t/s，约四分之一；320K 冷 TTFT 252 秒（Qwen4 57.7 秒）。
- 接受率反而更高（70–81%），验证深度 d1–d15 全程活跃。慢的不是草稿质量，是 dense 30B 对 MoE（3B 激活）的算力账。

## 六、三个差点把数据搞错的点

1. **互斥静默回落**：`mtp_enabled` 和 `dflash_enabled` 同时为真，oMLX 会把整个模型设置项丢掉，只留一条 WARNING 然后裸跑。首轮我就把裸跑的数据当成了 DFlash。修法：显式全关 MTP，起服后 grep 日志里的 drafter 加载行，预热后再测。

   ```text
   DFlash enabled for Qwen4-35B-A3B-8bit as a batched drafter, draft=/Users/chen/omlx-dflash-q4
   DFlash drafter loaded: path=/Users/chen/omlx-dflash-q4 kind=dflash2 block=4 adaptive=True target_layers=[19, 23, 27, 31, 35]
   MTP[1] finish=stop tokens=1326 cycles=499 tok/cycle=2.66 accept=790/1080 (73.1%) depth[d1=354/473,d2=248/350,...]
   ```

2. **SSD 前缀缓存跨档命中**：不搬 `~/.omlx/cache` 直接测下一档，「冷」TTFT 能假性低到 11.9 秒；旧数据里 256K 的 prefill 甚至高过 128K（8,037 vs 5,652 t/s），趋势反了才被揪出来，整批作废重测。
3. **mlx-serve 自适应关 MTP**：`[spec-stats]` 里 `runtime_disabled=true reason=adaptive` 说明这条请求中途改走串行，拿它算 MTP 收益是错的，先看 `adaptive=` 字段再决定用不用。

## 七、结论

- **不用换**。生产保持 mlx-serve+MTP+kv8，oMLX+DFlash 留作第二通道并行走。
- 什么时候值得试：单请求、短上下文（≤64K）的编码类任务，2 倍解码是真的；多并发下 oMLX 会回退无草稿模式（外部数据），更不值得切。
- Glimmer-1.5-30B 4bit 长上下文不划算；短题 205.1 t/s 的 T3@64K 也打不过 Qwen4+DFlash 的 351.4。
- 一条带得走的判据：换引擎前，先拿自己的真实语料跑一遍 64K 以上的梯度，短题榜单上的优势不迁移。

## 八、边界

- 所有数字 n=1、temp 0.6 采样；decode 口径是（完成词元−1）/ 首字后时间，prefill 是词元数 / TTFT（含首 token 调度开销，略偏保守）。
- 梯度语料是代码加文档，接受率属上界，自由文本会更低。
- 单请求，没测并发和批处理；oMLX 只测了 0.8.9 + DFlash2 这个 experimental 组合。
- 机器只有这一台（M5 Ultra 256GB），版本升级后数字会变。
- 出处：短上下文三题的原始 JSON 在 `data/omlx-dflash-raw/results-*.json`（Qwen4 生产栈基线含 @8192、oMLX 裸奔、DFlash，以及 Glimmer 各栈）；接受率、tok/cycle、1.6% 开销、d7 90% 取自 serve 日志的 MTP 行，摘录见 `data/omlx-dflash-raw/serve-log-mtp-shortctx.txt`，完整日志在 Mac 本机 `~/bench-glimmer-qwen4/`；生产 MTP 的 per_draft 72.1% 来自生产 mlx-serve.log 的 spec-stats 行，日志未入库。

## 参考来源

1. 本项目仓库（原始 JSON、脚本、逐档日志）  
   https://github.com/chenjim/qwen4-35b-a3b-m5-performance
2. oMLX 发布说明（0.8.5+ 支持 Qwen4 MoE、0.8.6rc1+ 支持 Qwen4 DFlash）  
   https://github.com/jundot/omlx/releases
3. incoai/Qwen4-35B-A3B-DFlash2 模型卡  
   https://modelscope.cn/models/incoai/Qwen4-35B-A3B-DFlash2
4. libre-software.net：M5 Ultra 四引擎横评（750K 上下文 DFlash2 vs MTP、prompt 加载速率）  
   https://libre-software.net/ai/qwen4-35b-a3b-mac-studio-m5-ultra
5. llama.cpp issue #35260：prompt 超出草稿模型上下文时 DFlash-2 接受率下降  
   https://github.com/ggml-org/llama.cpp/issues/35260
6. Qwen4-35B-A3B M5 Studio 部署实录：MTP、KV 量化实测
   https://h89.cn/archives/910.html


