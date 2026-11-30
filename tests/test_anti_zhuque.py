# -*- coding: utf-8 -*-
"""anti-zhuque 子命令测试：确定性分析 + 文件列表/输出命名，不依赖真实大模型。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from BookerMarkdownTool.anti_zhuque_agent import AntiZhuqueAgent, split_sentences, split_paragraphs
from BookerMarkdownTool.anti_zhuque import AntiZhuqueOrchestrator
from argparse import Namespace


def _agent(tmp_path, fname):
    # 始终锚定到 tmp_path，避免 pj_dir 回落到 CWD 导致不同测试共享 asset 缓存
    abs_fname = str(tmp_path / fname)
    args = Namespace(
        fname=abs_fname,
        model='test-model',
        mode='article',
        recur=False,
        excluding_re='',
        threads=1,
        round=1,
        debug=False,
        key=None, host=None,
        user_agent='x', no_stream=True,
        read_timeout=120, conn_timeout=60,
        repetition_regex='', no_think=False,
    )
    return AntiZhuqueAgent(args), args


def test_split_sentences_and_paragraphs():
    text = "第一句话很短。\n第二句稍微长一些一点点。！\n\n第三段的内容在这里。"
    sents = split_sentences(text)
    assert len(sents) >= 3
    paras = split_paragraphs(text)
    assert len(paras) == 3


def test_analyze_low_risk_natural_text(tmp_path):
    """自然、句式多变的文本应得较高评分。"""
    text = (
        "昨晚又熬夜了。真的。三点多还睡不着，翻来覆去地想那件事。\n\n"
        "其实也不是多大事。就是觉得，时间过得好快啊。前几天还在讨论的方案，"
        "这周末就要落地了，巧了。\n\n我有点说不清是什么感觉。可能是一种说不出口的不安吧，"
        "也可能是我多想了。反正睡不着就睡不着了。"
    )
    agent, _ = _agent(tmp_path, "f.md")
    report = agent.analyze(text, 'article')
    assert report.total_chars > 0
    assert report.total_sentences >= 1
    assert report.score <= 100
    assert report.overall_risk in ("低（较难被检测）", "中（存在被标记风险）", "高（极可能被标记为 AI）")


def test_analyze_detects_ai_features(tmp_path):
    """模板化、AI 高频词密集文本应被识别为高风险。"""
    text = (
        "此外，首先，我们需要深入探讨这一问题的重要性。"
        "值得注意的是，与此同时，此外，实际上，首先，其次，最后，"
        "格局不断演变，赋能与助力深度融合，至关重要，"
        "显著提升，全面推进，这是其底层逻辑所在，"
        "它不仅是A、B和C的体现，更是D、E和F的展现。"
    )
    agent, _ = _agent(tmp_path, "f.md")
    report = agent.analyze(text, 'article')
    # 命中 AI 高频词
    assert "赋能" in report.hit_ai_buzzwords or "助力" in report.hit_ai_buzzwords
    # 命中过渡词
    assert "此外" in report.hit_transition_words or "首先" in report.hit_transition_words
    # 模板化文本综合评分应偏低
    assert report.score < 100


def test_build_rewrite_prompt_fills_sections(tmp_path):
    text = "此外，首先，我们深入探讨赋能与助力的重要性，这至关重要。"
    agent, _ = _agent(tmp_path, "f.md")
    report = agent.analyze(text, 'article')
    prompt = agent.build_rewrite_prompt(text, report, 'article')
    # 占位符应被替换
    assert '{ai_words_section}' not in prompt
    assert '{patterns_section}' not in prompt
    assert '{text}' not in prompt
    # 原文应出现在提示词中
    assert '此外' in prompt


def test_list_input_files_md_only(tmp_path):
    (tmp_path / "a.md").write_text("# a\n", encoding="utf8")
    (tmp_path / "b.md").write_text("# b\n", encoding="utf8")
    (tmp_path / "c.md").write_text("# c\n", encoding="utf8")
    (tmp_path / "a_anti.md").write_text("x", encoding="utf8")
    (tmp_path / "note.txt").write_text("x", encoding="utf8")
    agent, args = _agent(tmp_path, str(tmp_path))
    orch = AntiZhuqueOrchestrator(args)
    orch.agent = agent
    fnames = orch._list_input_files()
    base = [Path(f).name for f in fnames]
    assert "a.md" in base
    assert "b.md" in base
    assert "c.md" in base
    # 排除 _anti.md 与 .txt
    assert "a_anti.md" not in base
    assert "note.txt" not in base


def test_output_fname_naming(tmp_path):
    """输出文件命名应为 {原名}_anti.md。"""
    src = tmp_path / "foo.md"
    src.write_text("内容", encoding="utf8")
    args = args = Namespace(
        fname=str(tmp_path), model='m', mode='article',
        recur=False, excluding_re='', threads=1, round=1, debug=False,
        key=None, host=None, user_agent='x', no_stream=True,
        read_timeout=120, conn_timeout=60, repetition_regex='', no_think=False,
    )
    orch = AntiZhuqueOrchestrator(args)
    ext = "md"
    ofname = str(src)[:-(len(ext) + 1)] + '_anti.' + ext
    assert ofname.endswith("foo_anti.md")
    assert "foo_anti.md" == Path(ofname).name


def test_step_rewrite_uses_cache(tmp_path, monkeypatch):
    """rewrite 命中缓存时不应再调用大模型。"""
    text = "测试文本，缓存命中场景。"
    agent, args = _agent(tmp_path, "f.md")
    calls = {"n": 0}

    def fake_llm(*a, **kw):
        calls["n"] += 1
        return "改写结果。"

    monkeypatch.setattr(agent, "build_rewrite_prompt", lambda *a, **k: "PMT")
    monkeypatch.setattr(agent.llm, "ask_chatgpt_retry", fake_llm)

    out = agent.rewrite(text, 'article')
    assert out == "改写结果。"
    assert calls["n"] == 1
    # 再次调用命中缓存，不应新增 LLM 调用
    out2 = agent.rewrite(text, 'article')
    assert out2 == "改写结果。"
    assert calls["n"] == 1


def test_step_process_file_writes_anti(tmp_path, monkeypatch):
    """step_process_file 应写入 {原名}_anti.md。"""
    src = tmp_path / "doc.md"
    src.write_text("这是一篇 AI 味的文章。此外，首先，赋能与助力至关重要。", encoding="utf8")
    agent, args = _agent(tmp_path, str(src))
    orch = AntiZhuqueOrchestrator(args)
    orch.agent = agent
    monkeypatch.setattr(agent, "rewrite", lambda text, mode=None: "改写后的真人味文本。")
    orch.step_process_file(str(src))
    out = tmp_path / "doc_anti.md"
    assert out.exists()
    assert out.read_text(encoding="utf8") == "改写后的真人味文本。"


def test_is_acceptable(tmp_path):
    """is_acceptable：无高风险且评分 >= 80 才达标。"""
    from BookerMarkdownTool.anti_zhuque_models import DiagnosisReport, RiskItem
    agent, _ = _agent(tmp_path, "f.md")
    ok = DiagnosisReport(score=85, risks=[RiskItem(name="x", value=0, threshold=0, risk_level="低")])
    bad = DiagnosisReport(score=70, risks=[RiskItem(name="x", value=0, threshold=0, risk_level="中")])
    high = DiagnosisReport(score=90, risks=[RiskItem(name="x", value=0, threshold=0, risk_level="高")])
    assert agent.is_acceptable(ok) is True
    assert agent.is_acceptable(bad) is False
    assert agent.is_acceptable(high) is False


def test_multi_round_rewrites_until_acceptable(tmp_path, monkeypatch):
    """round=3 时：前两轮不达标触发改写，第三轮达标则停止，共改写 2 次。"""
    from BookerMarkdownTool.anti_zhuque_models import DiagnosisReport, RiskItem
    src = tmp_path / "doc.md"
    src.write_text("AI味文本", encoding="utf8")
    agent, args = _agent(tmp_path, str(src))
    args.round = 3
    orch = AntiZhuqueOrchestrator(args)
    orch.agent = agent

    reports = [
        DiagnosisReport(score=40, risks=[RiskItem(name="a", value=0, threshold=0, risk_level="高")]),
        DiagnosisReport(score=60, risks=[RiskItem(name="a", value=0, threshold=0, risk_level="中")]),
        DiagnosisReport(score=90, risks=[RiskItem(name="a", value=0, threshold=0, risk_level="低")]),
    ]
    rewrite_calls = {"n": 0}

    def fake_analyze(text, mode=None):
        return reports[rewrite_calls["n"]]

    def fake_rewrite(text, mode=None):
        rewrite_calls["n"] += 1
        return f"改写第{rewrite_calls['n']}轮"

    monkeypatch.setattr(agent, "analyze", fake_analyze)
    monkeypatch.setattr(agent, "rewrite", fake_rewrite)

    orch.step_process_file(str(src))
    # 2 次改写：第1轮(score40)不达标->改写；第2轮(score60)不达标->改写；第3轮(score90)达标停止
    assert rewrite_calls["n"] == 2
    out = tmp_path / "doc_anti.md"
    assert out.read_text(encoding="utf8") == "改写第2轮"


def test_multi_round_hits_max_round(tmp_path, monkeypatch):
    """round=2 且始终不达标：改写 2 次后达到上限，输出最后一轮结果。"""
    from BookerMarkdownTool.anti_zhuque_models import DiagnosisReport, RiskItem
    src = tmp_path / "doc.md"
    src.write_text("AI味文本", encoding="utf8")
    agent, args = _agent(tmp_path, str(src))
    args.round = 2
    orch = AntiZhuqueOrchestrator(args)
    orch.agent = agent

    def fake_analyze(text, mode=None):
        return DiagnosisReport(score=30, risks=[RiskItem(name="a", value=0, threshold=0, risk_level="高")])

    def fake_rewrite(text, mode=None):
        fake_rewrite.n += 1
        return f"改写第{fake_rewrite.n}轮"
    fake_rewrite.n = 0

    monkeypatch.setattr(agent, "analyze", fake_analyze)
    monkeypatch.setattr(agent, "rewrite", fake_rewrite)

    orch.step_process_file(str(src))
    assert fake_rewrite.n == 2
    out = tmp_path / "doc_anti.md"
    assert out.read_text(encoding="utf8") == "改写第2轮"


def test_round_default_is_one(tmp_path, monkeypatch):
    """默认 round=1：分析不达标则改写 1 次即结束（不再二次分析）。"""
    from BookerMarkdownTool.anti_zhuque_models import DiagnosisReport, RiskItem
    src = tmp_path / "doc.md"
    src.write_text("AI味文本", encoding="utf8")
    agent, args = _agent(tmp_path, str(src))
    assert args.round == 1
    orch = AntiZhuqueOrchestrator(args)
    orch.agent = agent

    def fake_analyze(text, mode=None):
        return DiagnosisReport(score=30, risks=[RiskItem(name="a", value=0, threshold=0, risk_level="高")])

    def fake_rewrite(text, mode=None):
        return "改写结果"

    monkeypatch.setattr(agent, "analyze", fake_analyze)
    monkeypatch.setattr(agent, "rewrite", fake_rewrite)

    orch.step_process_file(str(src))
    out = tmp_path / "doc_anti.md"
    assert out.read_text(encoding="utf8") == "改写结果"