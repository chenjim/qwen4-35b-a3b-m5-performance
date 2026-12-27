# 六路并发压测脚本（2026-12-27 复测用，博文第十四节 / data/summary.md 窗口 C）
#
# 用法（在 NAS 上运行，需要能只读访问 new-api 的 SQLite 库取 token）：
#   python3 concurrency_retest.py [SEED_BASE]
#   SEED_BASE 默认 50000（= 2026-12-27 第 3 轮冷启数据的种子）；
#   换 SEED_BASE 重跑 = 全新填充词 = 冷 prefill；用同种子重跑 = 命中前缀缓存（热路径）。
#
# 每路独立随机种子避免路间前缀复用；barrier 同发 6 路；
# prompt 为随机英文填充词（TOK_PER_WORD=1.093 为校准值），completion 只要一个 "OK"，
# 因此测的是 prefill 路径。结果打印到 stdout，起止 epoch 写 /tmp/opencode/test_result_epoch.txt。
import json, time, random, threading, sqlite3, urllib.request, sys

con = sqlite3.connect('file:/vol1/1000/Tools/llm.QuantumNous.new-api/data/one-api.db?mode=ro', uri=True)
KEY = con.execute("SELECT key FROM tokens WHERE id=1").fetchone()[0]  # fn-oc token，只读使用，不落盘
GATEWAY = 'http://192.168.31.165:49349/v1/chat/completions'
MODEL = 'alibaba/qwen4-35b-a3b'
TARGETS = [60_000, 100_000, 120_000, 140_000, 180_000, 250_000]
TOK_PER_WORD = 1.093   # 校准值：328 tokens / 300 词
MAX_GEN = 512
TIMEOUT = 2400
SEED_BASE = int(sys.argv[1]) if len(sys.argv) > 1 else 50000

WORDS = ("time water year right down out day get up make can go about new old one two long look here see way "
         "most thing many some then than other such only over first own also back after use two how our work "
         "world school still try last asked need take get come go could make like thing through because people "
         "my man me out very just know day take get come go think make eye look come over want about several "
         "give well even part listen sign known for every light something apart said help start cannot turn why "
         "show town entire kind hold certain run past great quiet sound done little floor once enough plan bring "
         "near interesting build happen speak serve meet road sun early about beneath mountain east rock order "
         "put far sea draw clean rear land side off air plant learn land spread center raise carry town river "
         "store red push came south natural century nor paper space sound heard best ago event hour entire "
         "friend shut earth cause cause motion able system why town fire follow come act light thought went went "
         "oil wind money ship cross difficult place hundred morning well yes part half side head place advance "
         "tell face cloth stand supper back month large join peace visit line line talk front lead watch real "
         "sure eat smile answer speak sleep continue sort sort arrive similar dress plant morning better true "
         "half wash would rather talk keep lock hold talk glad shock walk story save taller fact never fair "
         "paper moon story write buy pull snow train state record gold feed took spring looked hoped river "
         "nation country heard snow white spring paper moon month heart country hope song blue ice fresh stone "
         "organ silver pocket jacket plastic routine system garden journey nation country garden journey system "
         "system journey nation country garden garden journey nation nation garden garden system system journey "
         "nation country garden journey system nation country garden system nation country garden journey "
         "system nation country garden journey system").split()

barrier = threading.Barrier(len(TARGETS))
results = [None] * len(TARGETS)

def worker(idx, target):
    rng = random.Random(SEED_BASE + idx * 997)     # 每路独立随机序列，避免互为前缀缓存
    n_words = int(target / TOK_PER_WORD)
    filler = ' '.join(rng.choice(WORDS) for _ in range(n_words))
    content = filler + "\n请只回答：OK"
    body = json.dumps({"model": MODEL,
                       "messages": [{"role": "user", "content": content}],
                       "max_tokens": MAX_GEN, "stream": False, "temperature": 0}).encode()
    req = urllib.request.Request(GATEWAY, data=body,
                                 headers={"Content-Type": "application/json",
                                          "Authorization": f"Bearer {KEY}"})
    barrier.wait()                                 # 6 路同时出发
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            resp = json.loads(r.read())
        t1 = time.time()
        u = resp.get('usage', {})
        results[idx] = {"target": target, "chars": len(content), "words": n_words,
                        "status": "ok", "t0": t0, "t1": t1, "elapsed": round(t1 - t0, 1),
                        "prompt_tokens": u.get("prompt_tokens"),
                        "completion_tokens": u.get("completion_tokens"),
                        "cached_tokens": (u.get("prompt_tokens_details") or {}).get("cached_tokens"),
                        "reply": (resp["choices"][0]["message"].get("content") or "")[:30]}
    except Exception as e:
        t1 = time.time()
        results[idx] = {"target": target, "chars": len(content), "status": f"error: {e}",
                        "t0": t0, "t1": t1, "elapsed": round(t1 - t0, 1)}
    print(f"[{time.strftime('%H:%M:%S')}] 完成 target={target//1000}K -> {results[idx]}", flush=True)

threads = [threading.Thread(target=worker, args=(i, t)) for i, t in enumerate(TARGETS)]
start_epoch = int(time.time())
print(f"TEST_START_EPOCH {start_epoch} {time.strftime('%F %T')}", flush=True)
for t in threads: t.start()
for t in threads: t.join()
end_epoch = int(time.time())
print(f"TEST_END_EPOCH {end_epoch} {time.strftime('%F %T')}", flush=True)

print("\n== 汇总 ==")
print(f"{'目标':>8} {'实际prompt':>10} {'completion':>10} {'cached':>8} {'耗时s':>8}")
for r in results:
    if r and r["status"] == "ok":
        print(f"{r['target']//1000:>6}K {r['prompt_tokens']:>10} {r['completion_tokens']:>10} "
              f"{str(r['cached_tokens']):>8} {r['elapsed']:>8}")
    else:
        print(f"{r['target']//1000 if r else '?':>6}K  {r['status'] if r else 'no result'}")
with open('/tmp/opencode/test_result_epoch.txt', 'w') as f:
    f.write(f"{start_epoch} {end_epoch}\n")
