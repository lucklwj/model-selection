#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批量调用：把 testset.csv 并发投给多个模型，落 results.jsonl。

只走 OpenAI 兼容端点（/chat/completions），国产厂商的百炼、方舟、智谱、Moonshot、
DeepSeek 都提供兼容入口，改 base_url 与 model_id 即可。

用法：
    python run_eval.py --models models.json --testset 04-testset.csv \
        --out 04-results.jsonl --runs 1 --workers 5
    python run_eval.py ... --dry-run          # 只校验配置与请求体，不真调

    python run_eval.py ... --stream           # 顺带测首字延迟 TTFT

models.json:
[
  {"code":"A","name":"qwen3.7-plus","base_url":"https://dashscope.aliyuncs.com/compatible-mode/v1",
   "api_key_env":"DASHSCOPE_API_KEY","model_id":"qwen3.7-plus-2026-05-26"},
  {"code":"C","name":"glm-4.6v","base_url":"https://open.bigmodel.cn/api/paas/v4",
   "api_key_env":"ZHIPU_API_KEY","model_id":"glm-4.6v"}
]

testset.csv 列：
    case_id,dimension,image_path,system_prompt,user_prompt,note
    image_path 为空表示纯文本用例；system_prompt 为空则用 --system-file 指定的公共提示。

铁律：缺 key 直接退出，不降级、不跳过、不用公开数据顶替。
"""

import argparse
import base64
import csv
import json
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".webp": "image/webp", ".bmp": "image/bmp"}


def load_models(path):
    models = json.loads(Path(path).read_text(encoding="utf-8"))
    if not models:
        sys.exit("models.json 为空")
    return models


def load_testset(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    need = {"case_id", "user_prompt"}
    if not need.issubset(rows[0].keys()):
        sys.exit(f"testset 缺少必需列：{need - set(rows[0].keys())}")
    return rows


def check_keys(models):
    """缺 key 就退出。这是硬阻断，不允许降级。"""
    missing = []
    for m in models:
        env = m.get("api_key_env")
        if not env or not os.environ.get(env):
            missing.append(f"{m.get('code', '?')} ({m.get('name', '?')}) → 环境变量 {env}")
    if missing:
        print("缺少 API key，已停止。以下模型无法调用：", file=sys.stderr)
        for line in missing:
            print("  - " + line, file=sys.stderr)
        print("\n请设置环境变量后重跑，例如：\n  export DASHSCOPE_API_KEY=sk-xxx", file=sys.stderr)
        print("不许改用公开数据顶替实测。", file=sys.stderr)
        sys.exit(2)


def encode_image(path, allow_missing=False):
    p = Path(path)
    if not p.exists():
        if allow_missing:
            return "data:image/png;base64,<MISSING>"
        raise FileNotFoundError(f"图片不存在：{path}")
    mime = MIME.get(p.suffix.lower())
    if not mime:
        raise ValueError(f"不支持的图片格式：{p.suffix}")
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def build_payload(model, case, default_system, allow_missing=False):
    system = (case.get("system_prompt") or "").strip() or (default_system or "").strip()
    text = (case.get("user_prompt") or "").strip()

    content = [{"type": "text", "text": text}]
    img = (case.get("image_path") or "").strip()
    if img:
        content.insert(0, {"type": "image_url",
                           "image_url": {"url": encode_image(img, allow_missing)}})

    msgs = []
    if system:
        msgs.append({"role": "system", "content": system})
    msgs.append({"role": "user", "content": content})

    return {
        "model": model["model_id"],
        "messages": msgs,
        "temperature": 0.2,
        "top_p": 0.9,
        "max_tokens": 2000,
    }


def call_once(model, payload, timeout, stream):
    """单次调用。返回 (output, latency_ms, ttft_ms, usage)。"""
    url = model["base_url"].rstrip("/") + "/chat/completions"
    key = os.environ[model["api_key_env"]]
    body = dict(payload)
    if stream:
        body["stream"] = True

    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {key}"},
        method="POST",
    )

    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if not stream:
            data = json.loads(resp.read().decode("utf-8"))
            latency = (time.perf_counter() - t0) * 1000
            out = data["choices"][0]["message"]["content"]
            return out, latency, None, data.get("usage", {})

        chunks, ttft, buf = [], None, b""
        for raw in resp:
            buf += raw
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                line = line.strip()
                if not line.startswith(b"data:"):
                    continue
                payload_str = line[5:].strip()
                if payload_str == b"[DONE]":
                    break
                try:
                    obj = json.loads(payload_str)
                except json.JSONDecodeError:
                    continue
                delta = obj.get("choices", [{}])[0].get("delta", {}).get("content")
                if delta:
                    if ttft is None:
                        ttft = (time.perf_counter() - t0) * 1000
                    chunks.append(delta)
        latency = (time.perf_counter() - t0) * 1000
        return "".join(chunks), latency, ttft, {}


def run_case(model, case, run_idx, args):
    rec = {
        "case_id": case["case_id"],
        "dimension": case.get("dimension", ""),
        "model": model["code"],
        "model_id": model["model_id"],
        "run": run_idx,
        "output": "",
        "error": "",
        "latency_ms": None,
        "ttft_ms": None,
        "usage": {},
    }
    try:
        payload = build_payload(model, case, args.default_system)
    except Exception as e:
        rec["error"] = f"build: {type(e).__name__}: {e}"
        return rec

    for attempt in range(args.retries):
        try:
            out, lat, ttft, usage = call_once(model, payload, args.timeout, args.stream)
            rec.update(output=out, latency_ms=round(lat, 1),
                       ttft_ms=None if ttft is None else round(ttft, 1),
                       usage=usage)
            return rec
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "ignore")[:300]
            rec["error"] = f"HTTP {e.code}: {detail}"
            if e.code not in (429, 500, 502, 503, 504):
                return rec
        except Exception as e:
            rec["error"] = f"{type(e).__name__}: {e}"
        if attempt < args.retries - 1:
            time.sleep(2 ** attempt)
    return rec


def main():
    ap = argparse.ArgumentParser(description="批量模型调用")
    ap.add_argument("--models", required=True)
    ap.add_argument("--testset", required=True)
    ap.add_argument("--out", default="04-results.jsonl")
    ap.add_argument("--system-file", default="", help="公共 system prompt 文件")
    ap.add_argument("--runs", type=int, default=1, help="每条用例重复次数（STEP05 用 3）")
    ap.add_argument("--workers", type=int, default=5)
    ap.add_argument("--timeout", type=int, default=120)
    ap.add_argument("--retries", type=int, default=3)
    ap.add_argument("--stream", action="store_true", help="流式调用并记录首字延迟")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if args.system_file:
        args.default_system = Path(args.system_file).read_text(encoding="utf-8")
    else:
        args.default_system = ""

    models = load_models(args.models)
    testset = load_testset(args.testset)

    if args.dry_run:
        missing = [c["case_id"] for c in testset
                   if (c.get("image_path") or "").strip()
                   and not Path(c["image_path"].strip()).exists()]
        print(f"模型 {len(models)} 个，用例 {len(testset)} 条，每条跑 {args.runs} 次，"
              f"预计 {len(models) * len(testset) * args.runs} 次调用")
        for m in models:
            print(f"  {m['code']:<3} {m['model_id']:<40} {m['base_url']}")
        sample = build_payload(models[0], testset[0], args.default_system, allow_missing=True)
        has_img = any(c["type"] == "image_url" for c in sample["messages"][-1]["content"])
        print(f"首条用例：{testset[0]['case_id']}，含图片 {has_img}，"
              f"请求体 {len(json.dumps(sample))} 字节")
        if missing:
            print(f"\n[警告] {len(missing)} 条用例的图片不存在，真跑会失败："
                  f"{'、'.join(missing[:10])}{'…' if len(missing) > 10 else ''}")
            print("这些样本请补真实图片；不许用构造图顶替后当作 real 样本使用。")
        return 0

    check_keys(models)

    missing = [c["case_id"] for c in testset
               if (c.get("image_path") or "").strip()
               and not Path(c["image_path"].strip()).exists()]
    if missing:
        print(f"以下 {len(missing)} 条用例的图片不存在，已停止：", file=sys.stderr)
        for cid in missing[:20]:
            print("  - " + cid, file=sys.stderr)
        print("真实图片只能由用户提供。补图后重跑，不许用构造图顶替后当作 real 样本。",
              file=sys.stderr)
        sys.exit(3)

    tasks = []
    for m in models:
        for case in testset:
            for r in range(1, args.runs + 1):
                tasks.append((m, case, r))

    t0 = time.time()
    done, failed = 0, 0
    with open(args.out, "w", encoding="utf-8") as f, \
            ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(run_case, m, c, r, args) for m, c, r in tasks]
        for fut in as_completed(futures):
            rec = fut.result()
            if rec["error"]:
                failed += 1
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
            done += 1
            if done % 20 == 0 or done == len(tasks):
                print(f"  {done}/{len(tasks)} 完成，失败 {failed}，"
                      f"{time.time() - t0:.0f}s", file=sys.stderr)

    print(f"写入 {args.out}：{done} 条，其中失败 {failed} 条")
    if failed:
        print("失败样本不计入分母，但 N/A 率超过 10% 说明测试方法有问题，先修测试再评模型",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
