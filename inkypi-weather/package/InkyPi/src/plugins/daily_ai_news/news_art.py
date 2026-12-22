"""What 整点新闻 knows of its topics (for the lead's stand-in illustration) and its outlets' logos."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from PIL import Image

# Keyword groups, checked in order against the lead's tag and then its title.
TOPIC_KEYWORDS = (
    ("health", ("公共卫生", "卫生", "疫情", "病毒", "埃博拉", "医疗", "医院", "健康", "疾病", "疫苗", "流感")),
    ("conflict", ("冲突", "军事", "战争", "袭击", "空袭", "导弹", "武装", "战机", "军队", "停火", "以军", "胡塞")),
    ("aviation", ("航空", "飞机", "客机", "机场", "波音", "空客", "航班")),
    ("tech", ("科技", "人工智能", "芯片", "航天", "卫星", "火箭", "互联网", "数字", "半导体", "AI")),
    ("climate", ("气候", "环境", "灾害", "地震", "台风", "洪水", "暴雨", "天气", "火灾", "干旱", "高温")),
    ("justice", ("司法", "法院", "法律", "判决", "审判", "执行", "警方", "逮捕", "检方", "起诉")),
    ("sports", ("体育", "比赛", "奥运", "足球", "篮球", "冠军", "联赛")),
    ("economy", ("经济", "金融", "财经", "市场", "股市", "贸易", "经贸", "产业", "投资", "基建", "铁路", "人民币",
                 "央行", "关税", "就业", "消费", "制造")),
    ("politics", ("外交", "选举", "公投", "政治", "两岸", "会谈", "峰会", "政府", "议会", "国台办", "总统", "首相")),
)


# Topics too broad to picture a story on their own; a title with a specific topic wins.
GENERIC_TOPICS = ("politics", "news")


def _keyword_kind(text):
    value = str(text or "")
    for kind, words in TOPIC_KEYWORDS:
        if any(word in value for word in words):
            return kind
    return "news"


def topic_kind(tag, title=""):
    """The illustration topic for a story: its tag, unless the tag is generic and the title is specific."""
    kind = _keyword_kind(tag)
    if kind in GENERIC_TOPICS:
        title_kind = _keyword_kind(title)
        if title_kind not in GENERIC_TOPICS or kind == "news":
            kind = title_kind
    return kind


LOGO_DIR = Path(__file__).resolve().parent / "source_logos"
# How an outlet's logo shows on each page: in its own colours unless listed. "ink" puts the
# dark parts that would vanish on the night page in the page's ink; "invert" also turns its
# white lettering to the page colour; "silhouette" draws a white-on-colour logo all in ink.
SOURCE_LOGO_DAY = {"chinanews": "silhouette"}
SOURCE_LOGO_NIGHT = {"nyt": "ink", "guardian": "ink", "pbs_newshour": "ink", "abc_news": "ink", "bbc_news": "ink",
                     "dw": "invert"}
LOGO_MIN_CONTRAST = 2.0


@lru_cache(maxsize=32)
def _source_logo_file(key):
    try:
        with Image.open(LOGO_DIR / f"{key}.png") as source:
            return source.convert("RGBA")
    except (OSError, ValueError):
        return None


def _luminance(rgb):
    channels = [value / 255 for value in rgb[:3]]
    channels = [value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4 for value in channels]
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def source_logo(key, height, night, ink, panel):
    """The outlet's logo ``height`` px tall, as it shows on the day or night page."""
    art = _source_logo_file(key)
    if art is None:
        return None
    art = art.resize((max(1, round(art.width * height / art.height)), int(height)), Image.LANCZOS)
    mode = (SOURCE_LOGO_NIGHT if night else SOURCE_LOGO_DAY).get(key, "keep")
    if mode == "keep":
        return art
    ground = _luminance(panel)
    pixels = art.load()
    for y in range(art.height):
        for x in range(art.width):
            red, green, blue, alpha = pixels[x, y]
            if alpha < 8:
                continue
            lighter, darker = sorted((_luminance((red, green, blue)), ground), reverse=True)
            if mode == "silhouette" or (lighter + 0.05) / (darker + 0.05) < LOGO_MIN_CONTRAST:
                pixels[x, y] = (*tuple(ink)[:3], alpha)
            elif mode == "invert" and min(red, green, blue) > 220:
                pixels[x, y] = (*tuple(panel)[:3], alpha)
    return art
