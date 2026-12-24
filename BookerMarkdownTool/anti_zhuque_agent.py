# -*- coding: utf-8 -*-
"""anti-zhuque 子命令的智能体。

封装两类能力：
  1. 确定性的 AI 特征分析（纯 Python，不依赖大模型，移植自 anti-zhuque/analyzer.py）；
  2. 基于诊断结果构建改写提示词，并调用大模型完成降 AI 率改写。
"""

import re
import math
import os
from os import path

from .util import (
    render_prompt,
    gen_objs_md5,
    read_text,
    write_text,
    ext_cont_block,
)
from .openai import OpenAIClient
from .anti_zhuque_pmt import MODE_PMT_MAP
from .anti_zhuque_models import DiagnosisReport, RiskItem


# ============================================================
#  AI 特征词库（移植自 anti-zhuque/analyzer.py）
# ============================================================

# 高频 AI 过渡词/连接词
TRANSITION_WORDS = [
    "此外", "另外", "而且", "同时", "与此同时",
    "然而", "不过", "尽管如此", "但是", "虽然",
    "首先", "其次", "再次", "最后", "最终",
    "总之", "综上所述", "总而言之", "概括来说",
    "值得注意的是", "需要指出的是", "不可否认",
    "事实上", "实际上", "毫无疑问",
    "一方面", "另一方面",
]

# AI 高频词汇
AI_BUZZWORDS = [
    "至关重要", "深入探讨", "不断演变", "格局", "关键性",
    "充满活力", "宝贵的", "持久的", "展示", "彰显",
    "培养", "增强", "突出", "相互作用", "奠定基础",
    "关键角色", "核心地位", "重要意义", "深远影响",
    "不可磨灭", "深深植根于", "独特魅力", "丰富内涵",
    "蓬勃发展", "日益增长", "广泛关注", "积极推动",
    "有效促进", "显著提升", "全面推进", "深度融合",
    "赋能", "助力", "引领", "驱动", "构建",
    "生态", "闭环", "矩阵", "抓手", "底层逻辑",
    "令人叹为观止", "坐落于", "开创性", "里程碑",
]

# 公众号文章特有的 AI 味词汇
WECHAT_AI_WORDS = [
    "干货", "硬核", "建议收藏", "强烈推荐",
    "不得不说", "说实话", "毋庸置疑",
    "一文读懂", "深度解析", "全面盘点",
    "划重点", "敲黑板",
]

# 小说写作的 AI 味词汇
NOVEL_AI_WORDS = [
    "瞳孔骤缩", "倒吸一口凉气", "冷笑一声", "嘴角上扬",
    "满场死寂", "全场震惊", "空气仿佛凝固",
    "心中暗道", "不由得", "忍不住",
    "咬了咬牙", "攥紧了拳头", "眼中闪过一丝",
]

# 否定式排比模板
NEGATION_PATTERNS = [
    r"不仅仅是.*?而是",
    r"不只是.*?更是",
    r"不仅.*?而且.*?还",
    r"这不是.*?而是",
]

# 三段式模板
TRIPLE_PATTERNS = [
    r"([一-龥]+)、([一-龥]+)和([一-龥]+)",
    r"([一-龥]+)、([一-龥]+)、([一-龥]+)",
]

# 场景模式 -> 额外词库
_MODE_EXTRA_WORDS = {
    'article': WECHAT_AI_WORDS,
    'novel': NOVEL_AI_WORDS,
    'academic': [],
}


# ============================================================
#  分句/分段
# ============================================================

def split_sentences(text: str) -> list:
    """中文分句：按句号、问号、感叹号、省略号分割"""
    text = text.strip()
    parts = re.split(r'([。！？…\!\?]+)', text)
    sentences = []
    i = 0
    while i < len(parts):
        s = parts[i].strip()
        if i + 1 < len(parts) and re.match(r'^[。！？…\!\?]+$', parts[i + 1]):
            s += parts[i + 1]
            i += 2
        else:
            i += 1
        cleaned = re.sub(r'[。！？…\!\?\s]', '', s)
        if len(cleaned) >= 2:
            sentences.append(s)
    return sentences


def split_paragraphs(text: str) -> list:
    """分段：按换行符分割"""
    paras = re.split(r'\n\s*\n|\n', text)
    return [p.strip() for p in paras if len(p.strip()) > 0]


# ============================================================
#  指标计算函数
# ============================================================

def calc_burstiness(sentence_lengths: list) -> dict:
    """计算突发性(Burstiness)：句长标准差/变异系数，连续 3 句长度差异 <20% 记为均匀三连句"""
    if len(sentence_lengths) < 3:
        return {"std_dev": 0, "mean": 0, "cv": 0, "uniform_triplets": 0, "total_triplets": 0}
    mean = sum(sentence_lengths) / len(sentence_lengths)
    variance = sum((x - mean) ** 2 for x in sentence_lengths) / len(sentence_lengths)
    std_dev = math.sqrt(variance)
    cv = std_dev / mean if mean > 0 else 0
    uniform_triplets = 0
    total_triplets = len(sentence_lengths) - 2
    for i in range(total_triplets):
        trio = sentence_lengths[i:i + 3]
        trio_mean = sum(trio) / 3
        if trio_mean == 0:
            continue
        max_diff = max(abs(x - trio_mean) / trio_mean for x in trio)
        if max_diff < 0.20:
            uniform_triplets += 1
    return {
        "std_dev": round(std_dev, 2),
        "mean": round(mean, 2),
        "cv": round(cv, 3),
        "uniform_triplets": uniform_triplets,
        "total_triplets": total_triplets,
    }


def calc_transition_density(text: str, word_list: list) -> dict:
    """计算过渡词/AI 词汇密度（每千字命中数）"""
    hits = []
    for word in word_list:
        count = text.count(word)
        if count > 0:
            hits.extend([word] * count)
    total_chars = len(text)
    density = len(hits) / (total_chars / 1000) if total_chars > 0 else 0
    return {
        "hits": hits,
        "count": len(hits),
        "density_per_1k": round(density, 2),
        "unique_hits": list(set(hits)),
    }


def calc_pattern_hits(text: str) -> dict:
    """检测否定式排比、三段式等 AI 模式"""
    hits = []
    for pattern in NEGATION_PATTERNS:
        matches = re.findall(pattern, text)
        if matches:
            hits.append({"type": "否定式排比", "pattern": pattern, "count": len(matches)})
    for pattern in TRIPLE_PATTERNS:
        matches = re.findall(pattern, text)
        if matches:
            for m in matches:
                items = m if isinstance(m, tuple) else (m,)
                if all(len(item) <= 4 for item in items):
                    hits.append({"type": "三段式排列", "content": "、".join(items), "count": 1})
    return {"hits": hits, "total": sum(h["count"] for h in hits)}


def calc_sentence_structure_repetition(sentences: list) -> dict:
    """分析句式重复率：连续句是否使用相同开头/相同句式"""
    if len(sentences) < 3:
        return {
            "repetition_rate": 0, "repeated_groups": 0,
            "same_start_groups": 0, "same_pattern_groups": 0, "total_groups": 0,
        }

    def get_sentence_start(s):
        cleaned = re.sub(r'^[\"\"「『【\s]+', '', s)
        return cleaned[:3] if len(cleaned) >= 3 else cleaned

    def get_sentence_pattern(s):
        length = len(s)
        length_cat = "短" if length < 10 else ("中" if length < 25 else "长")
        ending = s[-1] if s else ""
        return f"{length_cat}_{ending}"

    same_start_groups = 0
    for i in range(len(sentences) - 2):
        starts = [get_sentence_start(sentences[j]) for j in range(i, i + 3)]
        if len(set(s[:2] for s in starts)) == 1:
            same_start_groups += 1
    same_pattern_groups = 0
    for i in range(len(sentences) - 2):
        patterns = [get_sentence_pattern(sentences[j]) for j in range(i, i + 3)]
        if len(set(patterns)) == 1:
            same_pattern_groups += 1
    total_groups = len(sentences) - 2
    repetition_rate = (same_start_groups + same_pattern_groups) / (total_groups * 2) if total_groups > 0 else 0
    return {
        "repetition_rate": round(repetition_rate, 3),
        "same_start_groups": same_start_groups,
        "same_pattern_groups": same_pattern_groups,
        "total_groups": total_groups,
    }


def calc_cross_paragraph_consistency(paragraphs: list) -> dict:
    """分析跨段一致性：各段句长/词汇丰富度的变异系数，越小越"风格统一"（AI 味）"""
    if len(paragraphs) < 2:
        return {"consistency_score": 0, "detail": "段落数不足",
                "sentence_len_cv": 0, "vocab_richness_cv": 0, "para_count": len(paragraphs)}
    para_stats = []
    for p in paragraphs:
        sents = split_sentences(p)
        lengths = [len(s) for s in sents]
        avg_len = sum(lengths) / len(lengths) if lengths else 0
        chars = re.sub(r'[^一-龥]', '', p)
        vocab_richness = len(set(chars)) / len(chars) if chars else 0
        para_stats.append({
            "avg_sentence_len": avg_len,
            "vocab_richness": vocab_richness,
            "num_sentences": len(sents),
        })
    avg_lens = [s["avg_sentence_len"] for s in para_stats]
    vocab_riches = [s["vocab_richness"] for s in para_stats]
    len_cv = (math.sqrt(sum((x - sum(avg_lens) / len(avg_lens)) ** 2 for x in avg_lens) / len(avg_lens))
              / (sum(avg_lens) / len(avg_lens))) if sum(avg_lens) > 0 else 0
    vocab_cv = (math.sqrt(sum((x - sum(vocab_riches) / len(vocab_riches)) ** 2 for x in vocab_riches) / len(vocab_riches))
                / (sum(vocab_riches) / len(vocab_riches))) if sum(vocab_riches) > 0 else 0
    consistency_score = 1 - (len_cv + vocab_cv) / 2
    return {
        "consistency_score": round(consistency_score, 3),
        "sentence_len_cv": round(len_cv, 3),
        "vocab_richness_cv": round(vocab_cv, 3),
        "para_count": len(paragraphs),
    }


# ============================================================
#  智能体
# ============================================================

class AntiZhuqueAgent:
    """封装 AI 特征分析（确定性）与降 AI 率改写（大模型调用）。"""

    def __init__(self, args):
        self.model = args.oai_model
        self.args = args
        self.mode = getattr(args, 'mode', 'article')
        self.pj_dir = (
            path.dirname(args.fname)
            if path.isfile(args.fname) else
            path.abspath(args.fname)
        )
        self.asset_dir = path.join(self.pj_dir, 'asset')
        os.makedirs(self.pj_dir, exist_ok=True)
        os.makedirs(self.asset_dir, exist_ok=True)
        self.llm = OpenAIClient.from_args(self.args)

    # ── 确定性分析 ────────────────────────────────────

    def analyze(self, text: str, mode: str = None) -> DiagnosisReport:
        """对文本进行全面 AI 特征分析，返回诊断报告。"""
        mode = mode or self.mode
        report = DiagnosisReport()
        paragraphs = split_paragraphs(text)
        sentences = split_sentences(text)
        sentence_lengths = [len(re.sub(r'[^一-龥a-zA-Z0-9]', '', s)) for s in sentences]

        report.total_chars = len(text)
        report.total_sentences = len(sentences)
        report.total_paragraphs = len(paragraphs)

        # 1. 突发性
        burst = calc_burstiness(sentence_lengths)
        risk_level = "高" if burst["cv"] < 0.2 else ("中" if burst["cv"] < 0.35 else "低")
        report.risks.append(RiskItem(
            name="突发性 (Burstiness)", value=burst["cv"], threshold=0.35, risk_level=risk_level,
            detail=f"句长标准差={burst['std_dev']}，变异系数={burst['cv']}，"
                   f"均匀三连句={burst['uniform_triplets']}/{burst['total_triplets']}",
        ))

        # 2. 过渡词密度
        trans = calc_transition_density(text, TRANSITION_WORDS)
        report.hit_transition_words = trans["unique_hits"]
        risk_level = "高" if trans["density_per_1k"] > 5 else ("中" if trans["density_per_1k"] > 3 else "低")
        report.risks.append(RiskItem(
            name="过渡词密度", value=trans["density_per_1k"], threshold=3.0, risk_level=risk_level,
            detail=f"命中 {trans['count']} 个过渡词：{', '.join(trans['unique_hits'][:10])}",
        ))

        # 3. AI 高频词
        extra_words = _MODE_EXTRA_WORDS.get(mode, [])
        ai_words = calc_transition_density(text, AI_BUZZWORDS + extra_words)
        report.hit_ai_buzzwords = ai_words["unique_hits"]
        risk_level = "高" if ai_words["density_per_1k"] > 4 else ("中" if ai_words["density_per_1k"] > 2 else "低")
        report.risks.append(RiskItem(
            name="AI 高频词密度", value=ai_words["density_per_1k"], threshold=2.0, risk_level=risk_level,
            detail=f"命中 {ai_words['count']} 个 AI 词：{', '.join(ai_words['unique_hits'][:10])}",
        ))

        # 4. AI 结构模式
        patterns = calc_pattern_hits(text)
        report.hit_patterns = patterns["hits"]
        risk_level = "高" if patterns["total"] > 3 else ("中" if patterns["total"] > 1 else "低")
        report.risks.append(RiskItem(
            name="AI 结构模式", value=patterns["total"], threshold=1, risk_level=risk_level,
            detail=f"命中 {patterns['total']} 处模式"
                   + (f"：{'、'.join(h['type'] for h in patterns['hits'][:5])}" if patterns["hits"] else ""),
        ))

        # 5. 句式重复率
        struct = calc_sentence_structure_repetition(sentences)
        risk_level = "高" if struct["repetition_rate"] > 0.3 else ("中" if struct["repetition_rate"] > 0.15 else "低")
        report.risks.append(RiskItem(
            name="句式重复率", value=struct["repetition_rate"], threshold=0.15, risk_level=risk_level,
            detail=f"相同开头={struct['same_start_groups']}，相同句式={struct['same_pattern_groups']}",
        ))

        # 6. 跨段一致性
        cross = calc_cross_paragraph_consistency(paragraphs)
        risk_level = "高" if cross["consistency_score"] > 0.85 else ("中" if cross["consistency_score"] > 0.7 else "低")
        report.risks.append(RiskItem(
            name="跨段一致性", value=cross["consistency_score"], threshold=0.7, risk_level=risk_level,
            detail=f"句长段间CV={cross['sentence_len_cv']}，词汇丰富度段间CV={cross['vocab_richness_cv']}",
        ))

        # 综合评分
        high_count = sum(1 for r in report.risks if r.risk_level == "高")
        mid_count = sum(1 for r in report.risks if r.risk_level == "中")
        report.score = max(0, 100 - high_count * 20 - mid_count * 10)
        if high_count >= 3:
            report.overall_risk = "高（极可能被标记为 AI）"
        elif high_count >= 1:
            report.overall_risk = "中（存在被标记风险）"
        else:
            report.overall_risk = "低（较难被检测）"
        return report

    # ── 提示词构建 ────────────────────────────────────

    def build_rewrite_prompt(self, text: str, report: DiagnosisReport, mode: str = None) -> str:
        """根据诊断结果构建针对性改写提示词。"""
        mode = mode or self.mode
        template = MODE_PMT_MAP.get(mode, MODE_PMT_MAP['article'])

        ai_words_lines = []
        if report.hit_ai_buzzwords:
            ai_words_lines.append("以下 AI 高频词在你的文本中被检测到，**必须逐一替换**：")
            for word in report.hit_ai_buzzwords[:20]:
                ai_words_lines.append(f"- 「{word}」")
        if report.hit_transition_words:
            ai_words_lines.append("\n以下过渡词被检测到，**必须删除或替换**：")
            for word in report.hit_transition_words[:15]:
                ai_words_lines.append(f"- 「{word}」")
        ai_words_section = "\n".join(ai_words_lines) if ai_words_lines else "（未检测到明显的 AI 高频词）"

        patterns_lines = []
        if report.hit_patterns:
            for p in report.hit_patterns:
                patterns_lines.append(f"- {p['type']}（出现 {p['count']} 次）")
        patterns_section = "\n".join(patterns_lines) if patterns_lines else "（未检测到明显的 AI 模式）"

        return render_prompt(
            template,
            ai_words_section=ai_words_section,
            patterns_section=patterns_section,
            text=text,
        )

    # ── 大模型改写 ────────────────────────────────────

    def rewrite(self, text: str, mode: str = None) -> str:
        """分析文本并调用大模型完成降 AI 率改写（带文件缓存）。"""
        mode = mode or self.mode
        report = self.analyze(text, mode)
        cache_fname = path.join(
            self.asset_dir,
            'anti_' + gen_objs_md5(text, mode, report.score) + '.md'
        )
        r = read_text(cache_fname)
        if r:
            return r
        ques = self.build_rewrite_prompt(text, report, mode)
        res = self.llm.ask_chatgpt_retry(
            ques, self.model, self.args,
            parse_output=ext_cont_block,
        ).strip()
        write_text(cache_fname, res)
        return res

    # ── 循环控制 ────────────────────────────────────

    def is_acceptable(self, report: DiagnosisReport) -> bool:
        """判断诊断报告是否达标：无高风险项，且综合评分 >= 80。"""
        return report.score >= 80 and all(r.risk_level != "高" for r in report.risks)