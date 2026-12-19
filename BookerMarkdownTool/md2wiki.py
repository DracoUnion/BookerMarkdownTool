"""Wiki 编译器：把归档源码沉淀为交叉链接的知识百科。

布局（wiki 目录下）：
  sources/YYYY/MM/*.md   归档原文（不可变的原始快照）
  pages/*.md             经润色的知识页面，以 [[wikilink]] 互相链接
  index.md               页面目录，按 frontmatter 确定性重建
  index/<category>.md    每个分类的目录切片，与 index.md 呼应
  log.md                 追加式摄取日志

LLM 只做两件事：规划要动哪些页面（JSON）、逐页撰写/合并（Markdown）。
索引与日志由代码维护，确保永不漂移。

本子命令为固定工作流：编排器按顺序调用 Md2WikiAgent 的方法。
"""

import re
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import List, Dict, Tuple
from concurrent.futures import ThreadPoolExecutor
import os
import shutil
from os import path

import yaml

from .openai import logger as oai_logger
from .md2wiki_agent import Md2WikiAgent
from .md2wiki_models import WikiPagePlan
from .util import ext_code_block, ext_cont_block, render_prompt

import logging
logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s][%(name)s][%(levelname)s] %(message)s'
)
logger = logging.getLogger(__name__)

_FRONT_RE = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
_WIKILINK_RE = re.compile(r"(?<!!)\[\[([^\]|#]+)")
_IMAGE_EMBED_RE = re.compile(r"!\[\[([^\]|#]+)\]\]")
# "## 3. 标题" / "### 3.1 标题" —— Hugo 主题自行给标题编号
_HEADING_NUM_RE = re.compile(r"^(#{2,6} )\d+(?:\.\d+)*[.、]?\s+", re.MULTILINE)

# 默认分类，索引按此分节；不在列表内的归入 uncategorized。
# 可通过 CLI `--categories "a,b,c"` 覆盖。
CATEGORIES = [
    "agent-engineering",
    "ai-security",
    "blockchain-security",
    "llm-systems",
    "program-analysis",
]

INDEX_DIR = "index"
_MAX_PAGES = 3            # 每篇归档源最多规划沉淀的页面数
_KEEP_RATIO = 0.10        # 坏链保留配额 = 全库链接出现次数 * 该比例
_UNBUILT = "（未建）"     # 坏链保留标记


# ── 序列化辅助（frontmatter 往返）──────────────────────────

def _parse_front(text: str) -> Tuple[dict, str]:
    m = _FRONT_RE.match(text)
    if not m:
        return {}, text
    meta = yaml.safe_load(m.group(1)) or {}
    return meta, text[m.end():]


def _dump_front(meta: dict, body: str) -> str:
    front = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).strip()
    return f"---\n{front}\n---\n{body}"


def _split_source_body(body: str) -> Tuple[str, str]:
    """从归档源正文中拆分出 (摘要, 全文)。"""
    if "## 原文" in body:
        summary, _, content = body.partition("## 原文")
        return summary.replace("## 摘要", "").strip(), content.strip()
    return "", body.strip()


# ── 页面目录 / 分类索引（代码侧，确定性重建）────────────────

def _page_entries(wiki_dir: Path) -> List[Tuple[str, dict]]:
    pages_dir = wiki_dir / "pages"
    pages = sorted(pages_dir.glob("*.md")) if pages_dir.exists() else []
    return [(p.stem, _parse_front(p.read_text(encoding='utf8'))[0]) for p in pages]


def _index_line(stem: str, meta: dict) -> str:
    tags = " ".join(f"`{t}`" for t in meta.get("tags") or [])
    tags = f" {tags}" if tags else ""
    return f"- [[{stem}]]{tags} — {meta.get('description', '')}"


def _normalize_categories(raw) -> List[str]:
    """把 CLI/环境变量传入的分类配置规范化为去重列表。

    为空时回退到 CATEGORIES；含路径分隔符或 Windows 文件名非法字符的
    分类名直接报错，避免写入 index/<category>.md 时逃逸目录。
    """
    if not raw:
        return list(CATEGORIES)
    if isinstance(raw, str):
        raw = re.split(r"[,，;；\s]+", raw)
    out = []
    for c in raw:
        c = str(c).strip()
        if not c or c == "uncategorized" or c in out:
            continue
        if any(ch in c for ch in '\\/:*?"<>|'):
            raise SystemExit(f"非法分类名（含路径/文件名字符）: {c!r}")
        out.append(c)
    return out or list(CATEGORIES)


class Md2WikiOrchestrator:
    """固定工作流编排器：按顺序调用 Md2WikiAgent 的各个方法。"""

    def __init__(self, args):
        self.args = args
        self.agent = Md2WikiAgent(args)
        self.categories = _normalize_categories(getattr(args, "categories", None))
        self.wiki_dir = Path(self.args.wiki_dir)
        self.wiki_dir.mkdir(parents=True, exist_ok=True)
        self.src_dir = self.wiki_dir / "sources"
        self.src_dir.mkdir(parents=True, exist_ok=True)
        self.pages_dir = self.wiki_dir / "pages"
        self.pages_dir.mkdir(parents=True, exist_ok=True)
        self.max_chars = args.max_chars
        self.limit = args.limit
        self.workers = getattr(args, "threads", 8)

    def _category_of(self, meta: dict) -> str:
        cat = meta.get("category", "")
        return cat if cat in self.categories else "uncategorized"

    # ── 步骤 0：发现待编译源 ────────────────────────────────

    def _discover_pending(self) -> List[Path]:
        input_dir = self.args.input_dir
        if input_dir:
            fnames = (
                [input_dir]
                if path.isfile(input_dir) else
                [path.join(input_dir, f) for f in os.listdir(input_dir)]
            )
            fnames = [f for f in fnames if f.endswith('.md')]
            for f in fnames:
                shutil.copy(f, str(self.src_dir))

        files = []
        for p in sorted((self.wiki_dir / "sources").rglob("*.md")):
            meta, _ = _parse_front(p.read_text(encoding='utf8'))
            if not meta.get("compiled"):
                # YAML 会把 `date: 2026-08-26` 解析为 date 对象、引号形式为 str，
                # 两种形态都存在于 sources/ 且不可比较，因此统一字符串化后排序。
                files.append((str(meta.get("date", "")), p))
        return [p for _, p in sorted(files)]

    # ── 步骤 1：规划页面 ────────────────────────────────────

    def step_plan_pages(
        self, meta: dict, summary: str, content: str,
    ) -> List[WikiPagePlan]:
        """调用 Agent 规划当前归档源要创建/更新哪些页面。"""
        index_text = (
            (self.wiki_dir / "index.md").read_text(encoding='utf8')
            if (self.wiki_dir / "index.md").exists() else "(空)"
        )
        plan = self.agent.plan_pages(
            index=index_text,
            categories=", ".join(self.categories),
            title=meta.get("title", ""),
            source=meta.get("source", ""),
            url=meta.get("url", ""),
            summary=summary,
            content=content[: self.max_chars],
        )
        # 只取前 _MAX_PAGES 个，且过滤非法文件名
        out = []
        for item in plan:
            if not item.file.endswith(".md") or "/" in item.file:
                continue
            out.append(item)
            if len(out) >= _MAX_PAGES:
                break
        return out

    # ── 步骤 2：逐页撰写/合并 ───────────────────────────────

    def _category_index(self, category: str) -> str:
        """同一分类下的页面清单，供写页面时做同类互引上下文。"""
        lines = [
            _index_line(stem, meta)
            for stem, meta in _page_entries(self.wiki_dir)
            if self._category_of(meta) == category
        ]
        return "\n".join(lines) if lines else "(该分类暂无页面)"

    def _write_single_page(
        self, meta: dict, item: WikiPagePlan,
        summary: str, content: str, pages_dir: Path,
    ) -> None:
        """调用 Agent 撰写一个页面，并做 frontmatter 规范化后落盘。"""
        page_path = pages_dir / item.file
        existing = (
            page_path.read_text(encoding='utf8') if page_path.exists() else "(新页面,尚无内容)"
        )
        category = item.category or self._category_of(_parse_front(existing)[0])

        page = self.agent.write_page(
            file=item.file,
            focus=item.focus,
            index=self._category_index(category),
            category=category,
            existing=existing,
            title=meta.get("title", ""),
            url=meta.get("url", ""),
            date=str(meta.get("date", "")),
            summary=summary,
            content=content[: self.max_chars],
        )
        page = re.sub(r"\A```(?:markdown)?\n|\n```\Z", "", page).strip() + "\n"
        page_meta, page_body = _parse_front(page)
        page_body = _HEADING_NUM_RE.sub(r"\1", page_body)
        if "description" not in page_meta:
            page_meta["description"] = item.focus[:80]
        if item.category and page_meta.get("category") not in self.categories:
            page_meta["category"] = item.category
        if item.tags and not page_meta.get("tags"):
            page_meta["tags"] = item.tags
        page_meta["updated"] = date.today().isoformat()
        page_path.write_text(_dump_front(page_meta, page_body), encoding='utf8')
        self._append_source_ref(page_path, self._current_src, meta)

    def step_write_pages(
        self, meta: dict, plan: List[WikiPagePlan],
        summary: str, content: str,
    ) -> List[str]:
        """逐页调用 Agent 撰写/合并，返回本次触碰的页面文件名。"""
        self.pages_dir.mkdir(parents=True, exist_ok=True)
        touched = []
        for item in plan:
            logger.info(f'[2] 撰写页面 {item.file}')
            self._write_single_page(meta, item, summary, content, self.pages_dir)
            touched.append(item.file)
        return touched

    # ── 步骤 3：固化来源 ────────────────────────────────────

    def _append_source_ref(
        self, page_path: Path, src_path: Path, src_meta: dict,
    ) -> None:
        """在页面末「来源」段登记本次编译用到的归档源（代码侧维护，模型不写）。"""
        relative = "../" + src_path.relative_to(self.wiki_dir).as_posix()
        text = page_path.read_text(encoding='utf8')
        if relative in text:
            return
        line = f"- [{src_meta.get('title', src_path.stem)}]({relative})"
        tail = "，".join(
            str(src_meta[k]) for k in ("source", "date") if src_meta.get(k)
        )
        if tail:
            line += f"（{tail}）"
        section = "## 来源"
        i = text.rfind(section)
        if i >= 0:
            sect = text[i + len(section):]
            m = re.search(r"^#{1,6} ", sect, flags=re.MULTILINE)
            cut = m.start() if m else len(sect)
            text = (
                text[: i + len(section)]
                + sect[:cut].rstrip() + f"\n{line}\n"
                + sect[cut:]
            )
        else:
            text = text.rstrip() + f"\n\n{section}\n\n{line}\n"
        page_path.write_text(text, encoding='utf8')

    def _append_log(self, action: str, detail: str) -> None:
        line = f"## [{date.today().isoformat()}] {action} | {detail}\n"
        with (self.wiki_dir / "log.md").open("a", encoding='utf8') as f:
            f.write(line)

    def step_finalize_source(
        self, src_path: Path, meta: dict, body: str, touched: List[str],
    ) -> None:
        """标记来源已编译，汇总页面清单并登记日志。"""
        meta["compiled"] = True
        if touched:
            meta["pages"] = sorted(set(meta.get("pages") or []) | set(touched))
        src_path.write_text(_dump_front(meta, body), encoding='utf8')
        detail = f"{meta.get('title', src_path.stem)} -> {', '.join(touched) or '(无沉淀)'}"
        self._append_log("ingest", detail)

    # ── 步骤 4：重建索引 ────────────────────────────────────

    def _rebuild_category_indexes(
        self, entries: List[Tuple[str, dict]],
    ) -> None:
        out_dir = self.wiki_dir / INDEX_DIR
        out_dir.mkdir(parents=True, exist_ok=True)
        written = set()
        for cat in self.categories + ["uncategorized"]:
            group = [(s, m) for s, m in entries if self._category_of(m) == cat]
            if not group:
                continue
            tags = sorted({str(t) for _, m in group for t in m.get("tags") or []})
            lines = [f"# {cat}", ""]
            lines.append(
                f"{len(group)} 个页面。本分类标签："
                + " ".join(f"`{t}`" for t in tags)
            )
            lines.append("")
            lines += [_index_line(s, m) for s, m in group]
            (out_dir / f"{cat}.md").write_text("\n".join(lines) + "\n", encoding='utf8')
            written.add(f"{cat}.md")
        for stale in out_dir.glob("*.md"):
            if stale.name not in written:
                stale.unlink()

    def step_rebuild_index(self) -> None:
        entries = _page_entries(self.wiki_dir)
        lines = ["# Index", ""]
        for cat in self.categories + ["uncategorized"]:
            group = [(s, m) for s, m in entries if self._category_of(m) == cat]
            if not group:
                continue
            lines += [f"## {cat}", ""]
            lines += [_index_line(s, m) for s, m in group]
            lines.append("")
        (self.wiki_dir / "index.md").write_text(
            "\n".join(lines).rstrip("\n") + "\n", encoding='utf8'
        )
        self._rebuild_category_indexes(entries)

    # ── 步骤 5（可选 --fix）：坏链修复 ─────────────────────

    def step_fix_wikilinks(self) -> None:
        """调用 Agent 进行坏链改名/删除/保留决策，并落地修复。"""
        pages = (
            {p.stem: p.read_text(encoding='utf8') for p in sorted(self.pages_dir.glob("*.md"))}
            if self.pages_dir.exists()
            else {}
        )
        broken = self._broken_link_stats(pages)[1]
        broken_count = sum(v["count"] for v in broken.values())
        if not broken:
            logger.info('[fix] 没有坏链，无需修复。')
            return

        total = self._broken_link_stats(pages)[0]
        budget = int(total * _KEEP_RATIO) if total else 0
        stems = "\n".join(sorted(pages))
        targets = sorted(broken.items(), key=lambda kv: -kv[1]["count"])
        decisions: Dict[str, dict] = {}
        remaining = budget
        for i in range(0, len(targets), 100):
            chunk = targets[i: i + 100]
            listing = "\n".join(
                f"- {t}（出现 {info['count']} 次；页面: "
                f"{', '.join(sorted(info['pages']))}）"
                for t, info in chunk
            )
            results = self.agent.fix_wikilinks(
                pages=stems,
                broken=listing,
                total=total,
                broken_count=broken_count,
                budget=max(remaining, 0),
            )
            for item in results:
                target = item.target.strip()
                action = item.action.strip()
                to = item.to.strip()
                if target not in broken or action not in ("rename", "drop", "keep"):
                    continue
                if action == "rename" and to not in pages:
                    continue
                decisions[target] = {"action": action, "to": to}
                if action == "keep":
                    remaining -= broken[target]["count"]

        existing = set(pages)
        for stem in pages:
            text = pages[stem]
            for t, d in decisions.items():
                text = self._apply_fix(text, t, d["action"], d["to"])
            text = self._strip_stale_markers(text, existing)
            if text != pages[stem]:
                (self.pages_dir / f"{stem}.md").write_text(text, encoding='utf8')
                pages[stem] = text

        counts = {"rename": 0, "drop": 0, "keep": 0}
        for d in decisions.values():
            counts[d["action"]] += 1
        unhandled = len(broken) - len(decisions)
        new_total, new_broken = self._broken_link_stats(pages)
        new_count = sum(v["count"] for v in new_broken.values())

        def pct(n: int, m: int) -> str:
            return f"{n / m * 100:.1f}%" if m else "0%"

        summary = (
            f"rename {counts['rename']} / drop {counts['drop']} "
            f"/ keep {counts['keep']} / 未处理 {unhandled}（按目标计）；"
            f"坏链 {broken_count}/{total}（{pct(broken_count, total)}）-> "
            f"{new_count}/{new_total}（{pct(new_count, new_total)}）"
        )
        logger.info(f'[fix] {summary}')
        self._append_log("fix", summary)

    @staticmethod
    def _broken_link_stats(pages: Dict[str, str]) -> Tuple[int, Dict[str, dict]]:
        """返回 (链接总出现次数, 坏链目标 -> {count, pages})。"""
        total = 0
        broken: Dict[str, dict] = {}
        for name, text in pages.items():
            for target in _WIKILINK_RE.findall(text):
                target = target.strip()
                total += 1
                if target not in pages:
                    info = broken.setdefault(target, {"count": 0, "pages": set()})
                    info["count"] += 1
                    info["pages"].add(name)
        return total, broken

    @staticmethod
    def _apply_fix(text: str, target: str, action: str, to: str = "") -> str:
        t = re.escape(target)
        if action == "rename" and to:
            return re.sub(r"\[\[" + t + r"(?=[\]|#])", f"[[{to}", text)
        if action == "drop":
            # [[t|别名]] -> 别名；[[t]] / [[t#节]] -> t；顺带清掉旧（未建）标记
            text = re.sub(r"\[\[" + t + r"\|([^\]]*)\]\](?:" + _UNBUILT + ")?", r"\1", text)
            return re.sub(r"\[\[" + t + r"(?:#[^\]]*)?\]\](?:" + _UNBUILT + ")?", target, text)
        if action == "keep":
            return re.sub(
                r"(\[\[" + t + r"(?:[|#][^\]]*)?\]\])(?!" + _UNBUILT + ")",
                r"\1" + _UNBUILT,
                text,
            )
        return text

    @staticmethod
    def _strip_stale_markers(text: str, existing: set) -> str:
        """移除目标已成为真实页面的（未建）标记。"""
        def repl(m: re.Match) -> str:
            return m.group(1) if m.group(2).strip() in existing else m.group(0)

        return re.sub(
            r"(\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\])" + _UNBUILT,
            repl, text,
        )

    # ── 批次模式：三阶段并行编排 ───────────────────────────
    # 阶段 1  规划     源 + index.md                → 每源改动页列表（源×页）
    # 阶段 2A 抽 Op    源(截断) + 目标页快照         → page-aware 修改意见 Op
    # 阶段 2B 合并     页快照 + 该页全部 Op(有序)    → 修改后整页（模型自集成）
    # 收口    标记 compiled + 重建 index + 批量日志   （code-only）
    # 不变量：源全文只在 2A 消费一次；页快照 2A/2B 都只读同一份（批次起始）。

    def _load(self, src: Path):
        """拆源为 (src, meta, body, summary, content, raw)。"""
        raw = src.read_text(encoding='utf8')
        meta, body = _parse_front(raw)
        summary, content = _split_source_body(body)
        return (src, meta, body, summary, content, raw)

    def _parallel(self, fn, items):
        """对 items 并行执行 fn；workers<=1 时退化为串行。保持输入顺序。"""
        if len(items) <= 1:
            return [fn(it) for it in items]
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            return list(pool.map(fn, items))

    def _take_snapshot(self) -> Dict[str, str]:
        """批次起始读一次 pages/*.md，供 2A/2B 共享（只读，保证定位不漂移）。"""
        snap: Dict[str, str] = {}
        if self.pages_dir.exists():
            for p in self.pages_dir.glob("*.md"):
                snap[p.name] = p.read_text(encoding='utf8')
        return snap

    def _stage_plan(self, loaded_list: List[Tuple], index_text: str) -> Dict[Path, List[WikiPagePlan]]:
        """阶段 1：并行规划每个源要动哪些页。规划失败 → 该源记 None（下次重试）。"""
        def one(ld):
            src = ld[0]
            try:
                return self.step_plan_pages(ld[1], ld[3], ld[4])
            except KeyboardInterrupt:
                raise
            except Exception as e:
                logger.warn(f'[wiki] 规划 {src.name} 失败: {e}')
                return None
        results = self._parallel(one, loaded_list)
        return {ld[0]: r for ld, r in zip(loaded_list, results)}

    def _make_pairs(
        self, loaded_list: List[Tuple], plan_map: Dict[Path, List[WikiPagePlan]],
    ) -> List[Tuple[Tuple, WikiPagePlan]]:
        """把规划摊平成 (源, 目标页) 对；同源同页去重。"""
        pairs, seen = [], set()
        for ld in loaded_list:
            src = ld[0]
            plan = plan_map.get(src)
            if not plan:
                continue
            for item in plan:
                key = (str(src), item.file)
                if key in seen:
                    continue
                seen.add(key)
                pairs.append((ld, item))
        return pairs

    def _stage_ops(self, pairs, snapshot: Dict[str, str]):
        """阶段 2A：并行为每个 (源,页) 对抽修改意见 Op。失败 → 该对记 None。"""
        def one(pair):
            (src, meta, body, summary, content, raw), item = pair
            existing = snapshot.get(item.file, "(新页面,尚无内容)")
            try:
                return self.agent.make_op(
                    file=item.file, focus=item.focus, existing=existing,
                    title=meta.get("title", ""), source=meta.get("source", ""),
                    url=meta.get("url", ""),
                    summary=summary, content=content[: self.max_chars],
                )
            except KeyboardInterrupt:
                raise
            except Exception as e:
                logger.warn(f'[wiki] 抽 Op {src.name}→{item.file} 失败: {e}')
                return None
        return self._parallel(one, pairs)

    def _group_pairs(self, pairs, ops):
        """阶段 B 前置：按目标页分组；组内按源日期固定排序。返回 (groups, content_pages)。"""
        groups: Dict[str, list] = defaultdict(list)
        for (ld, item), op in zip(pairs, ops):
            if op is None:
                continue
            if not any((e.text or e.old) for e in op):
                continue   # 该源对此页无实质改动，不进合并组
            src, meta = ld[0], ld[1]
            groups[item.file].append({
                "src": src, "meta": meta, "item": item, "ops": op,
                "date": str(meta.get("date", "")),
            })
        for members in groups.values():
            members.sort(key=lambda m: (m["date"], str(m["src"])))   # 可复现
        content_pages: Dict[Path, set] = defaultdict(set)
        for file, members in groups.items():
            for m in members:
                content_pages[m["src"]].add(file)
        return groups, dict(content_pages)

    def _resolve_category(self, members: list) -> str:
        """取该页合并成员的分类：优先用合法分类，退回第一个成员的 category。"""
        for m in members:
            c = m["item"].category
            if c in self.categories:
                return c
        return members[0]["item"].category or ""

    @staticmethod
    def _render_ops(members: list) -> str:
        """把该页名下 K 篇源的修改意见渲染成 2B 提示词里的 {ops} 段。"""
        blocks = []
        for m in members:
            meta, item = m["meta"], m["item"]
            lines = [f"### 来自《{meta.get('title', m['src'].stem)}》（{meta.get('date','')}）"]
            for e in m["ops"]:
                parts = [f"[{e.action}]"]
                if e.text:  parts.append(f"内容=「{e.text}」")
                if e.old:   parts.append(f"原说法=「{e.old}」")
                if e.where: parts.append(f"位置=「{e.where}」")
                if e.quote: parts.append(f"依据=「{e.quote}」")
                lines.append("- " + " ".join(parts))
            blocks.append("\n".join(lines))
        return "\n".join(blocks)

    def _stage_merge(self, groups: Dict[str, list], snapshot: Dict[str, str]) -> set:
        """阶段 B：并为每个目标页产整页。返回成功写回的页面文件名集合。"""
        def write_page(fm):
            file, members = fm
            existing = snapshot.get(file, "(新页面,尚无内容)")
            item0 = members[0]["item"]
            category = self._resolve_category(members)
            page = self.agent.merge_page(
                file=file, focus=item0.focus, category=category,
                existing=existing, ops_text=self._render_ops(members),
                categories=", ".join(self.categories),
            )
            # 规范化（与旧逐页路径一致）
            page = re.sub(r"\A```(?:markdown)?\n|\n```\Z", "", page).strip() + "\n"
            page_meta, page_body = _parse_front(page)
            page_body = _HEADING_NUM_RE.sub(r"\1", page_body)
            if "description" not in page_meta:
                page_meta["description"] = item0.focus[:80]
            if category and page_meta.get("category") not in self.categories:
                page_meta["category"] = category
            tags = sorted({t for mm in members for t in (mm["item"].tags or [])})
            if tags and not page_meta.get("tags"):
                page_meta["tags"] = tags
            page_meta["updated"] = date.today().isoformat()
            page_path = self.pages_dir / file
            page_path.write_text(_dump_front(page_meta, page_body), encoding='utf8')
            for mm in members:
                self._append_source_ref(page_path, mm["src"], mm["meta"])
            return file

        def safe(fm):
            try:
                return write_page(fm)
            except KeyboardInterrupt:
                raise
            except Exception as e:
                logger.warn(f'[wiki] 合并 {fm[0]} 失败: {e}')
                return None

        results = self._parallel(safe, list(groups.items()))
        return {r for r in results if r is not None}

    def _mark_compiled(self, src, meta, body, touched: set) -> None:
        """标记源已编译并登记其落定的页面（断点续传 + 批量日志）。"""
        meta["compiled"] = True
        if touched:
            meta["pages"] = sorted(set(meta.get("pages") or []) | set(touched))
        src.write_text(_dump_front(meta, body), encoding='utf8')
        detail = f"{meta.get('title', src.stem)} -> {', '.join(sorted(touched)) or '(无沉淀)'}"
        self._append_log("ingest", detail)

    def _finalize(
        self, loaded_list: List[Tuple], plan_map: Dict[Path, List[WikiPagePlan]],
        content_pages: Dict[Path, set], merged: set,
    ) -> None:
        """收口：仅当 规划成功 且 该源全部有内容的目标页都合并成功，才标记 compiled。"""
        for src, meta, body, summary, content, _raw in loaded_list:
            if plan_map.get(src) is None:
                continue                          # 规划失败 → 保持待编译
            needed = content_pages.get(src, set())
            if not (needed <= merged):
                continue                          # 有目标页没合并成功 → 保持待编译
            self._mark_compiled(src, meta, body, needed)

    # ── 主流程：批次三阶段编排 ──────────────────────────────

    def run(self) -> int:
        logger.info(self.args)

        pending = self._discover_pending()
        if self.limit:
            pending = pending[: self.limit]
        if not pending:
            logger.info('[0] 没有待编译的归档源。')
            if getattr(self.args, 'fix', False):
                self.step_fix_wikilinks()
            return 0

        # 阶段 0：批次起始页快照 + 当前索引（2A/2B 只读快照；1 只读 index）
        snapshot = self._take_snapshot()
        index_text = (
            (self.wiki_dir / "index.md").read_text(encoding='utf8')
            if (self.wiki_dir / "index.md").exists() else "(空)"
        )

        # 阶段 1：规划（per 源，全并行；读 index，不读 pages 正文）
        loaded = [self._load(src) for src in pending]
        plan_map = self._stage_plan(loaded, index_text)

        # 阶段 2A：抽 Op（per 源×页，全并行；读 源+页快照）
        pairs = self._make_pairs(loaded, plan_map)
        ops = self._stage_ops(pairs, snapshot)

        # 阶段 2B：按页合并（per 页，全并行；读 页快照 + 该页全部 Op）
        groups, content_pages = self._group_pairs(pairs, ops)
        merged = self._stage_merge(groups, snapshot)

        # 收口：标记 compiled + 批量日志；再重建一次 index
        self._finalize(loaded, plan_map, content_pages, merged)
        self.step_rebuild_index()
        if getattr(self.args, 'fix', False):
            self.step_fix_wikilinks()

        logger.info(f'[*] 已完成：{len(pending)} 篇源，{len(merged)} 页已更新')
        return len(pending)


def md2wiki(args):
    """入口函数：创建编排器并运行。"""
    if args.debug:
        logger.setLevel(logging.DEBUG)
        oai_logger.setLevel(logging.DEBUG)
    orchestrator = Md2WikiOrchestrator(args)
    orchestrator.run()


def reg_subparser(subparsers):
    parser = subparsers.add_parser(
        "wiki", help="将归档 Markdown 源码编译为交叉链接的知识百科"
    )
    parser.add_argument("wiki_dir", help="wiki 目录（含 sources/pages/index），若不存在则新建")
    parser.add_argument(
        "-c", "--max-chars", type=int, default=35_000,
        help="单次提示中原文长度上限",
    )
    parser.add_argument(
        "-l", "--limit", type=int, default=None,
        help="本次最多编译的归档源数量",
    )
    parser.add_argument(
        "-f", "--fix", action='store_true',
        help="在摄取完毕后执行坏链修复",
    )
    parser.add_argument("-i", "--input-dir", help="要添加的 MD 文件或者目录")
    parser.add_argument(
        "-th", "--threads", type=int, default=8,
        help="批次并发数（阶段 1/2A/2B 的并行度，默认 4）",
    )
    parser.add_argument(
        "--categories", default=os.environ.get("WIKI_CATEGORIES"),
        help="逗号分隔的分类列表；缺省使用内置 5 类（也可用环境变量 WIKI_CATEGORIES）",
    )
    parser.set_defaults(func=md2wiki)