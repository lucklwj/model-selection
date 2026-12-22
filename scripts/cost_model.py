#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""成本模型：把「1M token 单价」算成「单次业务请求 / 单用户月成本」。

纯函数 + 显式参数，输出可复算。报告里的每个成本数字都必须由本脚本产生。

用法：
    python cost_model.py --candidates candidates.json --usage usage.json \
        --out-md 03-cost.md --out-csv cost.csv

    python cost_model.py --selftest        # 校验公式

candidates.json:
[
  {"code":"A","name":"qwen3.7-plus-2026-05-26",
   "price_in":2.0,"price_out":8.0,"note":"官方 2026-11-26"},
  {"code":"E","name":"Qwen3-VL-30B-A3B 自部署",
   "self_deploy":{"monthly_fixed":34000,"note":"2×A100 主备+存储带宽+0.5 人力"}}
]

usage.json:
{
  "daily_requests": 40,
  "in_tokens": 1400,
  "out_tokens": 400,
  "thinking_tokens": 0,
  "redundancy": 1.30,
  "days_per_month": 30,
  "users": 1,
  "cache": {"cached_tokens": 600, "discount": 0.25},
  "budget_per_user_month": 15.0
}
"""

import argparse
import csv
import json
import sys
from pathlib import Path


def per_request_cost(price_in, price_out, in_tokens, out_tokens,
                     thinking_tokens=0, cached_tokens=0, cache_discount=1.0):
    """单次业务请求成本（元）。输入、输出、思考三类分别计价。

    thinking_tokens 按输出价计费，且不可见——推理模型必须单列，不能默认等于 out_tokens。
    """
    if price_in < 0 or price_out < 0:
        raise ValueError("单价不能为负")
    if in_tokens <= 0:
        raise ValueError("in_tokens 必须为正")
    if cached_tokens > in_tokens:
        raise ValueError("cached_tokens 不能超过 in_tokens")
    if not 0.0 <= cache_discount <= 1.0:
        raise ValueError("cache_discount 取值 0–1")

    fresh = in_tokens - cached_tokens
    cost_in = (fresh * price_in + cached_tokens * price_in * cache_discount) / 1_000_000
    cost_out = (out_tokens + thinking_tokens) * price_out / 1_000_000
    return cost_in + cost_out


def monthly_requests(usage):
    """月请求数 = 日请求 × 冗余系数 × 天数。冗余含重试与重复扫描。"""
    return usage["daily_requests"] * usage["redundancy"] * usage["days_per_month"]


def evaluate(candidates, usage):
    """返回逐候选的成本行（字典列表），按单用户月成本升序。"""
    cache = usage.get("cache") or {}
    cached_tokens = int(cache.get("cached_tokens", 0))
    discount = float(cache.get("discount", 1.0))
    req_month = monthly_requests(usage)
    users = max(1, int(usage.get("users", 1)))
    budget = usage.get("budget_per_user_month")

    rows = []
    for c in candidates:
        if "self_deploy" in c:
            fixed = float(c["self_deploy"]["monthly_fixed"])
            rows.append({
                "code": c["code"],
                "name": c["name"],
                "kind": "self_deploy",
                "raw": None,
                "cached": None,
                "fixed": fixed,
                "user_month": fixed / users,
                # 固定成本与用户数挂钩，单用户占比在规模未定时无意义，不填
                "budget_pct": None,
                "note": c["self_deploy"].get("note", ""),
            })
            continue

        raw = per_request_cost(
            float(c["price_in"]), float(c["price_out"]),
            usage["in_tokens"], usage["out_tokens"],
            int(usage.get("thinking_tokens", 0)), 0, 1.0,
        )
        cached = per_request_cost(
            float(c["price_in"]), float(c["price_out"]),
            usage["in_tokens"], usage["out_tokens"],
            int(usage.get("thinking_tokens", 0)), cached_tokens, discount,
        )
        user_month = cached * req_month / users
        rows.append({
            "code": c["code"],
            "name": c["name"],
            "kind": "api",
            "raw": raw,
            "cached": cached,
            "user_month": user_month,
            "budget_pct": (user_month / budget * 100) if budget else None,
            "note": c.get("note", ""),
        })

    rows.sort(key=lambda r: r["user_month"])
    return rows, req_month


def breakeven(fixed_monthly, api_user_month):
    """自部署盈亏平衡点：月固定成本 / 单用户 API 月成本。"""
    if api_user_month <= 0:
        raise ValueError("API 单用户月成本必须为正")
    return fixed_monthly / api_user_month


def to_markdown(rows, usage, req_month):
    budget = usage.get("budget_per_user_month")
    head = (
        "| 候选 | 模型 | 单次未优化 | 单次含缓存 | 单用户月成本 | 预算占比 |\n"
        "|---|---|---|---|---|---|\n"
    )
    body = ""
    for r in rows:
        if r["kind"] == "self_deploy":
            body += (
                f"| {r['code']} | {r['name']} | — | — | ¥{r['user_month']:,.2f}/月固定 | "
                f"{'—' if r['budget_pct'] is None else f'{r["budget_pct"]:.0f}%'} |\n"
            )
        else:
            body += (
                f"| {r['code']} | {r['name']} | ¥{r['raw']:.4f} | ¥{r['cached']:.4f} | "
                f"¥{r['user_month']:.2f} | "
                f"{'—' if r['budget_pct'] is None else f'{r["budget_pct"]:.0f}%'} |\n"
            )

    lines = [
        head + body,
        "",
        f"用量：日均 {usage['daily_requests']} 次 × 冗余 {usage['redundancy']} × "
        f"{usage['days_per_month']} 天 = 月 {req_month:,.0f} 次请求；"
        f"单次输入 {usage['in_tokens']} tokens（缓存 {usage['cache'].get('cached_tokens', 0)}）、"
        f"输出 {usage['out_tokens']} tokens。",
    ]
    if budget:
        over = [r["code"] for r in rows if r["budget_pct"] and r["budget_pct"] > 100]
        lines.append(
            f"预算线 ¥{budget:.2f}/用户/月。"
            + (f"超线：{'、'.join(over)}。" if over else "API 候选全部在预算线内。")
        )

    sd = [r for r in rows if r["kind"] == "self_deploy"]
    api = [r for r in rows if r["kind"] == "api"]
    if sd and api:
        cheapest = min(api, key=lambda r: r["user_month"])
        be = breakeven(sd[0]["fixed"], cheapest["user_month"])
        lines.append(
            f"自部署盈亏平衡：¥{sd[0]['fixed']:,.0f}/月 ÷ ¥{cheapest['user_month']:.2f} "
            f"= 约 {be:,.0f} 个用户/台，低于此规模不具备经济性。"
            f"（对照：{cheapest['code']}）"
        )
    return "\n".join(lines)


def to_csv(rows, path):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["code", "name", "kind", "per_request_raw", "per_request_cached",
                    "user_month_cost", "budget_pct", "note"])
        for r in rows:
            w.writerow([
                r["code"], r["name"], r["kind"],
                "" if r["raw"] is None else f"{r['raw']:.6f}",
                "" if r["cached"] is None else f"{r['cached']:.6f}",
                f"{r['user_month']:.4f}",
                "" if r["budget_pct"] is None else f"{r['budget_pct']:.2f}",
                r["note"],
            ])


def selftest():
    """用一组手算得出的数字校验公式。"""
    # 输入 1,000,000 tokens @ ¥2/M = ¥2.00；输出 1,000,000 @ ¥8/M = ¥8.00
    assert abs(per_request_cost(2.0, 8.0, 1_000_000, 1_000_000) - 10.0) < 1e-9

    # 输入 1400、输出 400：1400*2/1e6 + 400*8/1e6 = 0.0028 + 0.0032 = 0.0060
    assert abs(per_request_cost(2.0, 8.0, 1400, 400) - 0.006) < 1e-12

    # 缓存 600 tokens 打 2.5 折：省 600*2/1e6*(1-0.25) = 0.0009
    cached = per_request_cost(2.0, 8.0, 1400, 400, 0, 600, 0.25)
    assert abs(cached - (0.006 - 0.0009)) < 1e-12

    # thinking tokens 按输出价：多 100 tokens @ ¥8/M = 0.0008
    think = per_request_cost(2.0, 8.0, 1400, 400, 100, 0, 1.0)
    assert abs(think - 0.0068) < 1e-12

    usage = {"daily_requests": 40, "in_tokens": 1400, "out_tokens": 400,
             "thinking_tokens": 0, "redundancy": 1.0, "days_per_month": 30,
             "users": 1, "cache": {"cached_tokens": 0, "discount": 1.0},
             "budget_per_user_month": 15.0}
    assert abs(monthly_requests(usage) - 1200) < 1e-9

    rows, _ = evaluate(
        [{"code": "A", "name": "t", "price_in": 2.0, "price_out": 8.0}], usage)
    assert abs(rows[0]["user_month"] - 1200 * 0.006) < 1e-9  # 7.20

    assert abs(breakeven(34000, 17.0) - 2000) < 1e-9
    print("selftest OK")


def main():
    ap = argparse.ArgumentParser(description="模型成本模型")
    ap.add_argument("--candidates")
    ap.add_argument("--usage")
    ap.add_argument("--out-md")
    ap.add_argument("--out-csv")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()

    if a.selftest:
        selftest()
        return 0
    if not (a.candidates and a.usage):
        ap.error("需要 --candidates 与 --usage，或用 --selftest")

    cands = json.loads(Path(a.candidates).read_text(encoding="utf-8"))
    usage = json.loads(Path(a.usage).read_text(encoding="utf-8"))
    rows, req_month = evaluate(cands, usage)
    md = to_markdown(rows, usage, req_month)

    if a.out_md:
        Path(a.out_md).write_text(md + "\n", encoding="utf-8")
    if a.out_csv:
        to_csv(rows, a.out_csv)
    if not a.out_md:
        print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
