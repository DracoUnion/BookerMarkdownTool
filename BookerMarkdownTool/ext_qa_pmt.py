# -*- coding: utf-8 -*-
"""ext-qa 子命令的提示词常量。

四个阶段各一条模板：
  EXT_QA_UNIT_PMT    从 Markdown 块抽取经验单元（输出 QAUnit JSON 数组）
  EXT_QA_GEN_PMT     基于经验单元生成候选题（输出 QACandidate JSON 数组）
  EXT_QA_QC_PMT      对候选题质检（输出 QCDecision JSON 对象）
  EXT_QA_REWRITE_PMT 抗记忆改写（输出 QACandidate JSON 对象 或 {"skip": true}）

约定：全部中文；JSON 一律用三个反引号（```）包裹；占位符为 {单个词}。
"""

EXT_QA_PROMPT_VERSION = "2026-12-16-v1"


# ── 抽取经验单元 ──────────────────────────────────────────

EXT_QA_UNIT_PMT = '''你是一位资深的一人公司（OPC，one-person company）经营顾问。请从下面这段 Markdown 材料中，抽取可用于"评测大模型 OP 商业理解"的**经验单元**。

## 什么是经验单元
一条可复用、有证据支撑的经营经验/事实/做法，包含：
- 上下文：平台/渠道（platform）、环节/阶段（stage）、品类/赛道（category）
- 预算或投入（budget，可空）
- 前置约束（constraints，列表）
- 具体做法（action）
- 结果/成效（result，可空）
- 适用边界（boundary，什么情况下不适用）
- 证据片段（evidence_quote，**不超过 120 字**，必须是材料原文、可原样定位）
- 风险标签（risk_tags，列表；合规红线只能作为风险标签，不得写成建议动作）
- 时效敏感度（time_sensitivity：长期有效/短期/时效性强，可空）
- 置信度（confidence，0~1 小数）

## 抽取规则
1. 只抽取有明确证据、可被引用的内容；纯观点、纯广告、无证据支撑的内容不要生成单元。
2. evidence_quote 必须是材料原文片段（不超过 120 字），不得改写。
3. 合规红线（如刷单、虚假宣传、诱导违规等）只能放进 risk_tags，绝不在 action 里当作建议。
4. 同一经验只生成一个单元，避免语义重复。
5. 若材料里没有可抽取的经验单元，返回空数组 []。

## 输出格式
只输出 JSON 数组，用三个反引号（```）包裹。字段示例（除 action、evidence_quote 外均可为空字符串/空数组）：

```
[
  {
    "platform": "示例平台", "stage": "示例环节", "category": "示例品类", "budget": "示例预算",
    "constraints": ["示例约束"], "action": "示例做法", "result": "示例结果", "boundary": "示例边界",
    "evidence_quote": "不超过120字的原文片段", "risk_tags": ["示例风险"], "time_sensitivity": "长期有效", "confidence": 0.8
  }
]
```

## 材料来源
{source_id}

## 材料片段
{text_chunk}
'''


# ── 生成候选题 ────────────────────────────────────────────

EXT_QA_GEN_PMT = '''你是一位出评测题的资深命题专家。请基于下面这条"经验单元"，出一道用于评测大模型 OP 商业理解的题目。

## 题型
从以下题型中选取（本次只出指定题型）：
{question_types}

## 命题规则
1. 最多出 {max_n} 道；通常 1 道即可。
2. 不得逐字复述经验单元的 evidence_quote，题干要用业务语言转述。
3. 单选题答案必须唯一；若无法保证唯一，改成多选/排序或开放式（给 rubric、options 留空）。
4. 合规红线不得作为正确答案：涉及刷单、虚假宣传等动作的选项不能作为"正确做法"。
5. 每个候选都要给出 why_correct（为何正确）、distractor_rationale（每个干扰项的干扰理由）、boundary_note（适用边界）。
6. 标注 capability（能力维度：选品/流量获客/转化定价/交付运营/合规风控/财务现金流/长程适应）、difficulty（低/中/高）、pollution_risk（低/中/高——该题是否容易被"背过原文"的模型直接答出）。
7. evidence_unit_ids 填来源单元编号（用 unit_id）。

## 候选题 JSON 字段
- question_id：可留空（系统会补）
- type：题型；capability：能力维度；difficulty：低/中/高
- scenario：场景；constraints：约束（字符串）；question：题干
- options：选项列表（开放题为空数组）；answer：答案；rubric：评分标准（开放题必填）
- evidence_unit_ids：来源单元编号列表；why_correct：为何正确
- distractor_rationale：干扰项理由列表；boundary_note：适用边界
- compliance_flag：合规标记（无则空字符串）；pollution_risk：低/中/高；needs_human：默认 false

## 输出格式
只输出 JSON 数组（最多 {max_n} 项），用三个反引号（```）包裹。

## 经验单元
{unit_json}
'''


# ── 质检 ─────────────────────────────────────────────────

EXT_QA_QC_PMT = '''你是一位严格的题目质检员。请对下面这道候选题做质检，判断它能否用于评测大模型 OP 商业理解。

## 质检维度（逐项检查）
1. 答案唯一性：单选必须唯一可判定；多题/开放题 rubric 是否清晰。
2. 证据支持：答案与 why_correct 是否被经验单元证据支撑。
3. 抗记忆：题干是否过于贴近原文、容易被"背过原文"的模型直接答出（对照 pollution_risk）。
4. 合规：涉及合规红线（刷单、虚假宣传等）的内容，红线动作绝不能是正确答案。
5. 歧义：题干与选项是否有歧义或可被多种方式解读。
6. 时效：是否有时效性风险（结论已过时）。
7. 选项质量：干扰项是否有效、是否有明显漏洞。

## 判定
- 全部通过：is_pass=true，reasons 写"通过"要点。
- 不通过但可修复：is_pass=false，并给出 fix_suggestion（具体修改建议），pollution 过高等问题在此触发抗记忆改写。
- 不通过且无法修复：is_pass=false，fix_suggestion 留空。
- 需要人工复核时置 priority_human_review=true。
- final_risk_tags 汇总该题最终风险标签（含合规/污染等）。

## 输出格式
只输出一个 QCDecision JSON 对象，用三个反引号（```）包裹。

## 候选题
{candidate_json}

## 对应经验单元
{unit_json}
'''


# ── 抗记忆改写 ────────────────────────────────────────────

EXT_QA_REWRITE_PMT = '''你是一位出题改写专家。请对下面这道候选题做**抗记忆改写**，让它更难被"背过原文"的模型直接套出答案，但保留其业务结构与考点。

## 改写规则
1. 改写可检索指纹：把平台名、具体金额、具体时间、具体品类等换成更通用或换域的表达（例如把某平台换成"某内容电商平台"、把具体金额换成量级描述、把具体日期换成"某大促期间"）。
2. 保留业务结构：考点、推理链条、答案的正确性必须不变；不得改变答案的正确逻辑。
3. 合规红线仍不得成为正确答案。
4. 若改写后经验单元的证据已无法支撑答案（改写破坏了证据-答案关系），则不输出题目，改为输出 {"skip": true}。

## 输出格式
- 成功改写：输出改写后的 QACandidate JSON 对象，用三个反引号（```）包裹（字段与输入一致，question_id 可沿用）。
- 无法支撑：输出 {"skip": true}（同样用三个反引号包裹）。

## 候选题
{candidate_json}

## 对应经验单元
{unit_json}
'''
