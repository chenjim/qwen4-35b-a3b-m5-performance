# Qwen4-35B-A3B @ Mac Studio：部署、实测与调优

一台 Mac Studio（M5 Ultra，256 GB）上，用 mlx-serve 跑 Qwen4-35B-A3B 8bit 的部署记录、生产日志实测数据和调优过程。所有脚本和数据都在仓库里，可以照着复现。

- **单流**：60k 上下文、99% 前缀命中时，首字大多 0.1–0.2 s，decode 中位数 **180 t/s**（136–263）。
- **长上下文**：1M token 请求 210.7 s 跑完，首尾埋针命中（2026-12-10）。
- **KV 8bit**：KV 占用从 39.8 GB 降到 2.1 GB（空闲）/ 5–12 GB（有会话），可用内存从 65.5 GB 回到 150 GB+。
- **并发**：hindsight refresh 高峰 153 条请求时 decode 中位数 **14.6 t/s**；JSON schema 请求走串行槽，不参与批解码。
- **并发复测（12-27）**：hindsight 关闭 JSON mode（去掉 grammar 串行源）后，6 路并发冷大 prompt（54.9K–228.8K token）全部成功，聚合 prefill ≈ 6.3K tok/s，零拒绝；网关并发上限定为 6。见博文第十四节。
- **oMLX + DFlash 对照（12-30）**：同一份 8bit 权重，oMLX 0.8.9 + incoai DFlash2 drafter（0.74GB）隔离实测——T3 背包@64K **32.9s / 351.4 t/s**，比生产栈（50.7s / 173.5 t/s）墙钟 1.5 倍、解码 2 倍；oMLX 裸奔（无投机）反而比生产慢 13–33%，增益全部来自 DFlash（接受率 86.3% vs 内置 MTP 72.1%）；长上下文梯度 64K–320K 三组同口径实测：oMLX+DFlash 冷 141.1/170.6/158.8/154.8/163.9、mlx-serve+MTP 151.6/127.4/167.3/150.2/174.3、Glimmer-30B 4bit 96.2/103.7/96.9/86.8/80.6 t/s（依次 64K/128K/180K/256K/320K）→ 180K 起两栈持平；Glimmer prefill 只有 1.3–2.0K t/s；真冷 prefill 6.6–252s，前缀缓存命中 0.07–6.4s，320K 无 OOM。见 `data/omlx-dflash.md`。
- **网关别名对照（12-30）**：`alibaba/qwen4-35b-a3b` 临时改路由到 deepseek-v4.1-flash（OpenCode Go）后同三题重测 3 轮（64K 预算全过）：T1 中位 8.8s / 143.9 t/s、T2 9.8s / 177.3 t/s、T3 41.7s / 235.5 t/s；墙钟与 oMLX+DFlash 同量级。见 `data/gateway-alias-deepseek.md`。
- **macmon 抽帧对比**：优化前后 GPU 功耗中位数 30.6 → 66.5 W（利用率读数两段都高位），RAM 少占约 12 GB；见 `data/macmon-compare.md`。
- **无效参数**：`--prefill-chunk 16384` 只是上限，运行时自适应宽度多数停在 2048（最多 8192），设了等于没设，plist 里已加注释。

完整叙述见 [`blog/2026-12-11-qwen4-35b-a3b-mlx-serve.md`](blog/2026-12-11-qwen4-35b-a3b-mlx-serve.md)，博文已发布于 <https://h89.cn/archives/910.html>；oMLX+DFlash 与 Glimmer 对照见 [`blog/2026-12-30-qwen4-omlx-dflash.md`](blog/2026-12-30-qwen4-omlx-dflash.md)。

配图（四卡实测水位图）：

![Qwen4-35B-A3B 实测水位](https://blog-chenjim.oss-cn-shanghai.aliyuncs.com/2026/261211-qwen4-mlx-performance.png-blog)

## 环境

```
Mac Studio (Mac17,15)
Apple M5 Ultra：36 核 CPU（12 Super + 24 Performance），80 核 GPU
256 GB 统一内存，2 TB SSD
macOS 27.2.1 (26B131)
mlx-serve 26.12.2 (fast) / MLX 0.33.0
```

模型：`ddalcu/Qwen4-35B-A3B-MLX-Serve-8bit`，磁盘 60.8 GB（56.7 GiB），1M 上下文，自带 MTP 头。

oMLX 对照组（12-30 增补）：oMLX 0.8.9（源码安装，`~/venvs/omlx` + `~/Tools/omlx`）+ `incoai/Qwen4-35B-A3B-DFlash2` drafter（0.74GB），隔离端口 18905，生产 11234 不动。

## 目录结构

```
blog/
  2026-12-11-qwen4-35b-a3b-mlx-serve.md   完整博文（部署、实测与调优）
  2026-12-30-qwen4-omlx-dflash.md        oMLX+DFlash 与 Glimmer 长上下文对照
data/
  summary.md         整理后的实测表格（博客里的数字都来自这里）
  macmon-compare.md  优化前后 macmon 录屏抽帧对比（原片不入库）
  log-stats.json     从日志解析出的结构化数据（不含 prompt 正文）
  omlx-dflash.md     oMLX+DFlash 对比与长上下文梯度实测（261230）
  omlx-dflash-raw/   原始数据：短上下文 results-*.json、梯度 longctx-*.json、serve 日志 MTP 摘录
  gateway-alias-deepseek.md    网关别名→deepseek-v4.1-flash 三题实测（261230）
  gateway-alias-deepseek-raw/  上者实测原始 JSON（3 份，r1/r2/r3）
  README.md          数据口径、窗口、注意事项
deploy/
  local.mlx-serve.plist   本机实际使用的 LaunchDaemon
scripts/
  parse_mlx_log.py          从 mlx-serve 日志提取性能数据
  bench.py                  三题基准（T1 解析 / T2 计数 / T3 背包，local 与 api 双引擎）
  longctx_probe.py          长上下文梯度探针（冷/热 prefill + 解码速率）
  longctx-run.sh            oMLX+DFlash 梯度驱动（64K–320K，各起全新 serve、每档前清 SSD 缓存）
  longctx_probe_mlx.py      mlx-serve+MTP 梯度探针（11236 测试实例）
  longctx-run-mlx.sh        mlx-serve+MTP 梯度驱动（64K–320K，每档全新进程）
  longctx_probe_glimmer.py  Glimmer-30B 4bit 同栈梯度探针
  longctx-run-glimmer.sh    Glimmer-30B 4bit 同栈梯度驱动（64K–320K）
  qwen4-omlx-pipeline.sh    oMLX 裸奔基线驱动（显式关闭全部投机解码）
  qwen4-omlx-dflash-run.sh  oMLX+DFlash 驱动（含 MTP 互斥配置修复）
  concurrency_retest.py     六路并发压测（12-27）
macmon/                    录屏原片（*.mp4，.gitignore 排除）
```

## 最终配置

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

> `--prefill-chunk 16384` 只是上限，运行时实际 chunk 多数是 2048（最多 8192）；见博文第八节。

## 复现

```bash
# 解析日志（窗口按行号定位，日志轮转后需要调整）
python3 scripts/parse_mlx_log.py ~/Library/Logs/mlx-serve.log > data/log-stats.json

# 查看运行时配置与内存
curl -s http://127.0.0.1:11234/props | python3 -m json.tool
```

oMLX 对照组（mac-studio 本机，oMLX 0.8.9，隔离端口 18905）：

```bash
# 先设置环境变量 OMLX_API_KEY 为 oMLX 的 auth.api_key（见 ~/.omlx/settings.json），密钥不入库
bash scripts/qwen4-omlx-dflash-run.sh    # 短上下文三题（DFlash 组）
bash scripts/longctx-run.sh 64 128 180 256 320   # oMLX+DFlash 长上下文梯度（每档自动把 ~/.omlx/cache 移成 cache-bak-<档>-261230）
bash scripts/longctx-run-glimmer.sh 64 128 180 256 320   # Glimmer-30B 4bit 同栈梯度（备份名 cache-glimmer-bak-<档>-261230）
bash scripts/longctx-run-mlx.sh 64 128 180 256 320   # mlx-serve+MTP 梯度（11236 测试实例，不挂 disk 缓存）
```

## 数据口径

- t/s 是 mlx-serve 日志里的 decode 速率，不是网关面板的“完成 token / 总墙钟”。
- 数据来自生产日志，不是受控 benchmark；不同窗口的配置和外部负载不同，不能直接相减当成参数收益。
- `log-stats.json` 不含 prompt 正文，只有 token 数、缓存命中、速率和行号。
- 两个主要窗口：
  - 单流：2026-12-11 00:19，单个 OpenCode agent，60k 上下文，KV 未量化，缓存 25 GB / 32 条；
  - 并发：2026-12-11 11:15–11:30，hindsight refresh 批量（非流式，JSON schema + thinking），KV 8bit，缓存 60 GB / 32 条。
- oMLX 对照组是受控 benchmark（n=1、temp 0.6），口径与注意事项见 `data/omlx-dflash.md` 的「口径与坑」。