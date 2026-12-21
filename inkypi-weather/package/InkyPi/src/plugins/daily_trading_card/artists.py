"""Optional public artist profile icons. Never infer a handle from a person's name."""
from __future__ import annotations

import re
from urllib.parse import quote

from bs4 import BeautifulSoup

from plugins.base_plugin.source_book import Source, SourceBook
from utils.cache_manager import CacheBudget
from utils.http_client import get_http_client
from utils.remote_thumbnails import load_thumbnails

DAY = 86400
UA = "InkyPi/DailyTradingCard 1.0"
# The illustrator's profile portrait at https://k-1654.wixsite.com/streamliners-go-go
ITO = "https://static.wixstatic.com/media/80b7b7_040f4dbe70a448f48b38b97cdf27e3a9~mv2.jpg"
# https://bulbapedia.bulbagarden.net/wiki/Miki_kudo and https://www.pocketmonsters.net/staff/view/7023
VERIFIED = {"miki kudo": "mikikudo_p"}
HANDLE = re.compile(r"[a-zA-Z0-9_]{1,15}")
PROFILE = re.compile(r"https://(?:www\.)?(?:twitter\.com|x\.com)/([A-Za-z0-9_]{1,15})/?")


def parse_profile(content, name):
    soup = BeautifulSoup(content, "html.parser")
    heading = soup.select_one("#firstHeading")
    article = soup.select_one(".mw-parser-output")
    if not article or not heading or heading.get_text(strip=True).casefold() != name.casefold():
        return ""
    intro = article.get_text(" ", strip=True)[:1200].casefold()
    if "pokémon trading card game" not in intro or "illustrat" not in intro:
        return ""
    handles = set()
    for anchor in article.select("a.external[href]"):
        link = PROFILE.fullmatch(anchor["href"])
        label = anchor.get_text(" ", strip=True).casefold()
        if link and name.casefold() in label and ("twitter" in label or " x" in label):
            handles.add(link[1].casefold())
    return handles.pop() if len(handles) == 1 else ""


def _lookup(name, context):
    slug = quote(name[0].upper() + name[1:].replace(" ", "_"), safe="")
    page = get_http_client().request_text(
        "GET", "https://bulbapedia.bulbagarden.net/wiki/" + slug, headers={"User-Agent": UA},
        timeout=(2, 4), context=context, allow_redirects=False, max_bytes=480 * 1024)
    return {"handle": parse_profile(page.data, name)}


def portrait(artist, directory, now, context, cached):
    if not isinstance(artist, str):
        return None
    name = " ".join(artist.split())
    if not re.fullmatch(r"[\w][\w .'-]{0,59}", name):
        return None
    if name.casefold() == "keiichiro ito":
        url = ITO
    else:
        handle = VERIFIED.get(name.casefold())
        if not handle:
            book = SourceBook(directory / "people", CacheBudget(60*DAY, 180, 256*1024),
                              schema=1, max_bytes=2048, reserve_seconds=3)
            spec = Source("illustrator", {"name": name}, lambda ctx: _lookup(name, ctx), 14*DAY, 45*DAY,
                          validate=lambda d: isinstance(d.get("handle"), str) and
                          (d["handle"] == "" or bool(HANDLE.fullmatch(d["handle"]))), timeout_seconds=5)
            result = book.load(spec, now, context=context, allow_network=not cached)
            handle = result["data"].get("handle")
        if not handle:
            return None
        url = f"https://unavatar.io/x/{handle}?fallback=false"
    return load_thumbnails([url], directory / "portraits", size=(96, 96), http=get_http_client(),
                           context=context, cached_only=cached, user_agent=UA, keep_alpha=True,
                           safe_url=lambda candidate: candidate if candidate == url else None,
                           max_bytes=768*1024, budget=CacheBudget(60*DAY, 120, 4*1024*1024),
                           render_reserve_seconds=2, revalidate_seconds=14*DAY).get(url)
