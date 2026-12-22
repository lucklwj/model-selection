#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""交付前校验：报告能不能发。

用法：
    python check_report.py 06-report.md --ledger evidence_ledger.csv

检查项（全部确定性，不涉及语义判断）：
    1. 表格列数一致
    2. 代码围栏成对
    3. 无 emoji
    4. 禁语命中（含糊来源、模糊量词、无据评价、推卸决策、伪精确）
    5. 结论三档齐全（推荐 / 备选 / 风险）
    6. 台账引用有效（报告里的 [E012] 必须在台账里存在）
    7. 有价格就必须有核对日期
    8. 「未执行 / 未实测」必须同时给出影响说明

退出码：0 全通过；1 有错误；2 参数错误。
打印分条结果，任何 **[错]** 项不修完不许交付。
"""

import argparse
import csv
import re
import sys
from pathlib import Path

BANNED = {
    "含糊来源": ["据公开资料", "业内普遍认为", "有消息称", "一般认为", "据可靠消息"],
    "模糊量词": ["预计", "大约", "大致", "估计", "应该能", "左右"],
    "无据评价": ["效果最好", "性能优异", "表现出色", "业界领先", "第一梯队", "效果最佳"],
    "推卸决策": ["各有优势", "都不错", "建议进一步评估", "视情况而定", "综合考虑"],
    "伪精确": ["提升30%", "提升 30%", "效率翻倍"],
}

EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF]")


def banned_hits(text):
    """禁语命中。排除「不是 X」「而非 X」「不许写 X」这类否定语境。"""
    neg = ("不是", "而非", "不许", "禁止", "避免", "别写", "不写", "不等于")
    hits = []
    for kind, words in BANNED.items():
        for w in words:
            start = 0
            while True:
                i = text.find(w, start)
                if i < 0:
                    break
                window = text[max(0, i - 14):i]
                if not any(n in window for n in neg):
                    hits.append(f"禁语[{kind}]「{w}」：…{text[max(0, i - 20):i + len(w) + 10]}…")
                start = i + 1
    return hits


def key_numbers(text):
    """抽出需要出处的关键数字：金额、带小数的评测分/比率。"""
    nums = set(re.findall(r"¥\s?[\d,]+(?:\.\d+)?", text))
    nums |= set(re.findall(r"(?<![\d.])(\d{2,3}\.\d)(?![\d])", text))
    # 去掉结构性数字（年份、章节号）
    return {n for n in nums if not re.fullmatch(r"20\d{2}", n)}


def check_tables(lines):
    errs, fence, i, tables = [], 0, 0, 0
    while i < len(lines):
        l = lines[i]
        if l.strip().startswith("```"):
            fence += 1
            i += 1
            continue
        if fence % 2 == 0 and l.strip().startswith("|") and i + 1 < len(lines) \
                and re.match(r"^\|[\s:|-]+\|$", lines[i + 1].strip()):
            tables += 1
            n = l.count("|")
            j = i
            while j < len(lines) and lines[j].strip().startswith("|"):
                if lines[j].count("|") != n:
                    errs.append(f"第 {j + 1} 行列数 {lines[j].count('|')}，表头 {n}：{lines[j][:50]}")
                j += 1
            i = j
            continue
        i += 1
    return errs, fence, tables


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("report")
    ap.add_argument("--ledger", default="")
    a = ap.parse_args()

    p = Path(a.report)
    if not p.exists():
        sys.exit(2)
    text = p.read_text(encoding="utf-8")
    lines = text.split("\n")
    errors, warnings = [], []

    # 1/2 表格与围栏
    t_errs, fence, tables = check_tables(lines)
    errors += t_errs
    if fence % 2:
        errors.append(f"代码围栏 {fence} 个，未配对")

    # 3 emoji
    emo = EMOJI.findall(text)
    if emo:
        errors.append(f"含 {len(emo)} 个 emoji：{''.join(emo[:8])}")

    # 4 禁语
    errors += banned_hits(text)

    # 5 结论三档（三档的实质是三种角色，不卡字面）
    tiers = [("推荐", ("推荐", "确定")), ("备选", ("备选",)),
             ("风险/兜底", ("风险", "兜底"))]
    for label, words in tiers:
        if not any(w in text for w in words):
            errors.append(f"缺少结论档位「{label}」")

    # 6 台账引用
    refs = set(re.findall(r"\[(E\d{3})\]", text))
    if not a.ledger:
        if refs:
            warnings.append(f"报告引用了 {len(refs)} 条台账，但未提供 --ledger 校验")
    else:
        with open(a.ledger, encoding="utf-8-sig", newline="") as f:
            ledger_rows = list(csv.DictReader(f))
        ids = {r.get("id", "").strip() for r in ledger_rows}
        missing = sorted(refs - ids)
        if missing:
            errors.append(f"台账中不存在的引用：{'、'.join(missing)}")

        # 数字覆盖：报告里的金额与小数分，是否都能在台账「结论/数字」列找到
        ledger_text = " ".join(" ".join(str(v) for v in r.values()) for r in ledger_rows)
        nums = key_numbers(text)
        uncovered = sorted(n for n in nums if n.replace(" ", "") not in ledger_text.replace(" ", ""))
        if nums:
            print(f"台账覆盖：{len(nums) - len(uncovered)}/{len(nums)} 个关键数字")
            if uncovered:
                warnings.append(
                    f"{len(uncovered)} 个数字在台账里找不到（缺出处或需补一行）："
                    + "、".join(uncovered[:10])
                    + ("…" if len(uncovered) > 10 else ""))

    # 7 有价格必须有核对日期
    if "¥" in text and not re.search(r"核对|版本日期|截取|发布稿", text):
        errors.append("报告含人民币金额，但没有出现「核对」类日期说明")

    # 8 未执行必须给影响
    if re.search(r"未执行|未实测", text) and "影响" not in text:
        warnings.append("出现「未执行/未实测」，但未见对结论影响的说明")

    # 结构
    h2 = [l for l in lines if l.startswith("## ")]
    if len(h2) < 5:
        warnings.append(f"一级章节只有 {len(h2)} 个，报告骨架通常是 6 章")
    if h2 and "结论" not in h2[-1]:
        warnings.append(f"最后一章是「{h2[-1][3:]}」，结论通常放最后")

    print(f"文件：{p.name}")
    print(f"规模：{len(lines)} 行，{len(re.findall(r'[一-龥]', text))} 中文字，"
          f"{len(h2)} 章，{tables} 张表")
    if errors:
        print(f"\n[错] {len(errors)} 项，必须修完再交付：")
        for e in errors:
            print("  - " + e)
    if warnings:
        print(f"\n[提醒] {len(warnings)} 项：")
        for w in warnings:
            print("  - " + w)
    if not errors:
        print("\n[通过] 无硬错误。语义层面的编造仍需人工过一遍台账。")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
