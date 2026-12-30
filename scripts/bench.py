#!/usr/bin/env python3
"""Muse Glimmer 1.5 vs Qwen4-35B-A3B 隔离基准
3 个可验证任务：表达式解析器(代码) / 16位二进制串计数(组合) / 0-1背包(优化)。
真值全部由脚本独立计算（参考实现/暴力枚举/DP），不依赖模型自述。
api 模式:   python3 bench.py --engine api --name qwen4 --base http://127.0.0.1:11236/v1
local 模式: <glimmer-venv>/bin/python bench.py --engine local --name glimmer --model-path <模型目录>
api 模式可用 --model 固定请求的模型名（网关 /models 返回多模型时）、BENCH_API_KEY 环境变量带 key。
"""
import argparse, json, os, re, subprocess, sys, tempfile, time
import urllib.request

TEMP, TOP_P, MAXTOK = 0.6, 0.9, 3072
FINAL_RE = re.compile(r"FINAL\s*[:：]\s*(-?\d+)")
OUT_DIR = os.environ.get("BENCH_OUT_DIR") or os.path.expanduser("~/bench-glimmer-qwen4")

# ---------- T1 表达式解析器 ----------
T1_PROMPT = (
    "实现一个 Python 函数 eval_expr(s: str) -> int，计算整数表达式字符串。规则：\n"
    "1. 支持非负整数字面量、+ - * / 四个二元运算符、括号、一元负号（如 -3、-(-2)、2*-(3)）；\n"
    "2. / 是向零截断的整除：7/2=3、-7/2=-3、7/-2=-3；同级运算符从左到右结合，如 100/7/2 即 (100/7)/2；\n"
    "3. 字符串中可能出现空格，需忽略；\n"
    "4. 禁止使用 eval、exec、ast 模块及文件/网络操作，必须自己实现词法分析与解析。\n"
    "示例：eval_expr('2+3*4')==14，eval_expr('-7/2')==-3，eval_expr('(2+3)*4')==20，eval_expr('10-2*3')==4。\n"
    "请把完整代码放在一个 ```python 代码块中输出（只含 eval_expr 的定义，不要附测试代码）。"
)

REF_AND_TEST_TEMPLATE = '''
import re as _re
def _cdiv(a, b):
    q = abs(a) // abs(b)
    return q if (a < 0) == (b < 0) else -q
def ref_eval(s):
    toks = _re.findall(r"\\d+|[-+*/()]", s)
    i = 0
    def peek():
        return toks[i] if i < len(toks) else None
    def eat():
        nonlocal i
        t = toks[i]; i += 1; return t
    def p_expr():
        v = p_term()
        while peek() in ("+", "-"):
            op = eat(); r = p_term()
            v = v + r if op == "+" else v - r
        return v
    def p_term():
        v = p_factor()
        while peek() in ("*", "/"):
            op = eat(); r = p_factor()
            v = v * r if op == "*" else _cdiv(v, r)
        return v
    def p_factor():
        if peek() == "-":
            eat(); return -p_factor()
        if peek() == "+":
            eat(); return p_factor()
        if peek() == "(":
            eat(); v = p_expr()
            if peek() == ")":
                eat()
            return v
        t = eat()
        return int(t) if t and t.isdigit() else 0
    return p_expr()

CASES = [
    "1+2*3", "(1+2)*3", "100/7/2", "-7/2", "7/-2", "-(-2)",
    " 12 - 3*4 + 2 ", "((8/3)*(3/2))", "2*(3+4)-10/4", "-14/3",
    "1000/(7*11)", "-(3-1)*5/2", "(1-2)*(3-4)", "2*-(3)", "7/2/2*3",
]
bad = 0
for c in CASES:
    exp = ref_eval(c)
    try:
        got = eval_expr(c)
    except Exception as e:
        print("FAIL", repr(c), "exception", repr(e)); bad += 1; continue
    if got != exp:
        print("FAIL", repr(c), "expected", exp, "got", got); bad += 1
print("RESULT", len(CASES) - bad, len(CASES))
'''

def run_t1(content):
    blocks = re.findall(r"```python\s*\n(.*?)```", content, re.S)
    if not blocks:
        return False, "无 python 代码块"
    code = blocks[-1]
    if re.search(r"\b(exec|eval)\s*\(|\bimport\s+(os|sys|subprocess|socket|ast)\b|\bopen\s*\(", code):
        return False, "含禁用构造(eval/exec/import os 等)"
    runner = code + "\n" + REF_AND_TEST_TEMPLATE
    fd, path = tempfile.mkstemp(suffix=".py")
    with os.fdopen(fd, "w") as f:
        f.write(runner)
    try:
        try:
            r = subprocess.run([sys.executable, path], capture_output=True, text=True, timeout=30)
        except subprocess.TimeoutExpired:
            return False, "执行超时(30s)"
        lines = [l for l in (r.stdout or "").splitlines() if l.startswith("RESULT")]
        if lines and lines[-1] == "RESULT 15 15":
            return True, "15/15 通过"
        tail = ((r.stdout or "") + (r.stderr or "")).strip()
        return False, tail[-200:] or "无输出"
    finally:
        os.unlink(path)

# ---------- T2 组合计数 ----------
T2_PROMPT = ("共有多少个 16 位二进制串（允许前导零），满足任意位置不出现两个连续的 1、"
             "也不出现三个连续的 0？请一步步推算，并在回复的最后单独一行按此格式输出：FINAL: 数字")

def gt_t2():
    cnt = 0
    for m in range(1 << 16):
        s = format(m, "016b")
        if "11" not in s and "000" not in s:
            cnt += 1
    return cnt

# ---------- T3 0-1 背包 ----------
T3_ITEMS = [(3, 4), (5, 5), (2, 3), (7, 7), (4, 4), (6, 6),
            (1, 2), (8, 9), (3, 5), (9, 8), (2, 4), (5, 3)]
T3_CAP = 30

def gt_t3():
    dp = [0] * (T3_CAP + 1)
    for w, v in T3_ITEMS:
        for c in range(T3_CAP, w - 1, -1):
            if dp[c - w] + v > dp[c]:
                dp[c] = dp[c - w] + v
    return dp[T3_CAP]

T3_PROMPT = ("0-1 背包问题：12 件物品，编号:重量/价值——"
             + "、".join("%d:%d/%d" % (i + 1, w, v) for i, (w, v) in enumerate(T3_ITEMS))
             + "，容量 %d，每件最多取一次，求能装入的最大总价值。请一步步推算，" % T3_CAP
             + "并在回复的最后单独一行按此格式输出：FINAL: 数字")

def verify_number(content, gt):
    ms = FINAL_RE.findall(content)
    if not ms:
        return False, "无 FINAL 行(可能截断)"
    val = int(ms[-1])
    return val == gt, "FINAL=%d 真值=%d" % (val, gt)

GT2, GT3 = gt_t2(), gt_t3()
TASKS = [
    {"id": "T1-表达式解析", "prompt": T1_PROMPT, "verify": run_t1},
    {"id": "T2-二进制串计数", "prompt": T2_PROMPT, "verify": lambda c: verify_number(c, GT2)},
    {"id": "T3-01背包", "prompt": T3_PROMPT, "verify": lambda c: verify_number(c, GT3)},
]

# ---------- 引擎 ----------
def http_json(url, payload=None, timeout=900):
    data = json.dumps(payload).encode() if payload is not None else None
    # 网关会把客户端 UA 透传上游，OpenCode Go 对 Python-urllib 默认 UA 回 403，这里固定一个正常 UA
    headers = {"Content-Type": "application/json", "User-Agent": "bench.py/1.0"}
    _k = os.environ.get("BENCH_API_KEY")
    if _k:
        headers["Authorization"] = "Bearer " + _k
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())

def save(name, model, mode, base, results, extra=None):
    os.makedirs(OUT_DIR, exist_ok=True)
    p = os.path.join(OUT_DIR, "results-%s.json" % name)
    doc = {"name": name, "model": model, "mode": mode, "endpoint": base,
           "temp": TEMP, "top_p": TOP_P, "max_tokens": MAXTOK,
           "gt": {"T2": GT2, "T3": GT3}, "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
           "results": results}
    if extra:
        doc.update(extra)
    with open(p, "w") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    print("saved", p, flush=True)

def run_api(name, base, model=None):
    if model:
        model_id = model
        print("[%s] model=%s (pinned)" % (name, model_id), flush=True)
    else:
        models = http_json(base + "/models")
        model_id = models["data"][0]["id"]
        print("[%s] model=%s" % (name, model_id), flush=True)
    results = []
    for t in TASKS:
        t0 = time.time()
        d = http_json(base + "/chat/completions", {
            "model": model_id,
            "messages": [{"role": "user", "content": t["prompt"]}],
            "temperature": TEMP, "top_p": TOP_P, "max_tokens": MAXTOK,
        })
        dt = time.time() - t0
        ch = d["choices"][0]
        msg = ch["message"]
        content = (msg.get("reasoning_content") or "") + "\n" + (msg.get("content") or "")
        usage = d.get("usage") or {}
        ok, detail = t["verify"](content)
        ct = usage.get("completion_tokens")
        results.append({"task": t["id"], "ok": ok, "detail": str(detail)[:200],
                        "wall_s": round(dt, 1), "finish": ch.get("finish_reason"),
                        "prompt_tokens": usage.get("prompt_tokens"),
                        "completion_tokens": ct,
                        "tok_per_s": round(ct / dt, 1) if ct and dt > 0 else None,
                        "answer_tail": content[-200:]})
        print("[%s] %s ok=%s wall=%.1fs ct=%s | %s" % (name, t["id"], ok, dt, ct, str(detail)[:60]), flush=True)
    save(name, model_id, "api", base, results)

def run_local(name, path):
    from mlx_lm import load, generate
    from mlx_lm.sample_utils import make_sampler
    import mlx_lm
    t0 = time.time()
    model, tok = load(path)
    load_s = round(time.time() - t0, 1)
    print("[%s] loaded in %ss (mlx-lm %s)" % (name, load_s, mlx_lm.__version__), flush=True)
    sampler = make_sampler(temp=TEMP, top_p=TOP_P)
    results = []
    for t in TASKS:
        prompt = tok.apply_chat_template([{"role": "user", "content": t["prompt"]}],
                                         tokenize=False, add_generation_prompt=True)
        pt = len(tok.encode(prompt))
        t0 = time.time()
        out = generate(model, tok, prompt=prompt, max_tokens=MAXTOK, sampler=sampler, verbose=False)
        dt = time.time() - t0
        ct = len(tok.encode(out))
        ok, detail = t["verify"](out)
        results.append({"task": t["id"], "ok": ok, "detail": str(detail)[:200],
                        "wall_s": round(dt, 1),
                        "prompt_tokens": pt, "completion_tokens": ct,
                        "tok_per_s": round(ct / dt, 1) if dt > 0 else None,
                        "answer_tail": out[-200:]})
        print("[%s] %s ok=%s wall=%.1fs ct=%d | %s" % (name, t["id"], ok, dt, ct, str(detail)[:60]), flush=True)
    save(name, path, "local", "mlx-lm", results, {"load_s": load_s})

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=["api", "local"], required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--base")
    ap.add_argument("--model")
    ap.add_argument("--model-path")
    ap.add_argument("--max-tok", type=int, default=MAXTOK)
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    MAXTOK = a.max_tok
    if a.only:
        TASKS[:] = [t for t in TASKS if t["id"].startswith(a.only)]
    if a.engine == "api":
        run_api(a.name, a.base, a.model)
    else:
        run_local(a.name, a.model_path)