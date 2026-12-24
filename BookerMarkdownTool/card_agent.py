# -*- coding: utf-8 -*-
"""card 子命令的智能体。

封装三类能力（移植自 card-studio/server.js）：
  1. 确定性的素材诊断 / 采样 / 分块 / 去重（纯 Python，不依赖大模型）；
  2. 构建卡片生成提示词；
  3. 调用大模型把素材转成 {book, cards}，带文件缓存。
"""

import re
import os
from os import path

from .util import (
    render_prompt,
    gen_objs_md5,
    read_text,
    write_text,
    ext_code_block,
    json_dump_model,
)
from .openai import OpenAIClient
from .card_pmt import CARDS_PMT
from .card_models import CardCollection, Card, BookMeta

from pydantic import parse_obj_as


# 合法卡片类型
VALID_CARD_TYPES = ['term', 'people', 'counter', 'quote', 'action', 'tech', 'wild']

# Claude CLI 的 context 大概 200K token，给 prompt 骨架和输出留空间后素材最多约 120K 字符
MAX_MATERIAL_CHARS = 120_000


# ============================================================
#  素材诊断 / 采样
# ============================================================

def analyze_material(md: str) -> dict:
    """素材质量诊断：统计有效中文、分隔符、图片，估算质量等级。"""
    s = str(md or '')
    total = len(s)
    separators = len(re.findall(r'^-{10,}$', s, flags=re.M))
    images = len(re.findall(r'!\[.*?\]\(.*?\)', s))
    zh = len(re.findall(r'[一-龥]', s))
    zh_ratio = zh / total if total > 0 else 0
    quality = 'low' if zh < 2000 else ('medium' if zh < 15000 else 'high')
    warning = (
        f'素材有效中文仅 {zh} 字，疑似扫描 PDF 的 OCR 失败，生成的卡片仅供参考'
        if zh < 2000 else None
    )
    return {
        'total': total,
        'zh': zh,
        'separators': separators,
        'images': images,
        'zhRatio': zh_ratio,
        'quality': quality,
        'warning': warning,
    }


def compute_target_count(stats: dict) -> int:
    """根据素材质量估算一次生成的目标张数：约每 300 字一张，上限 80。"""
    if not stats or not stats.get('zh'):
        return 15
    if stats['quality'] == 'low':
        return max(5, stats['zh'] // 400)
    return min(80, max(15, stats['zh'] // 300))


def trim_material(material: str) -> str:
    """素材超过上限时均匀采样：头部+尾部完整，中间按段截取。"""
    s = str(material or '')
    if len(s) <= MAX_MATERIAL_CHARS:
        return s
    segments = 20
    budget = MAX_MATERIAL_CHARS - 200
    per_seg = budget // segments
    step = len(s) // segments
    parts = []
    for i in range(segments):
        start = i * step
        parts.append(s[start:start + per_seg])
    return '\n\n—— 略 ——\n\n'.join(parts)


# ============================================================
#  分块（H2 → H3 → 硬切）
# ============================================================

def _split_by_heading(s: str, heading_re) -> list:
    lines = s.split('\n')
    parts = []
    buf = []
    for l in lines:
        if heading_re.match(l) and buf and '\n'.join(buf).strip():
            parts.append('\n'.join(buf))
            buf = [l]
        else:
            buf.append(l)
    if buf:
        parts.append('\n'.join(buf))
    return [p for p in parts if p.strip()]


def _merge_small_chunks(parts: list, min_size: int, max_size: int) -> list:
    out = []
    cur = ''
    for p in parts:
        if not cur:
            cur = p
            continue
        if len(cur) < min_size and len(cur) + len(p) <= max_size:
            cur = cur + '\n\n' + p
        else:
            out.append(cur)
            cur = p
    if cur:
        out.append(cur)
    return out


def _hard_split(s: str, max_chars: int) -> list:
    return [s[i:i + max_chars] for i in range(0, len(s), max_chars)]


def split_material(md: str, max_chunk_chars: int = 25000) -> list:
    """按 H2 → H3 → 硬切 三级策略切分长素材。"""
    s = str(md or '')
    if len(s) <= max_chunk_chars:
        return [s]

    parts = _split_by_heading(s, re.compile(r'^##\s+'))
    parts = _merge_small_chunks(parts, max_chunk_chars // 4, max_chunk_chars)
    if all(len(p) <= max_chunk_chars for p in parts):
        return parts

    parts = [
        p2
        for p in parts
        for p2 in ([p] if len(p) <= max_chunk_chars else _split_by_heading(p, re.compile(r'^###\s+')))
    ]
    parts = _merge_small_chunks(parts, max_chunk_chars // 4, max_chunk_chars)
    if all(len(p) <= max_chunk_chars for p in parts):
        return parts

    return [
        p2
        for p in parts
        for p2 in ([p] if len(p) <= max_chunk_chars else _hard_split(p, max_chunk_chars))
    ]


# ============================================================
#  去重
# ============================================================

def dedupe_cards(cards: list) -> list:
    """同 type + 同 title 前 20 字视为重复，保留 fields 更丰富的那张，维持首次出现顺序。"""
    best = {}
    order = []
    for c in cards:
        title = str(c.get('title', '') if isinstance(c, dict) else getattr(c, 'title', '')).strip()[:20]
        ctype = (c.get('type') if isinstance(c, dict) else getattr(c, 'type', '')) or 'wild'
        key = f'{ctype}::{title}'
        fields = c.get('fields') if isinstance(c, dict) else getattr(c, 'fields', {})
        size = len(json_dump_model(fields or {}))
        if key not in best:
            order.append(key)
            best[key] = (c, size)
        elif size > best[key][1]:
            best[key] = (c, size)
    return [best[k][0] for k in order]


# ============================================================
#  智能体
# ============================================================

class CardAgent:
    """把素材转成知识卡片：素材诊断 + 提示词 + 大模型调用（带缓存）。"""

    def __init__(self, args):
        self.args = args
        self.model = args.oai_model
        self.llm = OpenAIClient.from_args(self.args)
        # 缓存目录：输出目录下的 asset
        out = getattr(args, 'out', None) or self._default_out(args.fname)
        self.out_dir = path.abspath(out)
        self.asset_dir = path.join(self.out_dir, 'asset')
        os.makedirs(self.asset_dir, exist_ok=True)

    @staticmethod
    def _default_out(fname: str) -> str:
        """默认输出目录：单文件 → {原名}_cards；目录 → {目录}_cards。"""
        base = fname.rstrip('/\\')
        if path.isdir(base):
            return base + '_cards'
        stem = base[:-(len(ext) + 1)] if (ext := _ext(base)) else base
        return stem + '_cards'

    # ── 提示词 ────────────────────────────────────────

    def build_prompt(self, material: str, target_count: int, stats: dict = None) -> str:
        """构建卡片生成提示词。"""
        material = trim_material(material)
        if stats:
            quality_line = (
                f'- 素材诊断：有效中文 {stats["zh"]} 字，质量 {stats["quality"]}'
                + (f'；⚠️ {stats["warning"]}' if stats.get('warning') else '')
            )
        else:
            quality_line = ''
        return render_prompt(
            CARDS_PMT,
            target_count=str(target_count),
            quality_line=quality_line,
            material=material,
        )

    # ── 解析 ──────────────────────────────────────────

    def parse_output(self, raw: str) -> CardCollection:
        """从大模型输出中抽取 ```json 代码块并解析为 CardCollection。"""
        s = (raw or '').strip()
        try:
            s = ext_code_block(s)
        except Exception:
            m = re.search(r'\{[\s\S]*\}', s)
            if m:
                s = m.group(0)
        coll = parse_obj_as(CardCollection, __import__('json').loads(s))
        # 归一化卡片
        norm = []
        for i, c in enumerate(coll.cards):
            ctype = c.type if c.type in VALID_CARD_TYPES else 'wild'
            norm.append(Card(
                id=c.id or f'c{i + 1}',
                type=ctype,
                title=(c.title or '未命名').strip(),
                fields=c.fields or {},
                source=c.source or '',
                tags=c.tags or [],
            ))
        return CardCollection(book=coll.book or BookMeta(), cards=norm)

    # ── 单次大模型调用 ────────────────────────────────

    def call_llm_for_cards(self, material: str, target_count: int, stats: dict = None) -> CardCollection:
        """调用大模型把素材转成卡片集合（带文件缓存）。"""
        cache_fname = path.join(
            self.asset_dir,
            'cards_' + gen_objs_md5(material, target_count) + '.json',
        )
        cached = read_text(cache_fname)
        if cached:
            return self.parse_output(cached)
        ques = self.build_prompt(material, target_count, stats)
        res = self.llm.ask_chatgpt_retry(
            ques, self.model, self.args,
            parse_output=lambda s: s,
        )
        write_text(cache_fname, res)
        return self.parse_output(res)

    # ── 调度：短素材一次，长素材分块串行 ───────────────

    def generate(self, material: str, stats: dict = None) -> CardCollection:
        """根据素材长度调度生成：短素材一次生成；长素材按 H2/H3 分块串行后去重。"""
        stats = stats or analyze_material(material)
        if stats['zh'] < 15000:
            target = compute_target_count(stats)
            return self.call_llm_for_cards(material, target, stats)

        chunks = split_material(material, 25000)
        threads = max(1, int(getattr(self.args, 'threads', 1) or 1))
        from .openai import logger as oai_logger
        from concurrent.futures import ThreadPoolExecutor

        book = None
        all_cards = []
        failed = 0

        def gen_chunk(idx):
            """并发生成单个分块，返回 (块序号, CardCollection)；失败时抛出。"""
            ch = chunks[idx]
            cst = analyze_material(ch)
            t = min(40, max(20, cst['zh'] // 500))
            return idx, self.call_llm_for_cards(ch, t, cst)

        with ThreadPoolExecutor(threads) as pool:
            futs = [pool.submit(gen_chunk, i) for i in range(len(chunks))]
            for i, f in enumerate(futs):
                try:
                    idx, r = f.result()
                    if book is None and r.book and r.book.title:
                        book = r.book
                    all_cards.extend(r.cards)
                except Exception as e:
                    failed += 1
                    oai_logger.warning(f'[chunk {i + 1}/{len(chunks)}] {e}')
        if not all_cards:
            raise RuntimeError(f'全部 {len(chunks)} 块生成失败（失败 {failed} 块）')
        deduped = dedupe_cards(all_cards)
        return CardCollection(book=book or BookMeta(), cards=deduped)


def _ext(fname: str) -> str:
    m = re.search(r'\.(\w+)$', fname)
    return m.group(1) if m else ''