import requests
import tempfile
import uuid
import subprocess as subp
import re
import sys
import os
import shutil
import json
import yaml
import copy
import traceback
import hashlib
from functools import reduce
from urllib.parse import quote_plus
from os import path
from pyquery import PyQuery as pq
from datetime import datetime
from collections import OrderedDict
from multiprocessing import Pool
from concurrent.futures import ThreadPoolExecutor
from typing import *
import imgyaso
from pydantic import BaseModel, parse_obj_as, ValidationError

DIR = path.dirname(path.abspath(__file__))

default_hdrs = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/80.0.3987.132 Safari/537.36',
}

headers = {
    'User-Agent': 'PostmanRuntime/7.26.8',
    'Referer': 'https://www.bilibili.com/',
}

RE_TITLE = r'^#+\x20+(.+?)$'

def d(name):
    return path.join(DIR, name)

def asset(name=''):
    return path.join(DIR, 'assets', name)

def md2html_pandoc(md):
    fname = path.join(tempfile.gettempdir(), uuid.uuid4().hex + '.md')
    ofname = fname[:-3] + '.html'
    open(fname, 'w', encoding='utf8').write(md)
    subp.Popen(['pandoc', fname, '-o', ofname]).communicate()
    html = open(ofname, encoding='utf8').read()
    safe_remove(fname)
    safe_remove(ofname)
    return html

def safe_remove(fname):
    try: os.unlink(fname)
    except: pass

def opti_img(img, mode, colors):
    if mode == 'quant':
        return imgyaso.pngquant_bts(img, colors)
    elif mode == 'grid':
        return imgyaso.grid_bts(img)
    elif mode == 'trunc':
        return imgyaso.trunc_bts(img, colors)
    elif mode == 'thres':
        return imgyaso.adathres_bts(img)
    else:
        return img


def fname_escape(name):
    return name.replace('\\', '＼') \
               .replace('/', '／') \
               .replace(':', '：') \
               .replace('*', '＊') \
               .replace('?', '？') \
               .replace('"', '＂') \
               .replace('<', '＜') \
               .replace('>', '＞') \
               .replace('|', '｜')
               
    
def safe_mkdir(dir):
    try: os.makedirs(dir)
    except: pass
    
def safe_rmdir(dir):
    try: shutil.rmtree(dir)
    except: pass

def is_c_style_code(fname):
    ext = [
        'c', 'cpp', 'cxx', 'h', 'hpp',
        'java', 'kt', 'scala', 
        'cs', 'js', 'json', 'ts', 
        'php', 'go', 'rust', 'swift',
    ]
    m = re.search(r'\.(\w+)$', fname)
    return bool(m and m.group(1) in ext)

def is_pic(fname):
    ext = [
        'jpg', 'jpeg', 'jfif', 'png', 
        'gif', 'tiff', 'webp'
    ]
    m = re.search(r'\.(\w+)$', fname)
    return bool(m and m.group(1) in ext)

def find_cmd_path(name):
    for p in os.environ.get('PATH', '').split(';'):
        if path.isfile(path.join(p, name)) or \
            path.isfile(path.join(p, name + '.exe')):
            return p
    return ''
    
def is_video(fname):
    ext = [
        'mp4', 'm4v', '3gp', 'mpg', 'flv', 'f4v', 
        'swf', 'avi', 'gif', 'wmv', 'rmvb', 'mov', 
        'mts', 'm2t', 'webm', 'ogg', 'mkv', 'mp3', 
        'aac', 'ape', 'flac', 'wav', 'wma', 'amr', 'mid',
    ]
    m = re.search(r'\.(\w+)$', fname)
    return bool(m and m.group(1) in ext)
    
def dict_get_recur(obj, keys):
    res = [obj]
    for k in keys.split('.'):
        k = k.strip()
        if k == '*':
            res = reduce(lambda x, y: x + y,res, [])
        else:
            res = [o.get(k) for o in res if k in o]
    return res
    
def safe(default=None):
    def outer(f):
        def inner(*args, **kw):
            print(123123)
            try: return f(*args, **kw)
            except KeyboardInterrupt:
                raise
            except: 
                traceback.print_exc()
                return default
        return inner
    return outer

def find_cmd_path(name):
    delim = ';' if sys.platform == 'win32' else ':'
    suff = (
        ['.exe', '.cmd', '.ps1']
        if sys.platform == 'win32'
        else ['', '.sh']
    ) 
    for p in os.environ.get('PATH', '').split(delim):
        if any(path.isfile(path.join(p, name + s)) for s in suff):
            return p
    return ''

def make_dir_handle(file_handle):
    def file_handle_safe(*args, **kw):
        try: file_handle(*args, **kw)
        except KeyboardInterrupt:
            raise
        except: traceback.print_exc()
        
    def dir_handle(args):
        dir = args.fname
        fnames = os.listdir(dir)
        pool = ThreadPoolExecutor(args.threads)
        hdls = []
        for fname in fnames:
            args = copy.deepcopy(args)
            args.fname = path.join(dir, fname)
            pool.submit(file_handle_safe, args)
        for h in hdls: h.result()
        
    return dir_handle

def num2d_to_zh(num):
    digit_zh_table = '零一二三四五六七八九'
    ones = num % 10
    tens = num // 10 % 10
    if tens == 0:
        return digit_zh_table[ones]
    return (
        (digit_zh_table[tens] if tens != 1 else '')
        + '十' + 
        (digit_zh_table[ones] if ones != 0 else '')
    )

def num3d_to_zh(num):
    digit_zh_table = '零一二三四五六七八九'
    ones = num % 10
    tens = num // 10 % 10
    hectos = num // 100 % 10
    if hectos == 0:
        return num2d_to_zh(num)
    if ones == 0 and tens == 0:
        return digit_zh_table[hectos] + '百'
    return (
        digit_zh_table[hectos] + '百' +
        (digit_zh_table[tens] + '十' if tens != 0 else '零') + 
        (digit_zh_table[ones] if ones != 0 else '')
    )
def num4d_to_zh(num):
    digit_zh_table = '零一二三四五六七八九'
    ones = num % 10
    tens = num // 10 % 10
    hectos = num // 100 % 10
    kilos = num // 1000 % 10
    if kilos == 0:
        return num3d_to_zh(num)
    if ones == 0 and tens == 0 and hectos == 0:
        return digit_zh_table[kilos] + '千'
    if ones == 0 and tens == 0:
        return digit_zh_table[kilos] + '千' + digit_zh_table[hectos] + '百'
    return (
        digit_zh_table[kilos] + '千' +
        (digit_zh_table[hectos] + '百' if hectos != 0 else '零') + 
        (digit_zh_table[tens] + '十' if tens != 0 else '零') + 
        (digit_zh_table[ones] if ones != 0 else '')
    ).replace('零零', '零')


def extreact_pre(md):
    pres = []
    def repl_func(m):
        s = m.group()
        pres.append(s)
        idx = len(pres) - 1
        return f'[PRE{idx}]'
    RE_PRE = r'(`{3,})[\s\S]+?\1'
    md = re.sub(RE_PRE, repl_func, md)
    return md, pres
    
def recover_pre(md, pres):
    for i, pre in enumerate(pres):
        md = md.replace(f'[PRE{i}]', pre)
    return md

def get_md_title(text):
    m = re.search(RE_TITLE, text, flags=re.M)
    if not m:
        return None, (None, None)
    return m.group(1).strip(), m.span(1)
    
def extname(fname):
    m = re.search(r'\.(\w+)$', fname)
    return m.group(1) if m else ''

def get_md_credit(text):
    RE_CREDIT = r'^>\x20(?:原文|来源|链接|译者|协议)：.*$'
    credits = re.findall(RE_CREDIT, text, flags=re.M)
    return '\n> \n'.join(credits)

def rm_xml_header(html):
    html = re.sub(r'<\?xml[^>]*\?>', '', html)
    html = re.sub(r'xmlns(:\w+)?=".+?"', '', html)
    html = re.sub(r'</?\w+', lambda m: m.group().lower(), html)
    return html


def group_chunks(chunks, limit=8000):
    groups = ['']
    for c in chunks:
        if len(groups[-1]) +  len(c) + 2 > limit:
            groups.append(c)
        else:
            groups[-1] += '\n\n' + c
    groups = [g for g in groups if g]
    return groups

def split_md_lines(md):
    lines = md.split('\n')
    res = []
    in_code = False
    code = ''
    for l in lines:
        if '```' in l:
            if in_code: 
                # 结尾
                code += l
                res.append(code)
                code = ''
            else:
                # 开头
                code += l + '\n'
            in_code = not in_code
        elif not in_code:
            if l.strip(): res.append(l)
        elif in_code:
            code += l + '\n'
    # 处理结尾缺失情况：
    if code:
        res.append(code + '```')
    return res

def md5(text: str):
    return hashlib.md5(text.encode('utf8')).hexdigest()


def gen_objs_md5(*args):
    args = [
        o if isinstance(o, str) else
            json_dump_model(o)
        for o in args
    ]
    return '_'.join(md5(o) for o in args)


def render_prompt(prompt: str, **kw):
    return re.sub(r"{(\w+)}", lambda g: kw.get(g.group(1), g.group(0)), prompt)


def tok_en_zh(text):
    return re.findall(r'[\u4e00-\u9fff]|[a-zA-Z]+', text)


def get_ngram_set(toks, n):
    return set(tuple(toks[i:i+n]) for i in range(len(toks)-n+1))


def ngram_jaccard(text1: str, text2: str, n: int = 3) -> float:
    set1 = get_ngram_set(tok_en_zh(text1.lower()), n)
    set2 = get_ngram_set(tok_en_zh(text2.lower()), n)
    inter = len(set1 & set2)
    union = len(set1 | set2)
    return inter / union if union else 0.0


def ngram_coverage(src: str, gen: str, n: int = 3) -> float:
    src_set = get_ngram_set(tok_en_zh(src.lower()), n)
    gen_set = get_ngram_set(tok_en_zh(gen.lower()), n)
    inter = len(src_set & gen_set)
    all_ = len(gen_set)
    return inter / all_ if all_ else 0.0


def ext_code_block(s):
    return re.search(r'```\w*([\s\S]+)```', s).group(1)


def ext_cont_block(s):
    return re.search(r'\[content\]([\s\S]+)\[/content\]', s).group(1)


def _to_serializable(obj):
    """将对象（含 pydantic 模型/嵌套列表）递归转换为可 JSON/YAML 序列化的数据。"""
    if isinstance(obj, BaseModel):
        return obj.model_dump()
    if isinstance(obj, list):
        return [_to_serializable(it) for it in obj]
    return obj

def json_dump_model(obj) -> str:
    """将对象（含 pydantic 模型/列表/嵌套列表）序列化为 JSON 字符串。"""
    return json.dumps(_to_serializable(obj), ensure_ascii=False)

def json_load_model(text: str, model: Type[BaseModel]):
    """将 JSON 文本解析为指定 pydantic 模型。"""
    try:
        return parse_obj_as(model, json.loads(text))
    except json.JSONDecodeError:
        return None
    except ValidationError:
        return None


def write_text(fname: str, text: str, append: bool = False) -> None:
    """将 text 以 UTF-8 写入 fname（自动创建父目录）。"""
    os.makedirs(path.dirname(fname), exist_ok=True)
    open(fname, 'a' if append else 'w', encoding='utf8').write(text)


def read_text(fname: str) -> str:
    """以 UTF-8 读取 fname 的文本内容。"""
    if not path.isfile(fname):
        return None
    text = open(fname, encoding='utf8').read()
    chs = set(text)
    # 避免读取损坏的数据
    if len(chs) == 1 and '\x00' in chs:
        text = ""
    return text


def write_yaml_model(fname: str, obj: Any) -> None:
    """将对象（含 pydantic 模型/列表/嵌套列表）以 YAML 形式写入 fname。"""
    obj = _to_serializable(obj)
    os.makedirs(path.dirname(fname), exist_ok=True)
    with open(fname, 'w', encoding='utf8') as f:
        yaml.safe_dump(obj, f, allow_unicode=True, sort_keys=False)


def read_yaml_model(fname: str, model: Optional[Type[BaseModel]]):
    """从 fname 读取 YAML 并解析为指定 pydantic 模型；文件缺失或损坏时返回 None。"""
    if not path.isfile(fname) or not path.getsize(fname):
        return None
    try:
        data = yaml.safe_load(open(fname, encoding='utf8').read())
        return parse_obj_as(model, data) if model else data
    except yaml.YAMLError:
        return None
    except ValidationError:
        return None


def repl_code_block(md: str) -> Tuple[str, List[str]]:
    blocks = []
    def repl_func(g):
        s = g.group()
        tk = f'[PRE{len(blocks)}]'
        blocks.append(s)
        return tk
    CODE_BLOCK_RE = r'''
        # 代码块
        ```[\s\S]+?```
        |
        # 图片
        !\[.*?\]\(.+?\)
        |
        # 公式块
        \$\$[\s\S]+?\$\$
    '''
    md = re.sub(CODE_BLOCK_RE, repl_func, md, flags=re.VERBOSE)
    return md, blocks


def rec_code_block(md: str, blocks: List[str]) -> str:
    for i, b in enumerate(blocks):
        md = md.replace(f'[PRE{i}]', b)
    return md

def request_retry(method, url, retry=10, check_status=False, **kw):
    kw.setdefault('timeout', 10)
    for i in range(retry):
        try:
            r = requests.request(method, url, **kw)
            if check_status: r.raise_for_status()
            return r
        except KeyboardInterrupt as e:
            raise e
        except Exception as e:
            print(f'{url} retry {i}')
            if i == retry - 1: raise e

def rm_ad(text):
    text, blocks = repl_code_block(text)
    text = text.replace('小红书', '📕')
    text = text.replace('微博', '🧣')
    text = text.replace('微信', '🛰️')
    text = text.replace('公众号', '👸号')
    text = text.replace('QQ', '🐧')
    text = text.replace('生财有术', '龙哥盟')
    text = text.replace('生财', '赚钱')
    text = text.replace('亦仁', '龙哥')
    text = re.sub(r'翻墙|梯子|科学上网|魔法上网', '🪜', text)
    text = text.replace('破局俱乐部', '龙哥盟')
    text = text.replace('破局', '赚钱')
    text = text.replace('洋哥', '龙哥')
    return rec_code_block(text, blocks)
    



# ── 文生图/图生图 尺寸换算 + 后端分发（--tti-type） ─────────────
# OpenAIClient 用 size(WxH)；SeedanceClient 用 宽高比+档位。用统一表（seedance._IMAGE_SIZE_TABLE）
# 提供两个方向换算，供按 --tti-type 在两个后端间分发。

def size_to_ratio_resolution(size, default_res='2k'):
    """'WxH' 像素串 → (宽高比, 分辨率档位)。无法解析时回退 ('16:9', norm(default_res))。"""
    from .seedance import _size_to_ratio_res
    return _size_to_ratio_res(size, default_res)


def ratio_resolution_to_size(ratio, resolution='1080p'):
    """(宽高比, 分辨率档位) → 'WxH'。未知宽高比回退该档 16:9。"""
    from .seedance import _ratio_res_to_size
    return _ratio_res_to_size(ratio, resolution)


def create_tti_client(args):
    """按 --tti-type（默认 env TTI_API_TYPE）选 TTI/ITI 后端，返回统一接口的客户端。

    - 'seedance'：_SeedanceTTIAdapter(SeedanceClient)；size(WxH) 经 size_to_ratio_resolution
      换算成 宽高比/档位 后再调 SeedanceClient。
    - 'minimax'：MinimaxClient（MiniMax H3-Image，/api/minimax/v2 异步生图），size(WxH) 直传。ref_imgs 可传 bytes（自动转 data URI）。
    - 其它（默认）：OpenAIClient（size 直传）。
    两者都提供 call_tti_retry / call_iti_retry（size 版，与 OpenAIClient 同签名）。
    """
    tti_type = (getattr(args, 'tti_type', 'openai') or 'openai').lower()
    if tti_type == 'seedance':
        from .seedance import SeedanceClient, DEFAULT_BASE_URL
        key = (getattr(args, 'ttv_key', None)
               or os.environ.get('SEEDANCE_API_KEY')
               or getattr(args, 'tti_key', None))
        host = (getattr(args, 'ttv_host', None)
                or os.environ.get('SEEDANCE_BASE_URL')
                or getattr(args, 'tti_host', None)
                or DEFAULT_BASE_URL)
        model = (getattr(args, 'ttv_model', None)
                 or getattr(args, 'tti_model', None) or 'seedance-2.0')
        return _SeedanceTTIAdapter(SeedanceClient(api_key=key, base_url=host, model=model))
    if tti_type == 'minimax':
        from .minimax import MinimaxClient, DEFAULT_BASE_URL
        key = getattr(args, 'tti_key', None)
        host = getattr(args, 'tti_host', None) or DEFAULT_BASE_URL
        model = getattr(args, 'tti_model', None) or 'MiniMax-H3-Image'
        return MinimaxClient(api_key=key, base_url=host, model=model)
    from .openai import OpenAIClient
    return OpenAIClient(api_key=getattr(args, 'tti_key', None),
                        base_url=getattr(args, 'tti_host', None))


class _SeedanceTTIAdapter:
    """把 SeedanceClient 包装成 OpenAI 式 size 接口：size(WxH) 经 size_to_ratio_resolution
    转 宽高比/档位 后再调用；ref_imgs（bytes/路径）经方舟 image 字段传入。"""

    def __init__(self, client):
        self._c = client

    def call_tti_retry(self, text, model_name=None, size=None, retry=10, nothrow=True):
        ratio, res = size_to_ratio_resolution(size)
        return self._c.call_tti_retry(text, model_name, ratio=ratio, resolution=res,
                                      retry=retry, nothrow=nothrow)

    def call_iti_retry(self, text, model_name=None, ref_imgs=None, size=None,
                       retry=10, nothrow=True):
        ratio, res = size_to_ratio_resolution(size)
        return self._c.call_iti_retry(text, model_name, ref_imgs, ratio=ratio, resolution=res,
                                      retry=retry, nothrow=nothrow)

def create_ttv_client(args):
    """按 --ttv-type（默认 env TTV_API_TYPE，缺省 'seedance'）选 TTV（图生视频）后端。

    - 'minimax'：MinimaxClient（metaso 原生 H3 视频协议 /video_generation +
      /query/video_generation/{id}，参考音频 data URI 可用）；base 复用 TTI
      （minimax 原生根）地址，未设时回退 -vh/--ttv-host，再缺省 metaso 根。
    - 其它（默认 'seedance'）：SeedanceClient（Ark 兼容协议），等价
      seedance.create_client_from_args。
    返回的客户端都提供 call_ttv_retry（一步式图生视频，dest_path 给出时返回
    本地路径）与 create_video_task/wait_video_task/download_video（可续跑）。
    """
    ttv_type = (getattr(args, 'ttv_type', 'seedance') or 'seedance').lower()
    if ttv_type == 'minimax':
        from .minimax import MinimaxClient, DEFAULT_BASE_URL
        key = (getattr(args, 'ttv_key', None)
               or getattr(args, 'tti_key', None)
               or os.environ.get('SEEDANCE_API_KEY'))
        host = (getattr(args, 'tti_host', None)
                or getattr(args, 'ttv_host', None)
                or DEFAULT_BASE_URL)
        model = getattr(args, 'ttv_model', None) or 'MiniMax-H3'
        return MinimaxClient(api_key=key, base_url=host, model=model)
    from .seedance import create_client_from_args
    return create_client_from_args(args)
