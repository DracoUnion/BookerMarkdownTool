from typing import List
from pydantic import BaseModel, Field


class RiskItem(BaseModel):
    """单个风险项"""
    name: str = Field(..., description='风险项名称')
    value: float = Field(..., description='当前指标值')
    threshold: float = Field(..., description='安全阈值')
    risk_level: str = Field(..., description='风险等级：高/中/低')
    detail: str = Field(default='', description='详情说明')


class DiagnosisReport(BaseModel):
    """文本 AI 特征诊断报告"""
    total_chars: int = Field(default=0, description='总字符数')
    total_sentences: int = Field(default=0, description='总句数')
    total_paragraphs: int = Field(default=0, description='总段数')
    risks: List[RiskItem] = Field(default_factory=list, description='各维度风险项列表')
    overall_risk: str = Field(default='低', description='总体风险等级')
    score: int = Field(default=100, description='综合评分，满分100，越高越像人写的')
    hit_ai_buzzwords: List[str] = Field(default_factory=list, description='命中的 AI 高频词')
    hit_transition_words: List[str] = Field(default_factory=list, description='命中的过渡词')
    hit_patterns: List[dict] = Field(default_factory=list, description='命中的 AI 结构模式')