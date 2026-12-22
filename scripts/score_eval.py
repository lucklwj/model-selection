#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""评分汇总：从 results.jsonl + scores.csv 算通过率、N/A 率、稳定性一致率、加权总分。

用法：
    python score_eval.py --results 04-results.jsonl --scores scores.csv \
        --weights weights.json --out 05-summary.md

scores.csv 列：
    case_id,model,run,score,note
    score 取 2 / 1 / 0 / NA（NA = 报错、截断、超时，不进分母）

weights.json（可选）：
    {"D1":18,"D2":22,"D3":13,"D4":15,"D5":12,"D6":12,"D7":8}

只做确定性统计，不猜分。没有 score 的调用按 NA 处理并单独计数。
"""

import argparse
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

SCORE_MAP = {"2": 2, "1": 1, "0": 0}


def load_scores(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def load_results(path):
    recs = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                recs.append(json.loads(line))
    return recs


def normalize(rows):
    """返回 {(model, case_id, run): score 或 None}，以及 case→dimension 映射。"""
    scores, dims = {}, {}
    for r in rows:
        key = (r["model"], r["case_id"], str(r.get("run", "1")))
        raw = str(r.get("score", "")).strip().upper()
        scores[key] = SCORE_MAP.get(raw)  # None 即 NA
    return scores, dims


def pass_rate(scores, results, by="dimension"):
    """按 (model, 维度) 聚合：2 记通过，1 记部分，0 记不通过，NA 单列。"""
    dim_of = {r["case_id"]: r.get("dimension", "") for r in results}
    agg = defaultdict(lambda: {"n2": 0, "n1": 0, "n0": 0, "na": 0})
    for (model, case_id, run), sc in scores.items():
        g = agg[(model, dim_of.get(case_id, ""))]
        if sc is None:
            g["na"] += 1
        else:
            g[f"n{sc}"] += 1
    out = []
    for (model, dim), g in sorted(agg.items()):
        denom = g["n2"] + g["n1"] + g["n0"]
        rate = (g["n2"] + 0.5 * g["n1"]) / denom * 100 if denom else None
        out.append({
            "model": model, "dimension": dim, "denom": denom, "na": g["na"],
            "n2": g["n2"], "n1": g["n1"], "n0": g["n0"],
            "rate": None if rate is None else round(rate, 1),
            "na_rate": round(g["na"] / (denom + g["na"]) * 100, 1) if (denom + g["na"]) else 0.0,
        })
    return out


def stability(scores, results):
    """同一 (model, case) 多次结果的一致性。"""
    runs = defaultdict(list)
    for (model, case_id, run), sc in scores.items():
        runs[(model, case_id)].append(sc)
    dim_of = {r["case_id"]: r.get("dimension", "") for r in results}

    out = []
    for (model, case_id), lst in sorted(runs.items()):
        if len(lst) < 2:
            continue
        n = len(lst)
        n2 = sum(1 for s in lst if s == 2)
        all_same = len(set(lst)) == 1
        if n2 == n:
            verdict = "通过"
        elif n2 == 0:
            verdict = "直接排除"
        elif n == 3:
            verdict = "2 对 1 错，不达标" if n2 == 2 else "1 对 2 错，能力不足"
        else:
            verdict = f"{n2}/{n} 对，不达标" if n2 / n >= 0.5 else f"{n2}/{n} 对，能力不足"
        out.append({
            "model": model, "case_id": case_id,
            "dimension": dim_of.get(case_id, ""),
            "runs": lst, "n2": n2, "n": n,
            "consistent": "是" if all_same else "否",
            "verdict": verdict,
        })
    return out


def weighted_total(pr_rows, weights):
    """按维度权重算加权得分（满分 100）。2 分=满分，1 分=半分。"""
    per_model = defaultdict(dict)
    for r in pr_rows:
        if r["rate"] is not None:
            per_model[r["model"]][r["dimension"]] = r["rate"]

    out = []
    for model, dims in per_model.items():
        covered = sum(weights.get(d, 0) for d in dims)
        if covered == 0:
            continue
        score = sum(dims[d] / 100 * weights[d] for d in dims) / covered * 100
        out.append({"model": model, "score": round(score, 1),
                    "covered_weight": covered,
                    "uncovered": [d for d in weights if d not in dims]})
    out.sort(key=lambda x: -x["score"])
    return out


def to_markdown(pr_rows, st_rows, wt_rows, weights):
    lines = ["| 模型 | 维度 | 2 分 | 1 分 | 0 分 | 总分分母 | 通过率 | N/A 率 |",
             "|---|---|---|---|---|---|---|---|"]
    for r in pr_rows:
        rate = "—" if r["rate"] is None else f"{r['rate']:.1f}%"
        lines.append(f"| {r['model']} | {r['dimension']} | {r['n2']} | {r['n1']} | "
                     f"{r['n0']} | {r['denom']} | {rate} | {r['na_rate']:.1f}% |")

    if st_rows:
        lines += ["", "| 模型 | 用例 | 维度 | 逐次得分 | 一致 | 判定 |",
                  "|---|---|---|---|---|---|"]
        for r in st_rows:
            seq = " / ".join("NA" if s is None else str(s) for s in r["runs"])
            lines.append(f"| {r['model']} | {r['case_id']} | {r['dimension']} | "
                         f"{seq} | {r['consistent']} | {r['verdict']} |")

    if wt_rows and weights:
        lines += ["", "| 模型 | 加权得分（满分 100） | 覆盖权重 | 未覆盖维度 |",
                  "|---|---|---|---|"]
        for r in wt_rows:
            miss = "、".join(r["uncovered"]) if r["uncovered"] else "无"
            lines.append(f"| {r['model']} | {r['score']} | {r['covered_weight']}% | {miss} |")
        lines += ["", "加权得分只覆盖有数据的维度，未覆盖维度的权重不计入分母——"
                      "所以覆盖权重不同的模型之间，这个分数不可直接比较。"]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", required=True)
    ap.add_argument("--scores", required=True)
    ap.add_argument("--weights", default="")
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    results = load_results(a.results)
    scores, _ = normalize(load_scores(a.scores))
    if not scores:
        sys.exit("scores.csv 里没有可用的记分行")

    weights = json.loads(Path(a.weights).read_text(encoding="utf-8")) if a.weights else {}
    pr = pass_rate(scores, results)
    st = stability(scores, results)
    wt = weighted_total(pr, weights) if weights else []
    md = to_markdown(pr, st, wt, weights)

    if a.out:
        Path(a.out).write_text(md + "\n", encoding="utf-8")
        print(f"写入 {a.out}")
    else:
        print(md)

    high_na = [r for r in pr if r["na_rate"] > 10]
    if high_na:
        print("\n警告：以下维度 N/A 率超过 10%，先修测试再评模型：", file=sys.stderr)
        for r in high_na:
            print(f"  {r['model']} / {r['dimension']}: {r['na_rate']:.1f}%", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
