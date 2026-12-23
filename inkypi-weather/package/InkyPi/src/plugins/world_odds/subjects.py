"""What a question on 世界赔率榜 is about, told by one small picture: a company's own logo, the flags of the
countries it names, or a drawing of its subject (assets/topics).

A question's words are read in order of how much they say: a subject that is unmistakable whoever is named
(measles, a Millennium problem, a merger), then companies, then countries and their leaders, then the kind of
event (an election, a charge, a bill).
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageOps

ASSETS = Path(__file__).resolve().parent / "assets"
PLUGINS = ASSETS.parents[1]


def _table(rows, flags=re.I):
    return tuple((re.compile(rf"\b(?:{words})\b", flags), name) for words, name in rows)


# Told by the subject itself, whoever is named beside it.
PLAIN_TOPICS = _table((
    (r"measles|covid(?:-19)?|flu|influenza|ebola|mpox|hantavirus|pandemic|outbreak|virus", "virus"),
    (r"vaccines?|fda|drugs?|cancer|medicaid|medicare", "medicine"),
    (r"millennium (?:prize|solutions?|problems?)|riemann|p vs np|math(?:s|ematics)?|secp256k1", "maths"),
    (r"nuclear|iaea|uranium|enrichment|fordow|natanz", "nuclear"),
    (r"aliens?|ufos?|uaps?", "alien"),
    (r"oscars?|academy awards?|golden globes?|emmys?", "film-award"),
    (r"gta(?: vi)?|steam awards|video games?|game awards", "game"),
    (r"spotify|albums?|billboard|(?:top|#1) song", "album"),
    (r"eurovision|grammys?|concerts?|tour", "singer"),
    (r"person of the year|ceo of the year", "person"),
    (r"mars", "mars"),
    (r"starship|artemis|rockets?|moon landing|lunar", "rocket"),
    (r"hormuz|tariffs?|duty rate|shipping|canal|trade deal", "trade"),
    (r"earthquakes?|volcan(?:o|ic)|hurricanes?|wildfires?|el ni.o", "disaster"),
    (r"democratic (?:presidential |vice presidential )?(?:nominee|primary)|democrats?", "democrat"),
    (r"republican (?:presidential |vice presidential )?(?:nominee|primary)|republicans?|gop", "republican"),
    (r"box office|movies?|films?|opening week(?:end)?|rotten tomatoes|grossing|domestic gross|avengers", "film"),
))
# Companies by the logo another page already keeps.
_MAKERS, _STOCKS = "tech_pulse/assets/logos/provider-", "stocktracker/assets/logos/"
COMPANIES = _table((
    (r"openai|chatgpt|gpt-?\d\S*|sam altman", _MAKERS + "openai"), (r"anthropic|claude", _MAKERS + "anthropic"),
    (r"google|gemini|alphabet|deepmind", _MAKERS + "google"), (r"xai|x\.ai|grok", _MAKERS + "x-ai"),
    (r"meta|zuckerberg|llama|muse spark", _MAKERS + "meta-llama"), (r"microsoft|copilot", _MAKERS + "microsoft"),
    (r"nvidia|jensen huang", _MAKERS + "nvidia"), (r"deepseek", _MAKERS + "deepseek"), (r"mistral", _MAKERS + "mistralai"),
    (r"alibaba|qwen", _MAKERS + "qwen"), (r"moonshot(?: ai)?|kimi", _MAKERS + "moonshotai"), (r"tencent", _MAKERS + "tencent"),
    (r"bytedance|tiktok", _MAKERS + "bytedance"), (r"baidu", _MAKERS + "baidu"), (r"xiaomi", _MAKERS + "xiaomi"),
    (r"minimax", _MAKERS + "minimax"), (r"cohere", _MAKERS + "cohere"), (r"z\.ai|zhipu", _MAKERS + "z-ai"),
    (r"apple|tim cook|iphones?", _STOCKS + "aapl"), (r"tesla|cybercab|optimus", _STOCKS + "tsla"),
    (r"spacex|starlink", _STOCKS + "spcx"), (r"amazon", _STOCKS + "amzn"), (r"take-two|rockstar", _STOCKS + "ttwo"),
    (r"figma", _STOCKS + "fig"), (r"nintendo", _STOCKS + "ntdoy"), (r"berkshire", _STOCKS + "brk"),
))
# Countries by name, people and the places their news is about. "us" alone is a word, "US" is not.
PLACES = _table((
    (r"iran(?:ian)?|khamenei|tehran|pezeshkian|isfahan", "ir"), (r"russia(?:n)?|putin|kremlin|moscow", "ru"),
    (r"ukrain(?:e|ian)|zelenskyy?|kyiv|kostyantynivka|crimea", "ua"), (r"taiwan(?:ese)?", "tw"),
    (r"china|chinese|xi jinping|beijing|politburo", "cn"), (r"hong kong|jimmy lai", "hk"),
    (r"israeli?|netanyahu|idf", "il"), (r"gaza|hamas|palestin(?:e|ian)|west bank", "ps"), (r"leban(?:on|ese)|hezbollah", "lb"),
    (r"syrian?|al-sharaa", "sy"), (r"iraqi?", "iq"), (r"yemen|houthis?", "ye"), (r"saudi(?: arabia)?|bin salman|mbs", "sa"),
    (r"uae|emirates", "ae"), (r"qatar", "qa"), (r"turk(?:ey|iye|ish)|erdo.an", "tr"), (r"egypt", "eg"), (r"jordan", "jo"),
    (r"india|modi", "in"), (r"pakistan", "pk"), (r"bangladesh|hasina", "bd"), (r"afghanistan|taliban", "af"),
    (r"north korea|kim jong[ -]un", "kp"), (r"south korea", "kr"), (r"japan(?:ese)?|takaichi", "jp"), (r"vietnam", "vn"),
    (r"philippines", "ph"), (r"thai(?:land)?", "th"), (r"myanmar", "mm"), (r"indonesia", "id"),
    (r"uk|britain|british|starmer|united kingdom|farage", "gb"), (r"france|french|macron|le pen|bardella", "fr"),
    (r"german(?:y)?|merz|afd", "de"), (r"ital(?:y|ian)|meloni", "it"), (r"spain|spanish|s[aá]nchez", "es"), (r"portugal", "pt"),
    (r"netherlands|dutch", "nl"), (r"belgi(?:um|an)", "be"), (r"austria", "at"), (r"hungar(?:y|ian)|orb[aá]n", "hu"),
    (r"czech(?:ia)?", "cz"), (r"slovakia", "sk"), (r"romania", "ro"), (r"bulgaria", "bg"), (r"greece", "gr"),
    (r"serbian?|vu[cč]i[cć]", "rs"), (r"croatia", "hr"), (r"kosovo", "xk"), (r"poland|polish", "pl"), (r"belarus|lukashenko", "by"),
    (r"sweden|swedish", "se"), (r"norway", "no"), (r"greenland", "gl"), (r"denmark|danish", "dk"), (r"finland", "fi"),
    (r"estonia", "ee"), (r"latvia", "lv"), (r"lithuania", "lt"), (r"ireland|irish", "ie"), (r"switzerland|swiss", "ch"),
    (r"canad(?:a|ian)|carney", "ca"), (r"mexic(?:o|an)|sheinbaum", "mx"), (r"cuban?|d[ií]az-canel", "cu"),
    (r"venezuelan?|maduro|machado", "ve"), (r"colombia", "co"), (r"brazil|lula|bolsonaro", "br"), (r"argentin(?:a|e)|milei", "ar"),
    (r"chile", "cl"), (r"peru", "pe"), (r"ecuador", "ec"), (r"bolivia", "bo"), (r"panama", "pa"), (r"haiti", "ht"),
    (r"nicaragua", "ni"), (r"nigeria", "ng"), (r"ethiopia", "et"), (r"sudan", "sd"), (r"south africa", "za"), (r"somali(?:a|land)", "so"),
    (r"libya", "ly"), (r"morocco", "ma"), (r"algeria", "dz"), (r"kenya", "ke"), (r"australian?", "au"), (r"new zealand", "nz"),
    (r"armenia", "am"), (r"azerbaijan", "az"), (r"kazakhstan", "kz"), (r"moldova", "md"), (r"eu|european union", "eu"),
))
AMERICA = re.compile(r"\bU\.?S\.?(?:A\.?)?(?![a-z])|\bUnited States\b|\bAmerican?\b")
# Told by the kind of event, when no company or country is named.
EVENTS = _table((
    (r"charged|charges|arrest(?:ed)?|custody|prison|jail|indict\w*|pardon\w*|released from", "arrest"),
    (r"court|lawsuits?|ruling|trial|justices?|scotus|convicted|verdict", "court"),
    (r"senate|house of representatives|house seats|congress|shutdown|speaker|filibuster", "congress"),
    (r"\w+ act|laws?|bills?|veto\w*|moratorium|amendment|executive order", "law"),
    (r"elections?|nominee|ballot|votes?|governor|mayor|presidential|primary|referendum|president", "vote"),
    (r"out as|out before|resign\w*|removal|administration|cabinet|prime minister|secretary|leader|pm", "leader"),
    (r"ceasefire|peace|abraham accords", "peace"),
    (r"military|inva(?:de|sion)|strikes?|missiles?|drones?|nato|war|troops|clash", "war"),
    (r"border|immigra\w+|deport\w*|refugees?|visas?", "border"),
    (r"defaults?|bankrupt\w*|downgrades?", "default"),
    (r"merger|merge|acqui(?:re|red|hired?|sition)", "merger"),
    (r"robotaxis?|waymo|self-driving|ev|cars?", "car"),
    (r"humanoid|robots?", "robot"),
    (r"ai|llms?|chatbot|gpus?|compute|data cent(?:er|re)s?|models?|agi", "ai"),
    (r"ipo|market cap\w*|valuation|revenue|largest company|richest|stake", "listing"),
    (r"phones?|app store|smartphone", "phone"),
    (r"tweets?|posts?|twitter|views|followers|mrbeast|youtube|searched", "social"),
    (r"oil|opec|gasoline|natural gas|energy", "energy"),
    (r"wedding|marr(?:y|ied|iage)|engaged|divorce", "wedding"),
    (r"tv|netflix|hbo|series|season|snl|keynote", "television"),
    (r"books?|novel|bestseller", "book"),
    (r"files|declassif\w*|epstein|satoshi|identity|encryption|hack\w*", "secret"),
    (r"win|wins|winner|champion\w*|awards?|best", "trophy"),
))
# A question no word of which is known keeps to its subject.
CATEGORY_TOPICS = {"政治": "vote", "地缘": "peace", "科技": "ai", "文娱": "television", "健康": "medicine", "航天": "rocket"}


def _named(table, text, most=2):
    """The first ``most`` different names of ``table`` in the order the text gives them."""
    found = sorted((match.start(), name) for words, name in table if (match := words.search(text)))
    return list(dict.fromkeys(name for _at, name in found))[:most]


def _first(table, text):
    return next((name for words, name in table if words.search(text)), None)


def subject(title):
    """("logo", paths), ("flag", codes) or ("topic", (name,)) of a question; None when no word tells."""
    text = " ".join(str(title or "").replace("’", "'").split())
    if topic := _first(PLAIN_TOPICS, text):
        return "topic", (topic,)
    if companies := _named(COMPANIES, text):
        return "logo", tuple(companies)
    places = _named(PLACES, text)
    if AMERICA.search(text) and len(places) < 2 and (places or not _first(EVENTS, text)):
        places.append("us")
    if places:
        return "flag", tuple(places)
    topic = _first(EVENTS, text)
    return ("topic", (topic,)) if topic else None


def outcome_subject(name):
    """The logo, flag or party of an outcome that is nothing but that name ("Google", "Iran"); else None."""
    text = " ".join(str(name or "").split())
    if found := re.fullmatch(r"(?:the )?(democrat|republican)(?:ic|s)?(?: party)?", text, re.I):
        return "topic", (found[1].lower(),)
    for table, kind in ((COMPANIES, "logo"), (PLACES, "flag")):
        if found := next((mark for words, mark in table if words.fullmatch(text)), None):
            return kind, (found,)
    return ("flag", ("us",)) if AMERICA.fullmatch(text) else None


@lru_cache(maxsize=48)
def art(kind, name):
    """The picture of one mark (RGBA), trimmed; None when its file is gone."""
    path = {"topic": ASSETS / "topics" / f"{name}.png", "flag": ASSETS / "flags" / f"{name}.png"}.get(kind, PLUGINS / f"{name}.png")
    try:
        with Image.open(path) as source:
            picture = source.convert("RGBA")
    except OSError:
        return None
    return picture.crop(picture.getchannel("A").point(lambda alpha: 255 if alpha > 8 else 0).getbbox())


def contained(picture, width, height):
    return ImageOps.contain(picture, (max(1, round(width)), max(1, round(height))), Image.Resampling.LANCZOS)
