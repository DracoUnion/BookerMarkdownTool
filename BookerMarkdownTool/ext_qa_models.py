# -*- coding: utf-8 -*-
"""ext-qa 子命令的 Pydantic 数据模型。

`ext-qa` 只做"评测用 QA 抽取"，每个 md 独立产出一组：
  MDChunk -> QAUnit(经验单元) -> QACandidate(候选题) -> QCDecision(质检)
  -> QARecord(最终题) -> QAFileResult(单文件结果)。
"""

from typing import List
from pydantic import BaseModel, Field

# 题型（QACandidate.type）允许值
QUESTION_TYPES = [
    "fact_rule", "diagnosis", "decision",
    "counterfactual", "multi_hop", "compliance", "open_rubric",
]

# 能力维度（QACandidate.capability）允许值
CAPABILITIES = [
    "选品", "流量获客", "转化定价", "交付运营",
    "合规风控", "财务现金流", "长程适应",
]

# 难度 / 污染风险等级
DIFFICULTIES = ["低", "中", "高"]
POLLUTION_LEVELS = ["低", "中", "高"]


class MDChunk(BaseModel):
    """Markdown 切块结果（避开代码块内部切分）。"""
    chunk_id: str = Field('', description='块编号')
    source_file: str = Field('', description='来源文件相对/绝对路径')
    start_line: int = Field(0, description='块起始行号（1 基）')
    end_line: int = Field(0, description='块结束行号（1 基，含）')
    text: str = Field('', description='块文本内容')


class QAUnit(BaseModel):
    """从 Markdown 抽取的一条可复用经营经验单元。"""
    unit_id: str = Field('', description='经验单元唯一编号（由系统补全）')
    chunk_id: str = Field('', description='所属块编号（由系统补全）')
    platform: str = Field('', description='涉及平台/渠道，可空')
    stage: str = Field('', description='经营环节/阶段，可空')
    category: str = Field('', description='品类/赛道，可空')
    budget: str = Field('', description='预算/投入描述，可空')
    constraints: List[str] = Field(default_factory=list, description='前置约束列表')
    action: str = Field('', description='具体做法/动作')
    result: str = Field('', description='结果或成效，可空')
    boundary: str = Field('', description='适用边界（什么情况不适用）')
    evidence_quote: str = Field('', description='原文证据片段，不超过 120 字，必须可原样定位')
    risk_tags: List[str] = Field(default_factory=list, description='风险标签；合规红线只能放这里，不得作为建议动作')
    time_sensitivity: str = Field('', description='时效敏感度：长期有效/短期/时效性强，可空')
    confidence: float = Field(0.0, description='该单元置信度，0~1')


class QACandidate(BaseModel):
    """一道候选题（用于评测模型 OPC 业务理解）。"""
    question_id: str = Field('', description='题目唯一编号（由系统补全）')
    type: str = Field('', description='题型，取值见 QUESTION_TYPES')
    capability: str = Field('', description='能力维度，取值见 CAPABILITIES')
    difficulty: str = Field('', description='难度：低/中/高')
    scenario: str = Field('', description='题目场景描述')
    constraints: str = Field('', description='题目约束（字符串）')
    question: str = Field('', description='题干')
    options: List[str] = Field(default_factory=list, description='选项列表，开放题为空数组')
    answer: str = Field('', description='答案')
    rubric: str = Field('', description='评分标准（开放题必填）')
    evidence_unit_ids: List[str] = Field(default_factory=list, description='来源经验单元编号列表')
    why_correct: str = Field('', description='为何该答案正确')
    distractor_rationale: List[str] = Field(default_factory=list, description='各干扰项的干扰理由')
    boundary_note: str = Field('', description='题目适用边界说明')
    compliance_flag: str = Field('', description='合规标记（无则为空字符串）')
    pollution_risk: str = Field('低', description='污染风险等级：低/中/高，是否易被"背过原文"的模型直接答出')
    needs_human: bool = Field(False, description='是否需要人工复核')


class QCDecision(BaseModel):
    """对一道候选题的质检结论。"""
    question_id: str = Field('', description='被质检题目的编号')
    is_pass: bool = Field(True, description='是否通过质检')
    reasons: List[str] = Field(default_factory=list, description='质检理由列表')
    fix_suggestion: str = Field('', description='不通过时的修改建议；非空则触发改写')
    priority_human_review: bool = Field(False, description='是否建议优先人工复核')
    final_risk_tags: List[str] = Field(default_factory=list, description='最终风险标签')


class QARecord(QACandidate):
    """最终保留的一题：候选题 + 溯源元信息。"""
    source_file: str = Field('', description='来源文件路径')
    source_md5: str = Field('', description='来源文件内容 md5')
    model: str = Field('', description='生成该题的大模型名称')
    created_at: str = Field('', description='生成时间（ISO 字符串）')
    prompt_version: str = Field('', description='提示词版本')


class QAStats(BaseModel):
    """单文件流水线的统计计数。"""
    chunks: int = Field(0, description='切块数')
    units: int = Field(0, description='经验单元数')
    candidates: int = Field(0, description='候选题数')
    kept: int = Field(0, description='最终保留题数')
    dropped: int = Field(0, description='丢弃题数（质检不过 + 去重 + 截断）')
    rewritten: int = Field(0, description='触发改写次数')
    cache_hits: int = Field(0, description='命中缓存阶段数')
    llm_calls: int = Field(0, description='实际发生的大模型调用次数')
    errors: int = Field(0, description='错误条数')


class QAFileResult(BaseModel):
    """单个 md 文件的完整 QA 抽取结果。"""
    source_file: str = Field('', description='来源文件路径')
    source_md5: str = Field('', description='来源文件内容 md5')
    model: str = Field('', description='生成所用大模型名称')
    created_at: str = Field('', description='生成时间（ISO 字符串）')
    prompt_version: str = Field('', description='提示词版本')
    units: List[QAUnit] = Field(default_factory=list, description='抽出的经验单元')
    questions: List[QARecord] = Field(default_factory=list, description='最终保留的题目')
    stats: QAStats = Field(default_factory=QAStats, description='统计计数')
    errors: List[str] = Field(default_factory=list, description='本文件处理过程中的错误信息')


class QCCacheEntry(BaseModel):
    """质检阶段缓存条目：候选题（可能已改写）+ 质检结论。"""
    candidate: QACandidate = Field(..., description='候选题（改写后为改写结果）')
    decision: QCDecision = Field(..., description='该题最终质检结论')
    rewritten: bool = Field(False, description='该题是否经过抗记忆改写')
