# -*- coding: utf-8 -*-
"""md2wiki 批次三阶段编排测试：stub 掉 LLM 三个调用点，验证 分组/合并/收口。"""

import sys
from argparse import Namespace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from BookerMarkdownTool.md2wiki import Md2WikiOrchestrator
from BookerMarkdownTool.md2wiki_models import WikiPagePlan, WikiPageOpEntry


def write_source(root: Path, name: str, title: str, date: str) -> Path:
    """造一个待编译的归档源（sources/YYYY/MM/name.md，无 compiled 标记）。"""
    d = root / "sources" / date[:7].replace("-", "/")
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{name}.md"
    p.write_text(
        f"---\n"
        f"title: {title}\n"
        f"source: src-{name}\n"
        f"url: http://example.com/{name}\n"
        f"date: {date}\n"
        f"---\n"
        f"## 摘要\n\n摘要 {name}\n\n"
        f"## 原文\n\n正文 {name}。\n",
        encoding="utf8",
    )
    return p


def make_args(tmp_path, **overrides) -> Namespace:
    base = dict(
        wiki_dir=str(tmp_path / "wiki"),
        input_dir=None,
        limit=None,
        fix=False,
        max_chars=35000,
        categories=None,
        workers=2,
        model="fake-model",
        # OpenAIClient.from_args / agent 需要（均走 getattr 默认值，这里补齐）
        key="sk-test", host="http://localhost", user_agent="test",
        no_stream=True, read_timeout=5, conn_timeout=5,
        repetition_regex="", no_think=False,
        retry=1, temp=0.0, top_p=None, frequency_penalty=None,
        presence_penalty=None, max_tokens=None, extra_body=None,
        debug=False,
    )
    base.update(overrides)
    return Namespace(**base)


def stub_agent(orch, counts, plan_bad_titles=()):
    """把 3 个 LLM 调用点替换为可计数的 canned 实现（不发网络）。"""
    agent = orch.agent

    def fake_plan(**kw):
        counts["plan"] += 1
        if kw.get("title") in plan_bad_titles:
            raise RuntimeError(f"plan fail: {kw.get('title')}")
        return [WikiPagePlan(
            file="topic.md", action="create", focus="主题",
            category="llm-systems", tags=["x"],
        )]

    def fake_op(**kw):
        counts["op"] += 1
        return [WikiPageOpEntry(
            action="add", text="新增观点Y", where="## 概览", quote="源引文Z",
        )]

    def fake_merge(**kw):
        counts["merge"] += 1
        title = kw["file"].rsplit(".", 1)[0]
        return (
            "---\n"
            f"title: {title}\n"
            f"description: {kw.get('focus','')}\n"
            f"category: {kw.get('category','')}\n"
            "tags: [x]\n"
            "date: \"2026-01-01\"\n"
            "---\n"
            f"# {title}\n\n## 概览\n\n{kw['ops_text']}\n"
        )

    agent.plan_pages = fake_plan
    agent.make_op = fake_op
    agent.merge_page = fake_merge


def test_batch_groups_same_page_single_merge(tmp_path):
    """两篇源同落 topic.md（K=2）：各自抽 Op，但整页只合并一次；收口全绿。"""
    wiki = tmp_path / "wiki"
    counts = {"plan": 0, "op": 0, "merge": 0}
    orch = Md2WikiOrchestrator(make_args(tmp_path))
    stub_agent(orch, counts)
    write_source(wiki, "a", "文章A", "2026-01-01")
    write_source(wiki, "b", "文章B", "2026-01-02")

    n = orch.run()
    assert n == 2

    # 调用次数：规划 2、抽 Op 2、合并 1（K=2 归一）
    assert counts["plan"] == 2, counts
    assert counts["op"] == 2, counts
    assert counts["merge"] == 1, counts

    page = wiki / "pages" / "topic.md"
    assert page.is_file()
    ptxt = page.read_text(encoding="utf8")
    # Op 内容流进了页面（合并确实吃到了 2A 的意见）
    assert "新增观点Y" in ptxt
    assert "源引文Z" in ptxt
    # 两篇源的 ## 来源 都登记了
    assert "src-a" in ptxt and "src-b" in ptxt
    assert ptxt.count("## 来源") == 1 and ptxt.count("文章A") >= 1 and ptxt.count("文章B") >= 1

    # 索引重建 + 日志
    assert "[[topic]]" in (wiki / "index.md").read_text(encoding="utf8")
    log = (wiki / "log.md").read_text(encoding="utf8")
    assert log.count("ingest") == 2

    # 两篇源都标记 compiled（断点续传地基）
    for name in ("a", "b"):
        front = (wiki / "sources" / "2026" / "01" / f"{name}.md").read_text(encoding="utf8")
        assert "compiled: true" in front, front

    # 再跑一次：无待编译源，合并不再触发（幂等/续传）
    n2 = orch.run()
    assert n2 == 0
    assert counts["merge"] == 1, counts


def test_plan_failure_keeps_source_pending(tmp_path):
    """规划失败的那篇源保持待编译；其余源正常落定。"""
    wiki = tmp_path / "wiki"
    counts = {"plan": 0, "op": 0, "merge": 0}
    orch = Md2WikiOrchestrator(make_args(tmp_path))
    stub_agent(orch, counts, plan_bad_titles={"坏源C"})
    write_source(wiki, "a", "文章A", "2026-01-01")
    write_source(wiki, "b", "文章B", "2026-01-02")
    write_source(wiki, "c", "坏源C", "2026-01-03")

    orch.run()

    # 只有 a/b 合并出页面，c 规划失败被跳过
    assert (wiki / "pages" / "topic.md").is_file()
    fa = (wiki / "sources" / "2026" / "01" / "a.md").read_text(encoding="utf8")
    fc = (wiki / "sources" / "2026" / "01" / "c.md").read_text(encoding="utf8")
    assert "compiled: true" in fa
    assert "compiled" not in fc            # c 保持待编译
    assert "ingest | 坏源C" not in (wiki / "log.md").read_text(encoding="utf8")


def test_single_source_k1(tmp_path):
    """单篇源（K=1）：抽 1 次 Op、合并 1 次整页。"""
    wiki = tmp_path / "wiki"
    counts = {"plan": 0, "op": 0, "merge": 0}
    orch = Md2WikiOrchestrator(make_args(tmp_path, workers=1))
    stub_agent(orch, counts)
    write_source(wiki, "a", "文章A", "2026-01-01")

    orch.run()
    assert counts["plan"] == 1
    assert counts["op"] == 1
    assert counts["merge"] == 1
    assert (wiki / "pages" / "topic.md").is_file()


def test_cache_hit_skips_llm(tmp_path):
    """阶段 1/2A 的缓存落入 wiki/asset，命中时不再调 LLM。"""
    wiki = tmp_path / "wiki"
    asset_dir = wiki / "asset"

    calls = {"plan": 0, "op": 0}

    class FakeLLM:
        def ask_chatgpt_retry(self, ques, model, args, parse_output=None):
            if "规划" in ques or "创建或更新" in ques:
                calls["plan"] += 1
                return [{"file": "topic.md", "action": "create", "focus": "主题",
                         "category": "llm-systems", "tags": ["x"]}]
            calls["op"] += 1
            return [{"action": "add", "text": "新增观点Y", "where": "## 概览", "quote": "源引文Z"}]

    from BookerMarkdownTool.md2wiki_agent import Md2WikiAgent
    agent = Md2WikiAgent(make_args(tmp_path, wiki_dir=str(wiki)))
    agent.llm.ask_chatgpt_retry = FakeLLM().ask_chatgpt_retry

    # 阶段 1：plan_pages 写缓存
    plans = agent.plan_pages(
        index="(空)", categories="a,b",
        title="文章A", source="src-a", url="http://x",
        summary="摘要", content="正文",
    )
    assert calls["plan"] == 1, calls
    assert any(f.name.startswith("plan_") for f in asset_dir.glob("*.yaml")), asset_dir

    # 再次调用相同输入：走缓存，不再调 LLM
    agent.plan_pages(
        index="(空)", categories="a,b",
        title="文章A", source="src-a", url="http://x",
        summary="摘要", content="正文",
    )
    assert calls["plan"] == 1, f"plan 应走缓存: {calls}"

    # 阶段 2A：make_op 写缓存
    ops = agent.make_op(
        file="topic.md", focus="主题", existing="(新页面,尚无内容)",
        title="文章A", source="src-a", url="http://x",
        summary="摘要", content="正文",
    )
    assert calls["op"] == 1, calls
    assert any(f.name.startswith("op_") for f in asset_dir.glob("*.yaml")), asset_dir

    # 再次调用：走缓存
    agent.make_op(
        file="topic.md", focus="主题", existing="(新页面,尚无内容)",
        title="文章A", source="src-a", url="http://x",
        summary="摘要", content="正文",
    )
    assert calls["op"] == 1, f"op 应走缓存: {calls}"
