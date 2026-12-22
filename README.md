# model-selection

WorkBuddy Skill：用六步法完成一次基座模型选型，并产出可评审报告。

## 功能

- 六步流程：定需求拆维度 → 拉候选池 → 算成本 → 小样本实测 → 稳定性复测 → 出报告
- 产出报告 + 证据台账，报告中的每个数字都能追溯到台账行
- 覆盖文本、多模态、视觉语言模型选型

## 触发方式

- 「做 / 写 / 出一份模型选型报告」
- 「要选模型 / 换模型 / 比较几个模型 / 模型横评」
- 「压推理成本」「给上级或老板出选型报告」

## 目录结构

```
SKILL.md                             技能入口与流程说明
assets/brief_template.md             需求单模板
assets/candidates.csv                候选模型表模板
assets/evidence_ledger.csv           证据台账模板
assets/report_skeleton.md            报告骨架
assets/testset_template.csv          测试集模板
references/dimension-recipes.md      维度拆解方法
references/evidence-ledger.md        台账填写规范
references/report-spec.md            报告规范
references/testset-design.md         测试集设计方法
references/sample-report-ai-glasses.md  样例报告（AI 眼镜）
scripts/cost_model.py                成本测算
scripts/run_eval.py                  批量评测
scripts/score_eval.py                评分统计
scripts/check_report.py              报告自检
```

## 安装

把本目录放到 WorkBuddy 的用户级 skills 目录：

- Windows：`C:\Users\<用户名>\.workbuddy\skills\model-selection`
- macOS / Linux：`~/.workbuddy/skills/model-selection`
