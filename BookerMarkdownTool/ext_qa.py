# -*- coding: utf-8 -*-
"""ext-qa 子命令编排器：从 Markdown 独立抽取"评测用 QA"。

采用"编排器 + 智能体"模式：
  - LLM 调用全部收敛在 ExtQaAgent；
  - 编排器负责 扫描 -> 文件级并发 -> 单文件流水线(切块/抽单元/出题/质检改写/去重/落盘)
    -> 统计，并做阶段级 YAML 缓存与错误隔离。

单文件流水线（step_xxx）：
  step_read_chunk       切块（避开代码块内部切分，相邻块带 overlap 上下文）
  step_extract_units    每块抽取经验单元（ngram>0.9 去重，每块截断）
  step_generate         每单元出 1 题（按题型轮转，候选总数封顶）
  step_qc_and_rewrite   每题质检；不通过/高污染触发改写，改写后复检
  step_dedup            题干 ngram>0.85 去重 + 能力/题型/难度均衡截断
  step_write            写每文件 QAFileResult JSON，追加汇总/错误 JSONL
"""

import os
import re
import json
import logging
import threading
import traceback
import fnmatch
from os import path
from datetime import datetime
from collections import OrderedDict
from typing import List, Optional
from concurrent.futures import ThreadPoolExecutor

from .util import (
    read_text, write_text, md5,
    split_md_lines, group_chunks, ngram_jaccard,
    read_yaml_model, write_yaml_model,
)
from .openai import logger as oai_logger
from .ext_qa_agent import ExtQaAgent
from .ext_qa_pmt import EXT_QA_PROMPT_VERSION
from .ext_qa_models import (
    MDChunk, QAUnit, QACandidate, QCDecision, QARecord,
    QAFileResult, QAStats, QCCacheEntry,
    QUESTION_TYPES, CAPABILITIES,
)

logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s][%(name)s][%(levelname)s] %(message)s'
)
logger = logging.getLogger(__name__)

# 默认排除的目录（相对 basename 匹配）
_EXCLUDED_DIRS = ('.git', 'node_modules', '.cache', '__pycache__')


class ExtQaOrchestrator:
    """编排器：把每个 md 独立跑一遍 QA 抽取流水线，输出每文件 QA JSON。"""

    def __init__(self, args):
        self.args = args
        self.agent = ExtQaAgent(args)
        self._lock = threading.Lock()

        self.question_types = self._parse_types(getattr(args, 'question_types', ''))
        self.capabilities = self._parse_caps(getattr(args, 'capabilities', ''))
        # max_candidates 为 0/None 时回落到 max_questions * 2
        self.max_candidates = (args.max_candidates or args.max_questions * 2)
        self.cache_root = (args.cache_dir or path.join(args.output, '.ext_qa_cache'))
        self.recur = not getattr(args, 'no_recursive', False)

        # 扫描阶段填充
        self.is_single_file = False
        self.base_dir = path.abspath(args.path)

    # ── 参数解析辅助 ────────────────────────────────────

    @staticmethod
    def _parse_types(raw: str) -> List[str]:
        """--question-types：空为全部七类；否则按逗号分隔。"""
        if not raw:
            return list(QUESTION_TYPES)
        items = [x.strip() for x in re.split(r'[,，]', raw) if x.strip()]
        return items or list(QUESTION_TYPES)

    @staticmethod
    def _parse_caps(raw: str) -> List[str]:
        """--capabilities：空为自动（不过滤）；否则按逗号分隔作为白名单。"""
        if not raw:
            return []
        return [x.strip() for x in re.split(r'[,，]', raw) if x.strip()]

    @staticmethod
    def _merge_tags(a: Optional[List[str]], b: Optional[List[str]]) -> List[str]:
        return list(OrderedDict.fromkeys((a or []) + (b or [])))

    # ── 扫描 ────────────────────────────────────────────

    def _scan(self) -> List[str]:
        """解析输入，返回排序后的 md 文件绝对路径列表。"""
        args = self.args
        p = args.path
        out_abs = path.abspath(args.output)
        cache_abs = path.abspath(self.cache_root)

        if path.isfile(p):
            self.is_single_file = True
            self.base_dir = path.dirname(path.abspath(p))
            files = [p] if fnmatch.fnmatch(path.basename(p), args.pattern) else []
        elif path.isdir(p):
            self.is_single_file = False
            self.base_dir = path.abspath(p)
            files = self._walk(p, out_abs, cache_abs)
        else:
            files = []

        files = [
            f for f in files
            if self._outside(f, out_abs) and self._outside(f, cache_abs)
        ]
        return sorted(files)

    def _walk(self, root: str, out_abs: str, cache_abs: str) -> List[str]:
        files = []
        for rt, dirs, fs in os.walk(root):
            if self.recur:
                keep = []
                for d in dirs:
                    full = path.join(rt, d)
                    base = path.basename(full)
                    if d.startswith('.') or base in _EXCLUDED_DIRS:
                        continue
                    if path.abspath(full) in (out_abs, cache_abs):
                        continue
                    keep.append(d)
                dirs[:] = keep
            else:
                dirs[:] = []
            for f in fs:
                if fnmatch.fnmatch(f, self.args.pattern):
                    files.append(path.join(rt, f))
        return files

    @staticmethod
    def _outside(f: str, excluded: str) -> bool:
        af = path.abspath(f)
        return not (af == excluded or af.startswith(excluded + os.sep))

    # ── 缓存目录 / 阶段缓存 ─────────────────────────────

    def _cache_dir(self, source_md5: str) -> str:
        """每来源 + 关键参数 一个缓存目录（键变化即失效）。

        用单个 md5 收敛全部键位，避免 Windows 单目录名 >255 字符限制。
        """
        raw = '|'.join([
            source_md5, self.args.oai_model, EXT_QA_PROMPT_VERSION,
            str(self.args.chunk_size), str(self.args.overlap),
            str(self.args.max_units_per_chunk), str(self.args.max_questions),
            str(self.max_candidates),
            ','.join(self.question_types), ','.join(self.capabilities),
        ])
        return path.join(self.cache_root, md5(raw))

    @staticmethod
    def _load_stage(cdir: str, stage: str, model, force: bool):
        if force:
            return None
        return read_yaml_model(path.join(cdir, stage + '.yaml'), model)

    @staticmethod
    def _save_stage(cdir: str, stage: str, obj):
        write_yaml_model(path.join(cdir, stage + '.yaml'), obj)

    # ── 流水线：切块 ─────────────────────────────────────

    def _build_chunks(self, display: str, md: str) -> List[MDChunk]:
        lines = split_md_lines(md)
        groups = group_chunks(lines, self.args.chunk_size)
        ov = self.args.overlap
        chunks: List[MDChunk] = []
        base_start = 1
        for i, g in enumerate(groups):
            start_line = base_start
            end_line = start_line + g.count('\n')  # 近似行号
            text = g
            if ov > 0 and i > 0:
                text = groups[i - 1][-ov:] + '\n\n' + g
            chunks.append(MDChunk(
                chunk_id=f'c{i + 1}', source_file=display,
                start_line=start_line, end_line=end_line, text=text,
            ))
            base_start = end_line + 1
        return chunks

    def step_read_chunk(self, display: str, md: str,
                        stats: QAStats, cdir: str) -> List[MDChunk]:
        cached = self._load_stage(cdir, 'chunks', List[MDChunk], self.args.force)
        if cached is not None:
            stats.cache_hits += 1
            return cached
        chunks = self._build_chunks(display, md)
        self._save_stage(cdir, 'chunks', chunks)
        return chunks

    # ── 流水线：抽取经验单元 ─────────────────────────────

    @staticmethod
    def _dedup_units(units: List[QAUnit]) -> List[QAUnit]:
        out, seen = [], []
        for u in units:
            q = u.evidence_quote
            if q and any(ngram_jaccard(q, s) > 0.9 for s in seen):
                continue
            out.append(u)
            if q:
                seen.append(q)
        return out

    def step_extract_units(self, chunks: List[MDChunk],
                           stats: QAStats, cdir: str) -> List[QAUnit]:
        cached = self._load_stage(cdir, 'units', List[QAUnit], self.args.force)
        if cached is not None:
            stats.cache_hits += 1
            return cached
        all_units: List[QAUnit] = []
        for ch in chunks:
            units = self.agent.extract_units(ch)      # LLM
            stats.llm_calls += 1
            all_units.extend(units[:self.args.max_units_per_chunk])
        all_units = self._dedup_units(all_units)
        self._save_stage(cdir, 'units', all_units)
        return all_units

    # ── 流水线：生成候选题 ───────────────────────────────

    def step_generate(self, units: List[QAUnit],
                      stats: QAStats, cdir: str) -> List[QACandidate]:
        cached = self._load_stage(cdir, 'questions', List[QACandidate], self.args.force)
        if cached is not None:
            stats.cache_hits += 1
            return cached
        cands: List[QACandidate] = []
        types = self.question_types
        for i, u in enumerate(units):
            if len(cands) >= self.max_candidates:
                break
            tp = types[i % len(types)]
            new = self.agent.generate_questions(u, [tp], 1)   # LLM
            stats.llm_calls += 1
            if new:
                c = new[0]
                c.type = c.type or tp
                cands.append(c)
        self._save_stage(cdir, 'questions', cands)
        return cands

    # ── 流水线：质检 + 抗记忆改写 ───────────────────────

    @staticmethod
    def _pick_unit(cand: QACandidate, unit_by_id: dict,
                   units: List[QAUnit]) -> QAUnit:
        for uid in cand.evidence_unit_ids:
            if uid in unit_by_id:
                return unit_by_id[uid]
        return units[0] if units else QAUnit()

    @staticmethod
    def _survivors(entries: List[QCCacheEntry]) -> List[QACandidate]:
        return [e.candidate for e in entries if e.decision.is_pass]

    def step_qc_and_rewrite(self, cands: List[QACandidate],
                            units: List[QAUnit],
                            stats: QAStats, cdir: str) -> List[QACandidate]:
        cached = self._load_stage(cdir, 'qc', List[QCCacheEntry], self.args.force)
        if cached is not None:
            stats.cache_hits += 1
            return self._survivors(cached)

        unit_by_id = {u.unit_id: u for u in units}
        entries: List[QCCacheEntry] = []
        for cand in cands:
            unit = self._pick_unit(cand, unit_by_id, units)
            decision = self.agent.qc_question(cand, unit)    # LLM
            stats.llm_calls += 1
            final_cand = cand
            rewritten = False

            need_rewrite = (
                (not decision.is_pass and bool(decision.fix_suggestion))
                or cand.pollution_risk == '高'
            )
            if need_rewrite:
                new_cand = self.agent.rewrite_question(cand, unit)   # LLM
                stats.llm_calls += 1
                if new_cand is not None:
                    rewritten = True
                    stats.rewritten += 1
                    final_cand = new_cand
                    re_dec = self.agent.qc_question(final_cand, unit)  # LLM 复检
                    stats.llm_calls += 1
                    if final_cand.pollution_risk == '高':
                        if self.args.keep_high_pollution:
                            decision = re_dec
                            decision.is_pass = True
                            decision.final_risk_tags = self._merge_tags(
                                re_dec.final_risk_tags, ['高污染-待人工复核'])
                            final_cand.needs_human = True
                        else:
                            decision = QCDecision(
                                question_id=final_cand.question_id,
                                is_pass=False,
                                reasons=list(re_dec.reasons) + ['仍为高污染，默认丢弃'],
                                final_risk_tags=re_dec.final_risk_tags,
                            )
                    else:
                        decision = re_dec
                else:
                    # 模型判定改写后证据不支持；若为高污染且未开启保留，明确丢弃
                    if cand.pollution_risk == '高' and not self.args.keep_high_pollution:
                        decision = QCDecision(
                            question_id=cand.question_id, is_pass=False,
                            reasons=list(decision.reasons) + ['改写后证据不支持且为高污染，默认丢弃'],
                            final_risk_tags=list(decision.final_risk_tags),
                        )
            if decision.is_pass and (decision.priority_human_review or final_cand.needs_human):
                final_cand.needs_human = True
            entries.append(QCCacheEntry(candidate=final_cand, decision=decision, rewritten=rewritten))

        self._save_stage(cdir, 'qc', entries)
        return self._survivors(entries)

    # ── 流水线：去重 + 均衡截断 ──────────────────────────

    def step_dedup(self, survivors: List[QACandidate]) -> List[QACandidate]:
        if self.capabilities:
            survivors = [c for c in survivors if c.capability in self.capabilities]
        deduped, seen = [], []
        for c in survivors:
            stem = c.question
            if stem and any(ngram_jaccard(stem, s) > 0.85 for s in seen):
                continue
            deduped.append(c)
            if stem:
                seen.append(stem)
        return self._select_diverse(deduped, self.args.max_questions)

    @staticmethod
    def _select_diverse(cands: List[QACandidate], max_n: int) -> List[QACandidate]:
        """超限则按 能力维度 -> 题型 -> 难度 轮转挑选，保留多样性。"""
        if len(cands) <= max_n:
            return cands
        dobject = {'低': 0, '中': 1, '高': 2}
        cap_buckets: 'OrderedDict[str, list]' = OrderedDict()
        for c in cands:
            cap_buckets.setdefault(c.capability or '未知', []).append(c)
        rings = []
        for lst in cap_buckets.values():
            by_type: 'OrderedDict[str, list]' = OrderedDict()
            for c in lst:
                by_type.setdefault(c.type or '未知', []).append(c)
            for tl in by_type.values():
                tl.sort(key=lambda c: dobject.get(c.difficulty, 1))
            rows = list(by_type.values())
            max_len = max(len(r) for r in rows)
            merged, idx = [], 0
            while idx < max_len:
                for r in rows:
                    if idx < len(r):
                        merged.append(r[idx])
                idx += 1
            rings.append(merged)
        out: List[QACandidate] = []
        ridx = 0
        max_ring = max((len(ring) for ring in rings), default=0)
        while len(out) < max_n and ridx < max_ring:
            for ring in rings:
                if ridx < len(ring):
                    out.append(ring[ridx])
                    if len(out) >= max_n:
                        break
            ridx += 1
        return out

    # ── 输出路径 / 落盘 ──────────────────────────────────

    def _out_path(self, f: str) -> str:
        rel = path.relpath(path.abspath(f), self.base_dir)
        rel = path.splitext(rel)[0] + '.qa.json'
        return path.join(self.args.output, rel)

    def _to_record(self, cand: QACandidate, result: QAFileResult) -> QARecord:
        d = cand.model_dump()
        return QARecord(
            **d,
            source_file=result.source_file, source_md5=result.source_md5,
            model=result.model, created_at=result.created_at,
            prompt_version=result.prompt_version,
        )

    def step_write(self, result: QAFileResult, f: str):
        out_path = self._out_path(f)
        tmp = out_path + '.tmp'
        write_text(tmp, json.dumps(result.model_dump(), ensure_ascii=False, indent=2))
        os.replace(tmp, out_path)
        with self._lock:
            if self.args.format in ('jsonl', 'both') and result.questions:
                with open(path.join(self.args.output, '_all.jsonl'), 'a', encoding='utf8') as fh:
                    for q in result.questions:
                        fh.write(json.dumps(q.model_dump(), ensure_ascii=False) + '\n')
            if result.errors:
                with open(path.join(self.args.output, '_errors.jsonl'), 'a', encoding='utf8') as fh:
                    fh.write(json.dumps(
                        {'source_file': result.source_file, 'errors': result.errors},
                        ensure_ascii=False) + '\n')

    # ── 单文件流水线 ─────────────────────────────────────

    def _process_one(self, f: str) -> QAFileResult:
        display = path.relpath(path.abspath(f), self.base_dir)
        md = read_text(f) or ''
        source_md5 = md5(md)
        result = QAFileResult(
            source_file=display, source_md5=source_md5,
            model=self.args.oai_model,
            created_at=datetime.now().isoformat(timespec='seconds'),
            prompt_version=EXT_QA_PROMPT_VERSION,
        )
        stats = result.stats
        cdir = self._cache_dir(source_md5)
        try:
            chunks = self.step_read_chunk(display, md, stats, cdir)
            stats.chunks = len(chunks)
            units = self.step_extract_units(chunks, stats, cdir)
            stats.units = len(units)
            cands = self.step_generate(units, stats, cdir)
            stats.candidates = len(cands)
            survivors = self.step_qc_and_rewrite(cands, units, stats, cdir)
            kept = self.step_dedup(survivors)
            stats.kept = len(kept)
            stats.dropped = len(cands) - len(kept)
            result.units = units
            result.questions = [self._to_record(c, result) for c in kept]
        except Exception as ex:
            result.errors.append(str(ex)[:500] + '\n' + (traceback.format_exc()[-1500:]))
            stats.errors += 1
        self.step_write(result, f)
        logger.info(
            f'{display}: 块 {stats.chunks} · 单元 {stats.units} · 候选 {stats.candidates} '
            f'· 保留 {stats.kept} · LLM {stats.llm_calls} · 缓存 {stats.cache_hits}'
            + (f' · 错误 {len(result.errors)}' if result.errors else '')
        )
        return result

    # ── 主流程 ──────────────────────────────────────────

    def run(self) -> int:
        a = self.args
        logger.info(
            'ext-qa path=%s output=%s workers=%s chunk_size=%s overlap=%s '
            'max_units_per_chunk=%s max_questions=%s max_candidates=%s '
            'question_types=%s capabilities=%s force=%s dry_run=%s format=%s '
            'keep_high_pollution=%s fail_fast=%s',
            a.path, a.output, a.workers, a.chunk_size, a.overlap,
            a.max_units_per_chunk, a.max_questions, self.max_candidates,
            a.question_types, a.capabilities, a.force, a.dry_run, a.format,
            a.keep_high_pollution, a.fail_fast,
        )
        files = self._scan()
        if not files:
            logger.warning('未找到匹配的 md 文件')
            return 0
        logger.info(f'共 {len(files)} 个文件')
        if self.args.dry_run:
            for f in files:
                logger.info(f'  [dry-run] {path.relpath(path.abspath(f), self.base_dir)}')
            return 0

        os.makedirs(self.args.output, exist_ok=True)
        os.makedirs(self.cache_root, exist_ok=True)

        pool = ThreadPoolExecutor(max_workers=self.args.workers)
        futures = [pool.submit(self._process_one, f) for f in files]
        ok = fail = 0
        tot_llm = tot_cache = tot_kept = 0
        for i, fut in enumerate(futures):
            res = fut.result()
            tot_llm += res.stats.llm_calls
            tot_cache += res.stats.cache_hits
            tot_kept += res.stats.kept
            if res.errors:
                fail += 1
            else:
                ok += 1
            if res.errors and self.args.fail_fast:
                logger.warning('fail-fast：停止处理剩余 %d 个文件', len(futures) - i - 1)
                for rest in futures[i + 1:]:
                    rest.cancel()
                break
        pool.shutdown()
        logger.info(
            f'[*] 完成：成功 {ok} / 失败 {fail}，LLM 调用 {tot_llm}，'
            f'缓存命中 {tot_cache}，保留题 {tot_kept}'
        )
        return 0


def ext_qa_hdl(args):
    """子命令入口：按 --log-level 设日志级别（-D 覆盖为 DEBUG），运行编排器。"""
    lvl = getattr(logging, str(getattr(args, 'log_level', 'INFO')).upper(), logging.INFO)
    if getattr(args, 'debug', False):
        lvl = logging.DEBUG
    logger.setLevel(lvl)
    oai_logger.setLevel(lvl)
    return ExtQaOrchestrator(args).run()


def reg_subparser(subparsers):
    p = subparsers.add_parser(
        "ext-qa",
        help="从 Markdown 独立抽取评测用 QA（切块/抽单元/出题/质检改写/去重）",
    )
    p.add_argument("path", help="单个 .md 文件或包含 .md 的目录")
    p.add_argument("-o", "--output", default="qa_out", help="输出目录 (默认: qa_out)")
    p.add_argument("--pattern", default="*.md", help="目录匹配模式 (默认: *.md)")
    p.add_argument("--no-recursive", action='store_true', help="目录不递归（默认递归）")
    p.add_argument("--workers", type=int, default=4, help="文件级并发数 (默认: 4)")
    p.add_argument("--chunk-size", type=int, default=6000, help="单块最大字符数 (默认: 6000)")
    p.add_argument("--overlap", type=int, default=300, help="相邻块上下文重叠字符 (默认: 300)")
    p.add_argument("--max-units-per-chunk", type=int, default=10,
                   help="每块最多经验单元数 (默认: 10)")
    p.add_argument("--max-questions", type=int, default=20,
                   help="每 md 最多保留题数 (默认: 20)")
    p.add_argument("--max-candidates", type=int, default=0,
                   help="每文件最多候选题数，控制成本（0 表示 max_questions*2，默认: 0）")
    p.add_argument("--question-types", default="",
                   help="逗号分隔题型；空为全部七类 (默认: 空)")
    p.add_argument("--capabilities", default="",
                   help="逗号分隔能力白名单；空为自动不过滤 (默认: 空)")
    p.add_argument("--cache-dir", default="",
                   help="缓存目录 (默认: <output>/.ext_qa_cache)")
    p.add_argument("--force", action='store_true', help="忽略缓存并覆盖输出")
    p.add_argument("--dry-run", action='store_true', help="只列文件，不调用 LLM")
    p.add_argument("--format", default="json", choices=["json", "jsonl", "both"],
                   help="输出格式 (默认: json)")
    p.add_argument("--keep-high-pollution", action='store_true',
                   help="保留高污染且改写失败的题（标记 needs_human），默认丢弃")
    p.add_argument("--fail-fast", action='store_true', help="单文件失败即中断（默认不中断）")
    p.add_argument("--log-level", default="INFO",
                   help="日志级别 (默认: INFO)")
    p.set_defaults(func=ext_qa_hdl)
