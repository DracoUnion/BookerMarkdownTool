# -*- coding: utf-8 -*-
"""card 子命令的 Pydantic 模型：书籍元数据 + 单张卡片 + 卡片集合。"""

from typing import List, Dict, Optional
from pydantic import BaseModel, Field


class BookMeta(BaseModel):
    """书籍元数据。"""
    title: str = Field(default='', description='书名')
    author: str = Field(default='', description='作者')
    subtitle: str = Field(default='', description='副标题（可选）')
    description: str = Field(default='', description='一句话介绍，不超过 40 字')
    tapeColor: Optional[str] = Field(default=None, description='封面色，#xxxxxx，偏亮')
    accentColor: Optional[str] = Field(default=None, description='强调色，#xxxxxx，偏深')


class Card(BaseModel):
    """单张知识卡片。"""
    id: str = Field(default='', description='卡片 id，如 t1/p1/c1/q1')
    type: str = Field(default='wild', description='卡片类型：term/people/counter/quote/action/tech/wild')
    title: str = Field(default='', description='卡片标题')
    fields: Dict[str, str] = Field(default_factory=dict, description='卡片字段键值对，按类型不同')
    source: str = Field(default='', description='素材原文引用 20-60 字，作为直接依据')
    tags: List[str] = Field(default_factory=list, description='标签列表')


class CardCollection(BaseModel):
    """一次生成的书籍 + 卡片集合。"""
    book: BookMeta = Field(default_factory=BookMeta, description='书籍元数据')
    cards: List[Card] = Field(default_factory=list, description='卡片列表')