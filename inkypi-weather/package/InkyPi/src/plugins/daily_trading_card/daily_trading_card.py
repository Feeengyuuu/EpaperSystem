"""Daily Pokémon card, with the printed face and rules from the same TCGdex edition."""
from contextlib import ExitStack
from datetime import date, datetime, timedelta
import logging
from math import isfinite
from zoneinfo import ZoneInfo

from plugins.base_plugin.base_plugin import BasePlugin
from plugins.base_plugin.render_provenance import attach_source_provenance
from plugins.base_plugin.source_book import STALE_CACHE, Source, SourceBook, combined_provenance
from runtime.long_task_executor import task_context_or_default
from runtime.refresh_contracts import TaskCancelled, TaskContext, TaskDeadlineExceeded
from utils.app_utils import coerce_bool
from utils.cache_manager import CacheBudget
from utils.http_client import get_http_client
from utils.remote_thumbnails import load_thumbnails
from .artists import portrait

logger = logging.getLogger(__name__)

SET = "sv03.5"
ASSETS = "https://assets.tcgdex.net/en/sv/sv03.5"
SPRITES = "https://raw.githubusercontent.com/PokeAPI/sprites/master/sprites/pokemon"
# Pokémon only. The gaps are trainers and items in Scarlet & Violet 151.
FEATURED = (*range(166, 194), *range(198, 203), 205)
# Evolving Skies uses unpadded identifiers, unlike the three-digit 151 expansion.
SKIES = (167, 175, 180, 215, 184, 189, 192, 194, 196, 198, 205, 209, 212, 218, 220, 182)
SKIES_SET = "swsh7"
ROOTS = {SET: ASSETS, SKIES_SET: "https://assets.tcgdex.net/en/swsh/swsh7"}
AGENT = "InkyPi/DailyTradingCard 1.0"
DAY = 86400
# Time kept for storing today's page while tomorrow's card is fetched.
PAGE_RESERVE_SECONDS = 5


def card_number(day, collection):
    index = day.toordinal()
    if collection == "classic":
        return 1 + index % 151
    pool = SKIES if collection == "skies" else FEATURED
    return pool[index % len(pool)]


def _get(url, context):
    context.raise_if_cancelled()
    return get_http_client().request_json("GET", url, context=context, timeout=6, max_bytes=384 * 1024,
                                          headers={"User-Agent": AGENT}).data


def _valid(card, set_id=SET):
    if not isinstance(card, dict):
        return False
    dex = (card.get("dexId") or [0])[0]
    number = card.get("localId")
    return (card.get("category") == "Pokemon" and type(dex) is int and 1 <= dex <= (151 if set_id == SET else 898)
            and isinstance(number, str) and number.isascii() and number.isdigit() and len(number) <= 3
            and (int(number) in SKIES if set_id == SKIES_SET else
                 (len(number) == 3 and (1 <= int(number) <= 151 or int(number) in FEATURED)))
            and card.get("id") == f"{set_id}-{number}" and (card.get("set") or {}).get("id") == set_id
            and card.get("image") == f"{ROOTS[set_id]}/{number}"
            and isinstance(card.get("name"), str) and bool(card["name"].strip())
            and all(isinstance(a, dict) for a in card.get("attacks", []))
            and bool(card.get("attacks") or card.get("abilities")))


def _species(dex, context):
    raw = _get(f"https://pokeapi.co/api/v2/pokemon-species/{dex}/", context)
    if raw.get("id") != dex:
        return {}
    text = {}
    for source, key, field in (("names", "name", "cn"), ("genera", "genus", "genus"),
                               ("flavor_text_entries", "flavor_text", "note")):
        for row in reversed(raw.get(source) or []):
            if row.get("language", {}).get("name") == "zh-hans" and row.get(key):
                text[field] = "".join(row[key].split())[:90]
                break
    return text


def _sizes(number, set_id=SET):
    return tuple(f"{ROOTS[set_id]}/{number}/{variant}" for variant in ("high.webp", "high.png", "low.webp"))


def _valid_rate(row, today):
    if not isinstance(row, dict) or row.get("base") != "EUR" or row.get("quote") != "USD":
        return False
    try:
        age = (today - date.fromisoformat(row["date"])).days
    except (ValueError, KeyError, TypeError):
        return False
    rate = row.get("rate")
    return (0 <= age <= 7 and type(rate) in (float, int) and 0 < rate < 100 and isfinite(rate))


def _exchange(book, now, context, cached):
    rate = Source("frankfurter", {"provider": "ECB", "pair": "EURUSD"},
                  lambda ctx: _get("https://api.frankfurter.dev/v2/rate/EUR/USD?providers=ECB", ctx),
                  12 * 3600, 7 * DAY, validate=lambda row: _valid_rate(row, now.date()), timeout_seconds=7)
    return book.load(rate, now, allow_network=not cached, context=context)


class DailyTradingCard(BasePlugin):
    def render_cached_display(self, settings, device_config, *, resolved_theme_context):
        return self.render_themed_image(settings, device_config, theme_render_only=True,
                                        resolved_theme_context=resolved_theme_context)

    def generate_image(self, settings, device_config):
        from .render import render

        settings = settings or {}
        theme = settings.get("_inkypi_theme") or self.resolve_theme(settings, device_config)
        cached = any(coerce_bool(settings.get(k)) for k in
                     ("_theme_render_only", "_cached_render_only", "cached_render_only"))
        now = datetime.now(ZoneInfo("America/Los_Angeles"))
        collection = settings.get("collection")
        if collection not in ("classic", "skies"):
            collection = "featured"
        set_id = SKIES_SET if collection == "skies" else SET
        context = task_context_or_default(timeout_seconds=42)
        directory = self.cache_dir(env_var="DAILY_TRADING_CARD_CACHE_DIR", leaf="cache")
        book = SourceBook(directory / "data", CacheBudget(21 * DAY, 8, 512 * 1024), schema=1, max_bytes=64 * 1024)

        def image(url, ctx, *, offline):
            # Every URL is constructed here from a fixed asset root and a validated number.
            return load_thumbnails([url], directory / "images", http=get_http_client(), context=ctx,
                                   user_agent=AGENT, cached_only=offline, keep_alpha=True, size=(520, 720),
                                   safe_url=lambda candidate: candidate if candidate == url else None,
                                   render_reserve_seconds=1).get(url)

        def fetch(ctx, day):
            number = str(card_number(day, collection))
            if set_id == SET:
                number = number.zfill(3)
            card = _get(f"https://api.tcgdex.net/v2/en/cards/{set_id}-{number}", ctx)
            if not _valid(card, set_id) or card["localId"] != number:
                raise ValueError("TCGdex card and artwork do not match")
            # Publish only a card with a readable face. Keep yesterday intact on a media failure.
            for url in _sizes(number, set_id):
                face = image(url, ctx, offline=False)
                if face is not None:
                    with face:
                        if 0.6 <= face.width / face.height <= 0.8:
                            break
            else:
                raise ValueError("Missing collectible artwork")
            try:
                card["species"] = _species(card["dexId"][0], ctx)
            except TaskCancelled:
                raise
            except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
                card["species"] = {}
            card["day"] = day.isoformat()
            card["face"] = url
            return card

        def edition(day, fresh_seconds, **slot):
            return Source("tcgdex", {"set": set_id, "collection": collection, **slot}, lambda ctx: fetch(ctx, day),
                          fresh_seconds, 14 * DAY,
                          validate=lambda c: _valid(c, set_id) and c.get("face") in _sizes(c["localId"], set_id),
                          timeout_seconds=30)

        def load(source, day, ctx, network):
            """The kept card when it is the one of ``day``, otherwise that day's from the network."""
            previous = book.read(source)
            current = (previous or {}).get("data", {}).get("day") == day.isoformat()
            return book.load(source, now, allow_network=network, context=ctx, kept=previous, force=not current)

        today, tomorrow = now.date(), now.date() + timedelta(days=1)
        # The next day's card waits in a slot of its own: the page turns at midnight, hours before
        # the next refresh.
        ahead = edition(tomorrow, 2 * DAY, slot="next")

        def fetch_ahead():
            spare = TaskContext(context.cancel_event, context.deadline_monotonic - PAGE_RESERVE_SECONDS, context.clock)
            try:
                card = load(ahead, tomorrow, spare, True).get("data") or {}
                if card.get("day") != tomorrow.isoformat():
                    return
                for picture in (image(f"{SPRITES}/{card['dexId'][0]}.png", spare, offline=False),
                                portrait(card.get("illustrator"), directory, now, spare, False)):
                    if picture is not None:
                        picture.close()
            except TaskCancelled as error:
                if not isinstance(error, TaskDeadlineExceeded):
                    raise
                context.raise_if_cancelled()
            except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError) as error:
                logger.warning("Tomorrow's card could not be kept (%s)", type(error).__name__)

        result = load(edition(today, DAY), today, context, not cached)
        kept_day = (result.get("data") or {}).get("day") or ""
        if kept_day != today.isoformat():
            waiting = book.load(ahead, now, allow_network=False, context=context)
            waiting_day = waiting["data"].get("day") or ""
            # Also a day later still, when no refresh succeeded since: the page never turns back.
            if kept_day < waiting_day <= today.isoformat():
                # A refresh that had to fall back on it stays marked as one that failed.
                current = cached and waiting_day == today.isoformat()
                result = waiting if current else {**waiting, "state": STALE_CACHE}
        card = result.get("data") or {}
        if not card:
            raise RuntimeError("暂无可用的收藏卡，请刷新数据")
        sources = [result]
        if ((card.get("pricing") or {}).get("cardmarket") or {}).get("unit") == "EUR":
            sources.append(_exchange(book, now, context, cached))
            card = {**card, "fx": sources[-1].get("data") or {}}
        face = image(card["face"], context, offline=cached)
        if face is None:
            raise RuntimeError("卡面缓存缺失，请刷新数据")
        with face, ExitStack() as pictures:
            dex = card["dexId"][0]
            sprite = image(f"{SPRITES}/{dex}.png", context, offline=cached)
            if sprite is not None:
                pictures.callback(sprite.close)
            avatar = portrait(card.get("illustrator"), directory, now, context, cached)
            if avatar is not None:
                pictures.callback(avatar.close)
            page = render(card, face, sprite, theme["mode"] == "night", self.get_dimensions(device_config),
                          avatar=avatar)
        context.raise_if_cancelled()
        if not cached:
            fetch_ahead()
        return attach_source_provenance(page, combined_provenance(sources), detail="daily_trading_card")
