# -*- coding: utf-8 -*-
"""card 子命令编排器：把一个 md 文件或一个目录（递归读所有 md）转成知识卡片。

工作流（固定顺序，编排器按步骤调用智能体方法）：
  1. 列出输入 md 文件（单文件或目录）；
  2. 合并素材 -> 诊断素材质量；
  3. 调用大模型生成 {book, cards}（长素材自动分块 + 去重）；
  4. 写出 book.json / cards.json / index.html 到输出目录。
"""

import os
import re
import json
from os import path
from concurrent.futures import ThreadPoolExecutor

from .util import extname, read_text, write_text
from .openai import logger as oai_logger
from .card_agent import CardAgent, analyze_material
from .card_page import render_page
from .card_models import CardCollection

import logging
logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s][%(name)s][%(levelname)s] %(message)s'
)
logger = logging.getLogger(__name__)


class CardOrchestrator:
    """编排器：把 md 文件/目录转成知识卡片 + 展示页面。"""

    SUPPORTED_EXTS = ('md', 'markdown')

    def __init__(self, args):
        self.args = args
        self.agent = CardAgent(args)
        self.out_dir = self.agent.out_dir

    # ── 步骤 1：列出输入文件 ───────────────────────────
    def step_list_files(self):
        """列出待处理的 md 文件（单文件或目录，可递归）。"""
        args = self.args
        if path.isfile(args.fname):
            fnames = [args.fname]
        elif path.isdir(args.fname):
            if args.recur:
                fnames = [
                    path.join(rt, f)
                    for rt, _, fs in os.walk(args.fname)
                    for f in fs
                ]
            else:
                fnames = [
                    path.join(args.fname, f)
                    for f in os.listdir(args.fname)
                ]
        else:
            fnames = []
        fnames = [f for f in fnames if extname(f).lower() in self.SUPPORTED_EXTS]
        if args.excluding_re:
            fnames = [f for f in fnames if not re.search(args.excluding_re, f)]
        return sorted(fnames)

    # ── 步骤 2：合并素材 ──────────────────────────────
    def step_collect_material(self, fnames):
        """把多个 md 文件合并为一段素材，带文件名分隔标记。"""
        parts = []
        for f in fnames:
            text = read_text(f)
            if not text or not text.strip():
                continue
            rel = path.basename(f)
            parts.append(f'\n\n--- {rel} ---\n{text}')
        return ''.join(parts)

    # ── 步骤 3：生成卡片 ──────────────────────────────
    def step_generate(self, material):
        """诊断素材并调用大模型生成卡片集合。"""
        stats = analyze_material(material)
        logger.info(
            f'  素材 {stats["zh"]} 中文字，质量 {stats["quality"]}'
            + (f'；⚠️ {stats["warning"]}' if stats.get('warning') else '')
        )
        return self.agent.generate(material, stats), stats

    # ── 步骤 4：写出结果 ──────────────────────────────
    def step_write(self, coll: CardCollection, stats: dict):
        """写出 book.json / cards.json / index.html。"""
        os.makedirs(self.out_dir, exist_ok=True)
        book = coll.book
        # 书名兜底：取输入文件/目录名
        if not book.title:
            base = self.args.fname.rstrip('/\\')
            book.title = path.basename(base)
            if book.title.lower().endswith('.md') or book.title.lower().endswith('.markdown'):
                book.title = book.title.rsplit('.', 1)[0]

        write_text(path.join(self.out_dir, 'book.json'), json.dumps(book.model_dump(), ensure_ascii=False, indent=2))
        write_text(
            path.join(self.out_dir, 'cards.json'),
            json.dumps([c.model_dump() for c in coll.cards], ensure_ascii=False, indent=2),
        )
        page = render_page(coll, material_warning=stats.get('warning'))
        write_text(path.join(self.out_dir, 'index.html'), page)
        logger.info(f'[*] {len(coll.cards)} 张卡片已写入 {self.out_dir}')
        logger.info(f'[*] 展示页面：{path.join(self.out_dir, "index.html")}')

    def run(self):
        """主流程：列出文件 -> 合并素材 -> 生成卡片 -> 写出。"""
        logger.info(self.args)
        fnames = self.step_list_files()
        if not fnames:
            logger.critical('请提供 Markdown 文件或包含 Markdown 的目录')
            return
        logger.info(f'待处理 {len(fnames)} 个 md 文件')
        material = self.step_collect_material(fnames)
        if not material.strip():
            logger.critical('素材为空，未读到任何内容')
            return
        coll, stats = self.step_generate(material)
        if not coll.cards:
            logger.critical('大模型未生成任何卡片')
            return
        self.step_write(coll, stats)
        logger.info('[*] 已完成')


def card_handle(args):
    """子命令入口函数：创建编排器并运行。"""
    if args.debug:
        logger.setLevel(logging.DEBUG)
        oai_logger.setLevel(logging.DEBUG)
    return CardOrchestrator(args).run()


def reg_subparser(subparsers):
    p = subparsers.add_parser(
        "card",
        help="把单个 md 文件或目录（递归读所有 md）转成知识卡片，输出卡片 JSON 和展示页面 index.html",
    )
    p.add_argument("fname", help="md 文件，或包含 md 的目录")
    p.add_argument("-o", "--out", default='', help="输出目录（默认 {输入}_cards）")
    p.add_argument("-th", "--threads", type=int, default=4, help="长素材分块并发生成的线程数")
    p.add_argument("-rc", "--recur", action='store_true', help="目录是否递归读取 md")
    p.add_argument("-x", "--excluding-re", default='', help="排除文件的正则")
    p.set_defaults(func=card_handle)