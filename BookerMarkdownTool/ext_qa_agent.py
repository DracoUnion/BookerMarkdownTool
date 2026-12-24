# -*- coding: utf-8 -*-
"""ext-qa 子命令的智能体。

封装四类 LLM 调用（每个方法对应一次独立 prompt 调用）：
  extract_units     从一个 MDChunk 抽取经验单元        -> List[QAUnit]
  generate_questions 基于 QAUnit 生成候选题            -> List[QACandidate]
  qc_question       对 QACandidate 质检               -> QCDecision
  rewrite_question  对 QACandidate 抗记忆改写          -> QACandidate | None

提示词复用 ext_qa_pmt，模型/解析复用 util（render_prompt / ext_code_block /
json_dump_model）与 openai（OpenAIClient.ask_chatgpt_retry，底层即 call_llm_retry）。
LLM 解析失败由 call_llm_retry 负责重试；json_repair 兜底解析。
"""

import json_repair
from typing import List, Optional

from pydantic import parse_obj_as

from .util import render_prompt, ext_code_block, json_dump_model
from .openai import OpenAIClient
from .ext_qa_pmt import (
    EXT_QA_UNIT_PMT,
    EXT_QA_GEN_PMT,
    EXT_QA_QC_PMT,
    EXT_QA_REWRITE_PMT,
)
from .ext_qa_models import MDChunk, QAUnit, QACandidate, QCDecision


class ExtQaAgent:
    """封装 ext-qa 工作流中的四类 LLM 调用。"""

    def __init__(self, args):
        self.args = args
        self.model = args.oai_model
        self.llm = OpenAIClient.from_args(self.args)

    # ── 解析回调 ────────────────────────────────────────

    @staticmethod
    def _parse_units(s: str) -> List[QAUnit]:
        return parse_obj_as(List[QAUnit], json_repair.loads(ext_code_block(s)))

    @staticmethod
    def _parse_candidates(s: str) -> List[QACandidate]:
        return parse_obj_as(List[QACandidate], json_repair.loads(ext_code_block(s)))

    @staticmethod
    def _parse_decision(s: str) -> QCDecision:
        return parse_obj_as(QCDecision, json_repair.loads(ext_code_block(s)))

    @staticmethod
    def _parse_rewrite(s: str) -> Optional[QACandidate]:
        """改写结果：正常返回 QACandidate；模型判定无法支撑时返回 None。"""
        d = json_repair.loads(ext_code_block(s))
        if isinstance(d, dict) and d.get('skip'):
            return None
        return parse_obj_as(QACandidate, d)

    # ── 四类 LLM 调用 ───────────────────────────────────

    def extract_units(self, chunk: MDChunk) -> List[QAUnit]:
        """从一个 Markdown 块中抽取经验单元，补齐 unit_id / chunk_id。"""
        ques = render_prompt(
            EXT_QA_UNIT_PMT,
            source_id=chunk.source_file,
            text_chunk=chunk.text,
        )
        units = self.llm.ask_chatgpt_retry(
            ques, self.model, self.args, parse_output=self._parse_units,
        ) or []
        for i, u in enumerate(units):
            u.chunk_id = chunk.chunk_id
            u.unit_id = f'{chunk.chunk_id}-u{i}'
        return units

    def generate_questions(
        self, unit: QAUnit, types: List[str], max_n: int,
    ) -> List[QACandidate]:
        """基于一条经验单元生成最多 max_n 道候选题，补齐 question_id。"""
        ques = render_prompt(
            EXT_QA_GEN_PMT,
            unit_json=json_dump_model(unit),
            question_types=', '.join(types),
            max_n=str(max_n),
        )
        cands = self.llm.ask_chatgpt_retry(
            ques, self.model, self.args, parse_output=self._parse_candidates,
        ) or []
        for i, c in enumerate(cands):
            if not c.question_id:
                c.question_id = f'{unit.unit_id}-q{i}'
            if c.type not in types:
                c.type = types[0] if types else c.type
        return cands

    def qc_question(self, candidate: QACandidate, unit: QAUnit) -> QCDecision:
        """对一道候选题做质检。"""
        ques = render_prompt(
            EXT_QA_QC_PMT,
            candidate_json=json_dump_model(candidate),
            unit_json=json_dump_model(unit),
        )
        res = self.llm.ask_chatgpt_retry(
            ques, self.model, self.args, parse_output=self._parse_decision,
        )
        if res is None:
            res = QCDecision(question_id=candidate.question_id)
        if not res.question_id:
            res.question_id = candidate.question_id
        return res

    def rewrite_question(
        self, candidate: QACandidate, unit: QAUnit,
    ) -> Optional[QACandidate]:
        """对一道候选题做抗记忆改写；模型判定无法支撑时返回 None。"""
        ques = render_prompt(
            EXT_QA_REWRITE_PMT,
            candidate_json=json_dump_model(candidate),
            unit_json=json_dump_model(unit),
        )
        return self.llm.ask_chatgpt_retry(
            ques, self.model, self.args, parse_output=self._parse_rewrite,
        )
