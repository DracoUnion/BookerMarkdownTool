# -*- coding: utf-8 -*-
"""ext-qa 子命令测试：模型校验 / 扫描 / 去重截断 / 质检改写 / 缓存 / 失败隔离 / 并发。

不依赖真实大模型：monkeypatch ExtQaAgent 的四个方法返回固定对象并计数。
"""

import json
import sys
from os import path
from argparse import Namespace
from pathlib import Path
from pydantic import BaseModel, parse_obj_as

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from BookerMarkdownTool.ext_qa_models import (  # noqa: E402
    MDChunk, QAUnit, QACandidate, QCDecision, QARecord,
    QAFileResult, QAStats, QCCacheEntry,
)
from BookerMarkdownTool.ext_qa import ExtQaOrchestrator  # noqa: E402
from BookerMarkdownTool.ext_qa_agent import ExtQaAgent  # noqa: E402


# ── 测试对象工厂 ───────────────────────────────────────

def make_args(tmp_path, **over):
    a = Namespace(
        path=str(tmp_path / "docs"),
        output=str(tmp_path / "qa_out"),
        pattern="*.md",
        no_recursive=False,
        workers=1,
        chunk_size=6000,
        overlap=300,
        max_units_per_chunk=10,
        max_questions=20,
        max_candidates=0,
        question_types="",
        capabilities="",
        cache_dir="",
        force=False,
        dry_run=False,
        format="json",
        keep_high_pollution=False,
        fail_fast=False,
        log_level="INFO",
        # 公共 LLM 参数
        model="test-model", key=None, host=None,
        user_agent="x", no_stream=True,
        read_timeout=120, conn_timeout=60,
        repetition_regex="", no_think=False, debug=False,
        temp=1, top_p=None, frequency_penalty=None,
        presence_penalty=None, max_tokens=None, extra_body=None,
        retry=3,
    )
    for k, v in over.items():
        setattr(a, k, v)
    return a


def make_unit() -> QAUnit:
    return QAUnit(
        unit_id="c1-u0", chunk_id="c1", platform="某平台", stage="选品",
        category="日用品", action="小批量测款", result="退货率低于 8%",
        boundary="不适用耐用品", evidence_quote="单款备货不超过 200 件",
        risk_tags=[], confidence=0.8,
    )


def make_cand(i=0, question=None, capability="选品", pollution="低",
              qtype="fact_rule", **over) -> QACandidate:
    c = QACandidate(
        question_id=f"q{i}", type=qtype, capability=capability, difficulty="中",
        scenario="场景", constraints="",
        question=question or f"问题 {i}：如何做这件事？",
        options=["A", "B"], answer="A", rubric="",
        evidence_unit_ids=["c1-u0"], why_correct="证据支撑",
        distractor_rationale=["干扰项理由"], boundary_note="边界",
        compliance_flag="", pollution_risk=pollution, needs_human=False,
    )
    for k, v in over.items():
        setattr(c, k, v)
    return c


def wire(agent, calls, qc_fn=None, rewrite_fn=None, extract_fn=None, gen_fn=None):
    """把 agent 的四个 LLM 方法替换为可计数、可定制的假实现。"""
    def _extract(ch):
        calls["n"] += 1
        return extract_fn(ch) if extract_fn else [make_unit()]

    def _gen(u, ts, n):
        calls["n"] += 1
        return gen_fn(u) if gen_fn else [make_cand(0)]

    def _qc(c, u):
        calls["n"] += 1
        return qc_fn(c) if qc_fn else QCDecision(question_id=c.question_id, is_pass=True)

    def _rw(c, u):
        calls["n"] += 1
        return rewrite_fn(c) if rewrite_fn else c

    agent.extract_units = _extract
    agent.generate_questions = _gen
    agent.qc_question = _qc
    agent.rewrite_question = _rw


def _mkdocs(tmp_path):
    """docs/ 下 a.md、b.md、sub/c.md 三个好文件。"""
    docs = tmp_path / "docs"
    (docs / "sub").mkdir(parents=True)
    (docs / "a.md").write_text("# 选品\n小批量测款，退货率低。\n", encoding="utf8")
    (docs / "b.md").write_text("# 流量\n内容获客导流。\n", encoding="utf8")
    (docs / "sub" / "c.md").write_text("# 交付\n履约时效承诺。\n", encoding="utf8")
    return docs


# ── 模型校验 ───────────────────────────────────────────

def test_models_roundtrip():
    rec = QARecord(**make_cand(0).model_dump(),
                   source_file="a.md", source_md5="abc", model="m",
                   created_at="2026-12-16T00:00:00", prompt_version="v1")
    res = QAFileResult(
        source_file="a.md", source_md5="abc", model="m",
        created_at="2026-12-16T00:00:00", prompt_version="v1",
        units=[make_unit()], questions=[rec],
        stats=QAStats(chunks=1, units=1, candidates=1, kept=1),
    )
    res2 = QAFileResult.model_validate(res.model_dump())
    assert res2.questions[0].capability == "选品"
    assert res2.questions[0].prompt_version == "v1"
    assert res2.stats.kept == 1
    # QCCacheEntry 可往返（qc.yaml 依赖）
    e2 = QCCacheEntry.model_validate(
        QCCacheEntry(candidate=make_cand(0),
                     decision=QCDecision(question_id="q0")).model_dump())
    assert e2.decision.is_pass is True


# ── 扫描 ──────────────────────────────────────────────

def test_scan_recursive(tmp_path):
    docs = _mkdocs(tmp_path)
    orch = ExtQaOrchestrator(make_args(tmp_path, path=str(docs)))
    names = sorted(path.basename(f) for f in orch._scan())
    assert names == ["a.md", "b.md", "c.md"]  # 递归拿到 sub/c.md


def test_scan_no_recursive(tmp_path):
    docs = _mkdocs(tmp_path)
    orch = ExtQaOrchestrator(make_args(tmp_path, path=str(docs), no_recursive=True))
    names = sorted(path.basename(f) for f in orch._scan())
    assert names == ["a.md", "b.md"]  # 不递归，sub/c.md 不在


def test_scan_single_file(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    a = docs / "a.md"
    a.write_text("# x\n", encoding="utf8")
    orch = ExtQaOrchestrator(make_args(tmp_path, path=str(a)))
    files = orch._scan()
    assert len(files) == 1
    assert orch.is_single_file is True


def test_scan_excludes_hidden_and_output(tmp_path):
    docs = tmp_path / "docs"
    (docs / ".git").mkdir(parents=True)
    (docs / "node_modules").mkdir()
    (docs / "a.md").write_text("a", encoding="utf8")
    (docs / ".git" / "hidden.md").write_text("h", encoding="utf8")
    (docs / "node_modules" / "pkg.md").write_text("p", encoding="utf8")
    out = docs / "qa_out"
    out.mkdir()
    (out / "x.md").write_text("x", encoding="utf8")
    orch = ExtQaOrchestrator(make_args(tmp_path, path=str(docs), output=str(out)))
    names = [path.basename(f) for f in orch._scan()]
    assert names == ["a.md"]  # 排除隐藏目录、node_modules、输出目录


# ── 去重 + 截断 ────────────────────────────────────────

def test_step_dedup_removes_near_dup_and_truncates(tmp_path):
    orch = ExtQaOrchestrator(make_args(tmp_path, path=str(tmp_path / "docs"), max_questions=3))
    cands = [
        make_cand(0, question="如何选品测款以控制退货率", capability="选品"),
        make_cand(1, question="如何选品测款以控制退货率", capability="选品"),  # 近重复
        make_cand(2, question="流量钩子怎么做", capability="流量获客"),
        make_cand(3, question="履约时效如何安排", capability="交付运营"),
        make_cand(4, question="现金流如何管理", capability="财务现金流"),
    ]
    kept = orch.step_dedup(cands)
    assert len(kept) == 3
    # 截断后能力维度尽量不同
    assert len({c.capability for c in kept}) == 3


def test_step_dedup_capability_filter(tmp_path):
    orch = ExtQaOrchestrator(make_args(
        tmp_path, path=str(tmp_path / "docs"),
        capabilities="流量获客,财务现金流"))
    cands = [
        make_cand(0, question="如何选品控制成本", capability="选品"),
        make_cand(1, question="流量钩子怎么做", capability="流量获客"),
        make_cand(2, question="现金流如何管理", capability="财务现金流"),
    ]
    kept = orch.step_dedup(cands)
    assert [c.capability for c in kept] == ["流量获客", "财务现金流"]


# ── 质检 + 抗记忆改写 ──────────────────────────────────

def test_qc_drop_when_no_fix_suggestion(tmp_path):
    """质检不通过且无修改建议（如合规红线题）-> 直接丢弃，不改写。"""
    calls = {"n": 0}
    orch = ExtQaOrchestrator(make_args(tmp_path, path=str(tmp_path / "docs")))
    agent = orch.agent
    def qc_fn(c):
        return QCDecision(question_id=c.question_id, is_pass=False,
                         reasons=["合规红线不得作为答案"], fix_suggestion="")
    wire(agent, calls, qc_fn=qc_fn)
    cand = make_cand(0, question="刷单如何快速起量", compliance_flag="刷单", pollution="中")
    stats = QAStats()
    survivors = orch.step_qc_and_rewrite([cand], [make_unit()], stats, str(tmp_path / "cache"))
    assert survivors == []
    assert stats.rewritten == 0          # 未改写到
    assert calls["n"] == 1               # 只 QC 一次


def test_high_pollution_dropped_by_default(tmp_path):
    calls = {"n": 0}
    orch = ExtQaOrchestrator(make_args(tmp_path, path=str(tmp_path / "docs"),
                                       keep_high_pollution=False))
    agent = orch.agent
    def qc_fn(c):
        return QCDecision(question_id=c.question_id, is_pass=True)
    def rw_fn(c):
        c2 = c.model_copy()
        c2.pollution_risk = "高"   # 改写后仍高
        return c2
    wire(agent, calls, qc_fn=qc_fn, rewrite_fn=rw_fn)
    cand = make_cand(0, pollution="高")
    stats = QAStats()
    survivors = orch.step_qc_and_rewrite([cand], [make_unit()], stats, str(tmp_path / "cache"))
    assert survivors == []             # 默认丢弃
    assert stats.rewritten == 1
    assert calls["n"] == 3             # QC + 改写 + 复检


def test_high_pollution_kept_with_flag(tmp_path):
    calls = {"n": 0}
    orch = ExtQaOrchestrator(make_args(tmp_path, path=str(tmp_path / "docs"),
                                       keep_high_pollution=True))
    agent = orch.agent
    def qc_fn(c):
        return QCDecision(question_id=c.question_id, is_pass=True)
    def rw_fn(c):
        c2 = c.model_copy()
        c2.pollution_risk = "高"
        return c2
    wire(agent, calls, qc_fn=qc_fn, rewrite_fn=rw_fn)
    cand = make_cand(0, pollution="高")
    stats = QAStats()
    survivors = orch.step_qc_and_rewrite([cand], [make_unit()], stats, str(tmp_path / "cache"))
    assert len(survivors) == 1
    assert survivors[0].needs_human is True    # 保留并标人工复核
    assert "高污染-待人工复核" in survivors[0].question_id or survivors[0].needs_human


# ── 缓存：二次运行 0 LLM；--force 重新计算 ─────────────

def test_cache_second_run_zero_llm(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    a = docs / "a.md"
    a.write_text("# 选品\n小批量测款。\n", encoding="utf8")
    out = tmp_path / "qa_out"
    calls = {"n": 0}
    args = make_args(tmp_path, path=str(docs), output=str(out))

    orch1 = ExtQaOrchestrator(args)
    wire(orch1.agent, calls)
    orch1._process_one(str(a))
    n1 = calls["n"]
    assert n1 > 0
    assert (out / "a.qa.json").exists()

    orch2 = ExtQaOrchestrator(args)
    wire(orch2.agent, calls)
    res2 = orch2._process_one(str(a))
    assert calls["n"] == n1                    # 二次运行 0 新增 LLM 调用
    assert res2.stats.cache_hits >= 2          # 命中多个阶段
    assert res2.errors == []


def test_force_recomputes(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    a = docs / "a.md"
    a.write_text("# 选品\n小批量测款。\n", encoding="utf8")
    out = tmp_path / "qa_out"
    calls = {"n": 0}

    orch1 = ExtQaOrchestrator(make_args(tmp_path, path=str(docs), output=str(out)))
    wire(orch1.agent, calls)
    orch1._process_one(str(a))
    n1 = calls["n"]

    orch2 = ExtQaOrchestrator(make_args(tmp_path, path=str(docs), output=str(out),
                                        force=True))
    wire(orch2.agent, calls)
    orch2._process_one(str(a))
    assert calls["n"] > n1                     # --force 忽略缓存，重新调用


# ── dry-run 零 LLM ────────────────────────────────────

def test_dry_run_zero_llm_and_no_output(tmp_path):
    docs = _mkdocs(tmp_path)
    out = tmp_path / "qa_out"
    calls = {"n": 0}
    orch = ExtQaOrchestrator(make_args(tmp_path, path=str(docs), output=str(out),
                                       dry_run=True))
    wire(orch.agent, calls)
    orch.run()
    assert calls["n"] == 0
    assert not (out / "a.qa.json").exists()


# ── 失败隔离 + 并发 ────────────────────────────────────

def test_failure_isolation(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text("# 坏\n这条会让抽取失败。坏\n", encoding="utf8")
    (docs / "b.md").write_text("# 好\n正常内容。\n", encoding="utf8")
    out = tmp_path / "out"
    args = make_args(tmp_path, path=str(docs), output=str(out), workers=2)
    orch = ExtQaOrchestrator(args)
    agent = orch.agent

    def _extract(ch):
        if "坏" in ch.text:
            raise RuntimeError("模拟抽取失败")
        return [make_unit()]
    agent.extract_units = _extract
    agent.generate_questions = lambda u, ts, n: [make_cand(0)]
    agent.qc_question = lambda c, u: QCDecision(question_id=c.question_id, is_pass=True)
    agent.rewrite_question = lambda c, u: c

    orch.run()

    assert (out / "a.qa.json").exists()
    assert (out / "b.qa.json").exists()
    bres = json.loads((out / "b.qa.json").read_text(encoding="utf8"))
    assert bres["errors"] == []
    assert (out / "_errors.jsonl").exists()
    lines = [json.loads(l) for l in
             (out / "_errors.jsonl").read_text(encoding="utf8").splitlines() if l.strip()]
    assert any("a" in e["source_file"] for e in lines)


def test_concurrent_no_conflict(tmp_path):
    docs = _mkdocs(tmp_path)
    out = tmp_path / "out"
    args = make_args(tmp_path, path=str(docs), output=str(out), workers=2,
                     format="both")
    orch = ExtQaOrchestrator(args)
    agent = orch.agent
    agent.extract_units = lambda ch: [make_unit()]
    agent.generate_questions = lambda u, ts, n: [make_cand(0)]
    agent.qc_question = lambda c, u: QCDecision(question_id=c.question_id, is_pass=True)
    agent.rewrite_question = lambda c, u: c

    orch.run()

    for rel in ["a.qa.json", "b.qa.json", "sub/c.qa.json"]:
        p = out / rel
        assert p.exists(), f"missing {rel}"
        json.loads(p.read_text(encoding="utf8"))   # 均为合法 JSON
    alln = [l for l in (out / "_all.jsonl").read_text(encoding="utf8").splitlines() if l.strip()]
    assert len(alln) == 3                            # 每文件 1 保留题
    for l in alln:
        rec = json.loads(l)
        assert rec["source_md5"] and rec["capability"]
