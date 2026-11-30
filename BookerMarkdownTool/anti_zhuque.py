# -*- coding: utf-8 -*-
"""anti-zhuque 子命令编排器：对每个 md 文件做反朱雀检测处理（改写降 AI 率）。

工作流（固定顺序，编排器按步骤调用智能体方法）：
  1. 列出输入 md 文件（支持单文件或目录，可递归）；
  2. 逐文件：分析 AI 特征 -> 构建改写提示词 -> 调用大模型改写；
  3. 结果保存到 `{原名}_anti.md`。
"""

import re
import os
from os import path
from concurrent.futures import ThreadPoolExecutor

from .util import extname, read_text, write_text
from .openai import logger as oai_logger
from .anti_zhuque_agent import AntiZhuqueAgent

import logging
logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s][%(name)s][%(levelname)s] %(message)s'
)
logger = logging.getLogger(__name__)


class AntiZhuqueOrchestrator:
    """编排器：把每个 md 文件做反检测改写，写入 `{原名}_anti.md`。"""

    SUPPORTED_EXTS = ('md',)
    OUTPUT_MARK = '_anti.md'

    def __init__(self, args):
        self.args = args
        self.agent = AntiZhuqueAgent(args)
        self.pj_dir = self.agent.pj_dir

    def step_analyze(self, text: str):
        """分析单个 md 文件的 AI 特征并打印诊断摘要。"""
        report = self.agent.analyze(text, self.args.mode)
        logger.info(
            f'  综合评分 {report.score}/100，风险等级：{report.overall_risk}'
        )
        for r in report.risks:
            if r.risk_level != "低":
                logger.info(f'    - {r.name}（{r.risk_level}）：{r.detail}')
        return report

    def step_rewrite(self, text: str) -> str:
        """调用大模型把文本改写为降 AI 率版本。"""
        return self.agent.rewrite(text, self.args.mode)

    def step_process_file(self, fname: str):
        """处理单个文件：多轮分析-改写循环，达标或达到最大轮次后写入 `{原名}_anti.md`。"""
        ext = extname(fname)
        ofname = fname[:-(len(ext) + 1)] + '_anti.' + ext
        if path.isfile(ofname):
            logger.info(f'{fname} 已处理，跳过')
            return
        md = read_text(fname)
        if not md or not md.strip():
            logger.warn(f'{fname} 内容为空，跳过')
            return
        logger.info(f'处理 {fname}')

        current = md
        max_round = self.args.round
        for i in range(max_round):
            report = self.agent.analyze(current, self.args.mode)
            logger.info(
                f'  第 {i + 1}/{max_round} 轮分析：评分 {report.score}/100，{report.overall_risk}'
            )
            for r in report.risks:
                if r.risk_level != "低":
                    logger.info(f'    - {r.name}（{r.risk_level}）：{r.detail}')

            if self.agent.is_acceptable(report):
                logger.info(f'  第 {i + 1} 轮已达标，输出当前文本')
                break

            current = self.agent.rewrite(current, self.args.mode)
            logger.info(f'  第 {i + 1} 轮改写完成，准备下一轮分析')

        write_text(ofname, current)
        logger.info(f'[*] {ofname} 已写入')

    def _list_input_files(self):
        """列出待处理的 md 文件。"""
        args = self.args
        if path.isfile(args.fname):
            fnames = [args.fname]
        elif path.isdir(args.fname):
            fnames = [
                path.join(rt, f)
                for rt, _, fs in os.walk(args.fname)
                for f in fs
            ] if args.recur else [
                path.join(args.fname, f)
                for f in os.listdir(args.fname)
            ]
        else:
            fnames = []
        fnames = [
            f for f in fnames
            if extname(f).lower() in self.SUPPORTED_EXTS and
               not f.endswith(self.OUTPUT_MARK)
        ]
        if args.excluding_re:
            fnames = [
                f for f in fnames
                if not re.search(args.excluding_re, f)
            ]
        return fnames

    def run(self):
        """主流程：列出文件，并行做反检测改写。"""
        logger.info(self.args)
        fnames = self._list_input_files()
        if not fnames:
            logger.critical('请提供 md 文件或其目录')
            return
        pool = ThreadPoolExecutor(self.args.threads)
        hdls = [pool.submit(self.step_process_file, f) for f in fnames]
        for h in hdls:
            h.result()
        logger.info('[*] 已完成')


def anti_zhuque_handle(args):
    """子命令入口函数：创建编排器并运行。"""
    if args.debug:
        logger.setLevel(logging.DEBUG)
        oai_logger.setLevel(logging.DEBUG)
    return AntiZhuqueOrchestrator(args).run()


def reg_subparser(subparsers):
    p = subparsers.add_parser(
        "anti-zhuque",
        help="反朱雀 AI 检测：对 md 文件做降 AI 率改写，保存为 {原名}_anti.md"
    )
    p.add_argument("fname", help="md 文件名或其目录")
    p.add_argument("-t", "--threads", type=int, default=4, help="并发处理文件的线程数")
    p.add_argument(
        "-r", "--round", type=int, default=1,
        help="最大改写轮次：每轮先分析，达标则停止；不达标则改写并进入下一轮",
    )
    p.add_argument(
        "-m", "--mode",
        choices=["article", "novel", "academic"],
        default="article",
        help="场景模式 (默认: article 公众号)",
    )
    p.add_argument("-rc", "--recur", action='store_true', help="目录是否递归")
    p.add_argument("-x", "--excluding-re", default='', help="排除文件的正则")
    p.set_defaults(func=anti_zhuque_handle)