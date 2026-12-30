# 网关别名实测：alibaba/qwen4-35b-a3b → deepseek-v4.1-flash（261230）

网关 tok.h89.cn 的模型名 `alibaba/qwen4-35b-a3b` 原先经渠道 #4（`Mac-Qwen4-35b-a3b`，priority 100）打到本机 Mac Studio 的 Qwen4 生产实例（:11234），影响测试结果；261230 晚临时改路由：从 #4 摘除该别名（models / model_mapping / abilities 三层），只留渠道 #11 `Opencode-Go-QwenAlias`（priority 50，OpenCode Go 上游，映射 → `deepseek-v4.1-flash`）。改完按同三题基准重测，作为「别名实际后端」对照记录。

## 环境与配置

- 端点：`https://tok.h89.cn/v1`，model=`alibaba/qwen4-35b-a3b`（网关别名 → deepseek-v4.1-flash，OpenCode Go）
- 基准：`scripts/bench.py` 三题（T1 表达式解析 15 用例 / T2 二进制串计数真值 151 / T3 0-1 背包真值 38），temp 0.6 / top_p 0.9，**max_tokens 65536**（T3 思考链长，需要大预算）
- 3 轮 full（T1/T2/T3 各 3 次）；key 走 `BENCH_API_KEY` 环境变量（不入库）
- 调用：`python3 scripts/bench.py --engine api --name deepseek-v4.1-flash-gateway-r1 --base https://tok.h89.cn/v1 --model alibaba/qwen4-35b-a3b --max-tok 65536`

## 三题 × 3 轮（n=3，各轮独立）

| 题 | 轮1 | 轮2 | 轮3 | 通过 |
|---|---|---|---|---|
| T1 表达式解析 | ✅ 8.8s / 1250ct / 141.3 t/s | ✅ 9.7s / 1399ct / 143.9 | ✅ 8.5s / 1307ct / 153.1 | 3/3 |
| T2 二进制串计数 | ✅ 10.0s / 1586ct / 159.2 | ✅ 9.8s / 1737ct / 177.3 | ✅ 9.4s / 1756ct / 186.6 | 3/3 |
| T3 背包 | ✅ 13.5s / 2135ct / 158.6 | ✅ 41.7s / 9827ct / 235.5 | ✅ 43.5s / 10300ct / 236.5 | 3/3 |

中位：T1 8.8s / 143.9 t/s；T2 9.8s / 177.3 t/s；T3 41.7s / 235.5 t/s（词元 2135–10300，采样轨迹差）。

## 与本地栈同表对照

| 栈 | T1 | T2 | T3@64K |
|---|---|---|---|
| 生产 mlx-serve+MTP+kv8（:11236） | ✅ 12.9s / 2219ct / 172.2 | ✅ 10.2s / 2410ct / 235.2 | ✅ 50.7s / 8798ct / 173.5 |
| oMLX 裸奔 | ✅ 40.7s / 2205ct / 54.2（冷） | ✅ 18.2s / 2885ct / 158.4 | ✅ 142.3s / 21455ct / 150.8 |
| oMLX+DFlash | ✅ 9.8s / 2083ct / 212.3 | ✅ 8.5s / 3046ct / 357.7 | ✅ 32.9s / 11553ct / 351.4 |
| **deepseek-v4.1-flash（网关别名）** | ✅ 8.8s / 1307ct / 143.9（中位） | ✅ 9.8s / 1737ct / 177.3（中位） | ✅ 41.7s / 9827ct / 235.5（中位） |

## 要点

- 三题 × 3 轮全对。墙钟中位：T1 8.8s、T2 9.8s、T3 41.7s。
- T3 词元方差大（2135–10300）：r1 思考 2135 词元即答完（13.5s），r2/r3 思考 ~10K（41–44s），temp 0.6 采样轨迹差所致——单轮数字不宜单独引用。
- 墙钟与 oMLX+DFlash 同量级（T1 8.8 vs 9.8s、T2 9.8 vs 8.5s、T3 41.7 vs 32.9s）；tok/s 低于本地栈（143.9/177.3/235.5 vs 212.3/357.7/351.4），完成词元数也更少（T1 1307 vs 2083、T2 1737 vs 3046、T3 9827 vs 11553）。
- 本行记录是「网关别名当前实际后端」，不是 Mac 硬件性能；该路由为 261230 临时状态。

## 口径与坑

- n=1/轮、temp 0.6：3 轮波动明显，单轮数字不宜单独引用。
- max_tokens 统一 65536：T3 思考链较长，缩小预算会中途截断（这条题不能拿小预算的结果说话）。
- **UA 坑**：网关会把客户端 UA 透传上游，OpenCode Go 对 `Python-urllib/*` 默认 UA 回 403（body:`bad_response_status_code`）——bench.py 已固定 `User-Agent: bench.py/1.0`，curl 默认 UA 不受影响。
- 网关 `/models` 返回多模型，bench.py 需用 `--model` 固定别名（不指定时取列表第一个）。

## 原始数据

- `data/gateway-alias-deepseek-raw/`：results-deepseek-v4.1-flash-gateway-r1.json、-r2.json、-r3.json（三轮，max_tokens 65536）
