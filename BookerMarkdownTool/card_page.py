# -*- coding: utf-8 -*-
"""card 子命令的展示页面模板。

把生成的 {book, cards} 渲染成一个自包含的 HTML 页面（卡片书斋风格），
数据以内联 JSON 注入，前端 JS 负责按类型分组渲染、搜索、主题切换。
模板用唯一占位符 %%TITLE%% / %%DATA%% / %%TYPE_META%% 做字符串替换，
避免与 CSS/JS 中大量花括号冲突。
"""

import json
from .card_models import CardCollection

# 卡片类型 -> 图标 / 中文名（移植自 card-studio public/book.html）
TYPE_META = {
    'term':    {'emoji': '📘', 'label': '术语', 'cnLabel': '术语卡'},
    'people':  {'emoji': '👤', 'label': '人名', 'cnLabel': '人名卡'},
    'counter': {'emoji': '💥', 'label': '反常识', 'cnLabel': '反常识卡'},
    'quote':   {'emoji': '✨', 'label': '金句', 'cnLabel': '金句卡'},
    'action':  {'emoji': '🎯', 'label': '行动', 'cnLabel': '行动卡'},
    'tech':    {'emoji': '🔧', 'label': '技巧', 'cnLabel': '技巧卡'},
    'wild':    {'emoji': '🃏', 'label': '任意', 'cnLabel': '任意卡'},
}

PAGE_TEMPLATE = r'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>%%TITLE%% · 卡片书斋</title>
<style>
:root {
  --bg: #FBF7E9; --bg-secondary: #f5eedc; --bg-card: #fefcf6;
  --text: #4a3a28; --text-secondary: #7a6a50; --text-muted: #a89878;
  --border: #e0d0b2; --border-light: #eae0c8;
  --accent: #E8B84B; --accent-light: #F4DFA0; --accent-bg: rgba(232,184,75,.1);
  --shadow-lg: 6px 6px 0 rgba(140,120,90,.2), 0 8px 24px rgba(120,90,50,.08);
  --glass: rgba(251,247,233,.75); --glass-border: rgba(232,184,75,.2);
  --radius: 16px; --radius-sm: 10px; --radius-xs: 6px;
  --counter: #ef4444; --counter-bg: rgba(239,68,68,.08);
  --people:  #8b5cf6; --people-bg:  rgba(139,92,246,.08);
  --term:    #3b82f6; --term-bg:    rgba(59,130,246,.08);
  --quote:   #f59e0b; --quote-bg:   rgba(245,158,11,.08);
  --action:  #10b981; --action-bg:  rgba(16,185,129,.08);
  --tech:    #06b6d4; --tech-bg:    rgba(6,182,212,.08);
  --wild:    #64748b; --wild-bg:    rgba(100,116,139,.08);
}
html.dark {
  --bg: #0c0f1a; --bg-secondary: #131627; --bg-card: #1a1e35;
  --text: #e2e8f0; --text-secondary: #94a3b8; --text-muted: #64748b;
  --border: #1e2744; --border-light: #232a45;
  --accent: #818cf8; --accent-bg: rgba(129,140,248,.1);
  --glass: rgba(26,30,53,.6); --glass-border: rgba(255,255,255,.06);
  --counter-bg: rgba(239,68,68,.12); --people-bg: rgba(139,92,246,.12);
  --term-bg: rgba(59,130,246,.12); --quote-bg: rgba(245,158,11,.12);
  --action-bg: rgba(16,185,129,.12); --tech-bg: rgba(6,182,212,.12);
  --wild-bg: rgba(100,116,139,.12);
}
*,*::before,*::after { margin:0; padding:0; box-sizing:border-box; }
html { scroll-behavior: smooth; }
body {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans SC", "PingFang SC", sans-serif;
  background: var(--bg); color: var(--text); line-height: 1.6;
  -webkit-font-smoothing: antialiased; transition: background .3s, color .3s;
}
.theme-toggle {
  position: fixed; top: 16px; right: 16px; z-index: 200;
  width: 40px; height: 40px; border-radius: 20px;
  border: 1px solid var(--border); background: var(--glass); backdrop-filter: blur(12px);
  cursor: pointer; font-size: 18px; display: inline-flex; align-items: center; justify-content: center;
}
.hero { padding: 60px 20px 28px; text-align: center; }
.hero-badge {
  display: inline-flex; align-items: center; gap: 8px;
  padding: 5px 12px; border-radius: 20px; font-size: 12px;
  background: var(--accent-bg); color: var(--accent); border: 1px solid var(--accent);
  margin-bottom: 16px;
}
.hero-badge .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--accent); }
.hero h1 { font-size: 30px; font-weight: 800; margin-bottom: 8px; }
.hero .author { font-size: 14px; color: var(--text-muted); margin-bottom: 10px; }
.hero .desc { font-size: 15px; color: var(--text-secondary); max-width: 520px; margin: 0 auto 24px; line-height: 1.7; }
.stats-row { display: flex; justify-content: center; gap: 10px; flex-wrap: wrap; }
.stat-chip {
  display: flex; align-items: center; gap: 8px;
  background: var(--glass); border: 1px solid var(--glass-border);
  border-radius: var(--radius-sm); padding: 9px 16px; font-size: 12px; color: var(--text-secondary);
}
.stat-chip strong { font-size: 18px; font-weight: 700; color: var(--text); font-variant-numeric: tabular-nums; }
.toolbar {
  position: sticky; top: 0; z-index: 100;
  background: var(--glass); backdrop-filter: blur(20px) saturate(1.4);
  border-bottom: 1px solid var(--border); padding: 12px 24px;
}
.toolbar-inner {
  max-width: 1200px; margin: 0 auto; display: flex; align-items: center; gap: 10px;
  overflow-x: auto; scrollbar-width: none;
}
.toolbar-inner::-webkit-scrollbar { display: none; }
.filter-pill {
  flex-shrink: 0; border: none; border-radius: 20px; padding: 7px 14px; font-size: 13px; font-weight: 500;
  cursor: pointer; background: transparent; color: var(--text-secondary); white-space: nowrap; font-family: inherit;
}
.filter-pill:hover { background: var(--accent-bg); color: var(--accent); }
.filter-pill.active { background: var(--accent); color: #fff; box-shadow: 0 2px 8px rgba(99,102,241,.3); }
.filter-pill .count { margin-left: 4px; font-size: 11px; opacity: .7; }
.search-box { flex-shrink: 0; margin-left: auto; position: relative; }
.search-box input {
  width: 200px; padding: 7px 12px 7px 32px; border: 1px solid var(--border); border-radius: 20px;
  background: var(--bg); color: var(--text); font-size: 13px; outline: none; font-family: inherit;
}
.search-box input:focus { border-color: var(--accent); width: 260px; }
.search-box::before { content: '🔍'; position: absolute; left: 10px; top: 50%; transform: translateY(-50%); font-size: 12px; opacity: .5; }
.grid-container { max-width: 1200px; margin: 0 auto; padding: 24px 20px 80px; }
.section-header { display: flex; align-items: center; gap: 10px; margin: 32px 0 18px; padding-left: 4px; }
.section-header .icon { font-size: 22px; }
.section-header h2 { font-size: 17px; font-weight: 700; color: var(--text); }
.section-header .dash { font-size: 13px; color: var(--text-muted); font-weight: 400; }
.card-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr)); gap: 16px; }
.card {
  position: relative; background: var(--bg-card); border: 1px solid var(--border);
  border-radius: var(--radius); padding: 22px; transition: all .25s cubic-bezier(.4,0,.2,1); overflow: hidden;
}
.card::before {
  content: ''; position: absolute; top: 0; left: 0; right: 0; height: 3px;
  border-radius: var(--radius) var(--radius) 0 0; opacity: 0; transition: opacity .25s;
}
.card:hover { transform: translateY(-3px); box-shadow: var(--shadow-lg); border-color: var(--border-light); }
.card:hover::before { opacity: 1; }
.card.counter::before { background: linear-gradient(90deg, var(--counter), #f97316); }
.card.people::before  { background: linear-gradient(90deg, var(--people), #6366f1); }
.card.term::before    { background: linear-gradient(90deg, var(--term), #06b6d4); }
.card.quote::before   { background: linear-gradient(90deg, var(--quote), #f59e0b); }
.card.action::before  { background: linear-gradient(90deg, var(--action), #34d399); }
.card.tech::before    { background: linear-gradient(90deg, var(--tech), #22d3ee); }
.card.wild::before    { background: linear-gradient(90deg, var(--wild), #94a3b8); }
.card-top { display: flex; align-items: center; gap: 8px; margin-bottom: 14px; }
.card-icon {
  width: 36px; height: 36px; border-radius: var(--radius-xs);
  display: flex; align-items: center; justify-content: center; font-size: 18px; flex-shrink: 0;
}
.card.counter .card-icon { background: var(--counter-bg); }
.card.people .card-icon  { background: var(--people-bg); }
.card.term .card-icon    { background: var(--term-bg); }
.card.quote .card-icon   { background: var(--quote-bg); }
.card.action .card-icon  { background: var(--action-bg); }
.card.tech .card-icon    { background: var(--tech-bg); }
.card.wild .card-icon    { background: var(--wild-bg); }
.card-tag { font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: .8px; }
.card.counter .card-tag { color: var(--counter); }
.card.people .card-tag  { color: var(--people); }
.card.term .card-tag    { color: var(--term); }
.card.quote .card-tag   { color: var(--quote); }
.card.action .card-tag  { color: var(--action); }
.card.tech .card-tag    { color: var(--tech); }
.card.wild .card-tag    { color: var(--wild); }
.card h3 { font-size: 16px; font-weight: 700; line-height: 1.4; margin-bottom: 12px; color: var(--text); }
.field { margin-bottom: 8px; font-size: 13px; line-height: 1.65; color: var(--text-secondary); }
.field-label { font-weight: 600; color: var(--text); margin-right: 2px; }
.card-footer {
  margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--border-light);
  font-size: 11px; color: var(--text-muted); display: flex; align-items: center; gap: 6px;
}
.empty-state { grid-column: 1 / -1; text-align: center; padding: 60px 20px; color: var(--text-muted); }
.empty-state .icon { font-size: 48px; margin-bottom: 12px; opacity: .5; }
.page-footer { text-align: center; padding: 32px 20px; font-size: 12px; color: var(--text-muted); border-top: 1px solid var(--border); }
.material-warn {
  max-width: 1200px; margin: 12px auto 0; padding: 12px 18px; border-radius: var(--radius-sm);
  background: #FEF3C7; color: #92400E; border: 1px solid #F59E0B; font-size: 13px;
}
html.dark .material-warn { background: rgba(245,158,11,.14); color: #FCD34D; border-color: #F59E0B; }
@media (max-width: 768px) {
  .hero { padding: 48px 16px 24px; }
  .card-grid { grid-template-columns: 1fr; }
  .search-box input { width: 120px; }
}
</style>
</head>
<body>
<button class="theme-toggle" id="themeBtn" title="切换主题">🌙</button>
<section class="hero">
  <div class="hero-badge"><span class="dot"></span> 知识卡片</div>
  <h1 id="bookTitle"></h1>
  <p class="author" id="bookAuthor"></p>
  <p class="desc" id="bookDesc"></p>
  <div class="stats-row" id="statsRow"></div>
</section>
<div id="materialWarn"></div>
<div class="toolbar"><div class="toolbar-inner" id="toolbarInner"></div></div>
<div class="grid-container" id="container"></div>
<footer class="page-footer">生成于 卡片书斋 · 由 BookerMarkdownTool 导出</footer>
<script>
const DATA = %%DATA%%;
const TYPE_META = %%TYPE_META%%;
const state = { cards: DATA.cards || [], keyword: '', activeFilter: 'all' };
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;' }[c]));

function renderHero() {
  const b = DATA.book || {};
  $('#bookTitle').textContent = b.title || '未命名';
  $('#bookAuthor').textContent = (b.author || '') + (b.subtitle ? '　' + b.subtitle : '');
  $('#bookDesc').textContent = b.description || '';
  document.title = (b.title || '卡片书斋') + ' · 知识卡片';
  const counts = {};
  state.cards.forEach(c => { if (TYPE_META[c.type]) counts[c.type] = (counts[c.type]||0) + 1; });
  let chips = '<div class="stat-chip"><strong>' + state.cards.length + '</strong> 张卡片</div>';
  Object.entries(TYPE_META).forEach(([t, m]) => {
    if (counts[t]) chips += '<div class="stat-chip"><strong>' + counts[t] + '</strong> ' + m.label + '</div>';
  });
  $('#statsRow').innerHTML = chips;
  if (DATA.materialWarning) {
    $('#materialWarn').innerHTML = '<div class="material-warn">⚠️ ' + esc(DATA.materialWarning) + '</div>';
  }
}

function renderToolbar() {
  const counts = {};
  state.cards.forEach(c => { if (counts[c.type] !== undefined) counts[c.type]++; });
  const pills = [{ key: 'all', label: '全部', count: state.cards.length }];
  Object.entries(TYPE_META).forEach(([t, meta]) => {
    if (counts[t]) pills.push({ key: t, label: meta.emoji + ' ' + meta.label, count: counts[t] });
  });
  $('#toolbarInner').innerHTML = pills.map(p =>
    '<button class="filter-pill ' + (state.activeFilter === p.key ? 'active' : '') + '" data-filter="' + p.key + '">' +
    esc(p.label) + '<span class="count">' + p.count + '</span></button>'
  ).join('') + '<div class="search-box"><input type="search" id="searchInput" placeholder="搜索卡片…" value="' + esc(state.keyword) + '"></div>';
  $$('.filter-pill').forEach(btn => btn.addEventListener('click', () => {
    state.activeFilter = btn.dataset.filter; renderToolbar(); renderGrid();
  }));
  const si = $('#searchInput');
  si.addEventListener('input', e => { state.keyword = e.target.value.trim(); renderGrid(); });
  if (document.activeElement && document.activeElement.id === 'searchInput') si.focus();
}

function renderGrid() {
  const kw = state.keyword.toLowerCase();
  const filter = state.activeFilter;
  const visible = state.cards.filter(c => {
    if (filter !== 'all' && c.type !== filter) return false;
    if (!kw) return true;
    const hay = [c.title, Object.values(c.fields || {}).join(' '), c.source, (c.tags || []).join(' ')].join(' ').toLowerCase();
    return hay.includes(kw);
  });
  const container = $('#container');
  if (!visible.length) {
    container.innerHTML = '<div class="empty-state"><div class="icon">🔍</div><p>没有匹配的卡片</p></div>';
    return;
  }
  const order = ['counter', 'people', 'term', 'quote', 'action', 'tech', 'wild'];
  const groups = {};
  visible.forEach(c => (groups[c.type] = groups[c.type] || []).push(c));
  let html = '';
  order.forEach(t => {
    if (!groups[t]) return;
    const meta = TYPE_META[t];
    html += '<div class="section-header"><span class="icon">' + meta.emoji + '</span><h2>' + meta.cnLabel + '</h2>' +
      '<span class="dash">— ' + groups[t].length + '</span></div>' +
      '<div class="card-grid">' + groups[t].map((c, i) => renderCard(c, t, i + 1)).join('') + '</div>';
  });
  container.innerHTML = html;
}

function renderCard(card, type, num) {
  const meta = TYPE_META[type];
  const fieldsHtml = Object.entries(card.fields || {}).map(([k, v]) =>
    '<div class="field"><span class="field-label">' + esc(k) + '：</span>' + esc(v) + '</div>'
  ).join('');
  const footer = card.source ? '<div class="card-footer">📖 ' + esc(card.source) + '</div>' : '';
  return '<div class="card ' + type + '" id="card-' + encodeURIComponent(card.id) + '">' +
    '<div class="card-top"><div class="card-icon">' + meta.emoji + '</div>' +
    '<span class="card-tag">' + meta.cnLabel + '</span>' +
    '<span class="card-num">#' + num.toString().padStart(2, '0') + '</span></div>' +
    '<h3>' + esc(card.title) + '</h3>' + fieldsHtml + footer + '</div>';
}

function applyTheme(t) {
  document.documentElement.classList.toggle('dark', t === 'dark');
  $('#themeBtn').textContent = t === 'dark' ? '🌼' : '🌙';
  try { localStorage.setItem('bmt.card-theme', t); } catch (e) {}
}
(function initTheme() {
  let t = 'cream';
  try { t = localStorage.getItem('bmt.card-theme') || 'cream'; } catch (e) {}
  applyTheme(t);
})();
$('#themeBtn').addEventListener('click', () => {
  applyTheme(document.documentElement.classList.contains('dark') ? 'cream' : 'dark');
});

renderHero(); renderToolbar(); renderGrid();
</script>
</body>
</html>
'''


def render_page(coll: CardCollection, material_warning: str = None) -> str:
    """渲染自包含展示页面：把卡片集合与元数据注入模板。"""
    book = coll.book
    cards = [
        {
            'id': c.id,
            'type': c.type,
            'title': c.title,
            'fields': c.fields,
            'source': c.source,
            'tags': c.tags,
        }
        for c in coll.cards
    ]
    data = json.dumps(
        {'book': book.model_dump(), 'cards': cards, 'materialWarning': material_warning},
        ensure_ascii=False,
    )
    return (
        PAGE_TEMPLATE
        .replace('%%TITLE%%', book.title or '卡片书斋')
        .replace('%%DATA%%', data)
        .replace('%%TYPE_META%%', json.dumps(TYPE_META, ensure_ascii=False))
    )