"""整点新闻: the plugin entry, the day's cached brief and the page.

The work is split by concern; each part is a mixin of DailyAINews:
- news_sources: feed lists and sections, RSS fetching and ranking, recently shown titles;
- news_market: A-share and US index quotes for the market strip;
- news_brief: the AI prompt (as data at the top), the call, and the checks that turn its
  reply into a brief, plus the RSS-only fallback;
- news_text: traditional-to-simplified and English-name tables for visible text;
- news_common: helpers and column limits shared by all of them;
- news_layout and news_art: drawing the page.
This module decides when to fetch or reuse the cached brief and hands it to the layout.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from PIL import Image, ImageFont, ImageOps
import pytz

from plugins.base_plugin.base_plugin import BasePlugin
from plugins.base_plugin.presentation import PresentationMode
from plugins.base_plugin.render_provenance import (
    SourceProvenance,
    attach_source_provenance,
)
from plugins.context_cache import write_context
from runtime.long_task_executor import task_context_or_default
from runtime.refresh_contracts import TaskCancelled
from utils.app_utils import (
    get_available_font_names,
    get_base_ui_font,
    get_font,
)
from utils.fonts import load_font
from utils.http_client import get_http_client
from utils.image_utils import text_width
from utils.remote_thumbnails import load_thumbnails
from utils.theme_utils import get_theme_palette

from . import news_art, news_pictures
from . import news_common as common
from .news_brief import DEFAULT_MODEL, NEWS_TAG_MAX_CHARS, NewsBriefMixin, summary_model  # noqa: F401
from .news_common import MAINLAND_NEWS_MAX, WORLD_NEWS_MAX
from .news_blocks import photo_first, story_blocks
from .news_layout import NewsPage, date_text as news_date_text
from .news_market import MARKET_GROUPS, MARKET_SHORT_NAMES, NewsMarketMixin
from .news_sources import NewsSourcesMixin, lead_image_url

logger = logging.getLogger(__name__)

DEFAULT_TITLE = "整点新闻"
DEFAULT_FONT = "Microsoft YaHei"
PLUGIN_DIR = Path(__file__).resolve().parent
TITLE_WORDMARK_IMAGE = "title_wordmark.png"
TITLE_WORDMARK_SIZE = (220, 58)
SUMMARY_SCHEMA_VERSION = "mainland-world-lead-tags-v20"
# The page's accents are refined modern tones, not the panel's six pure inks: crimson for mainland
# news, cobalt for world news, and one tone to each family of subjects (news_layout.TAG_ACCENTS).
# Emerald pairs with the crimson for market moves. Night lifts each tone so it reads on black.
PAGE_DAY_COLOURS = {"red": (200, 30, 50), "blue": (37, 84, 199), "green": (5, 140, 98), "amber": (196, 98, 0),
                    "violet": (108, 62, 190), "teal": (10, 122, 142)}
PAGE_NIGHT_COLOURS = {"red": (255, 99, 112), "blue": (122, 162, 255), "green": (52, 211, 153),
                      "amber": (255, 168, 64), "violet": (184, 150, 255), "teal": (72, 204, 220), "panel": (0, 0, 0)}
# The page is laid out for the 800x480 panel; other displays get it scaled to fit.
PAGE_SIZE = (800, 480)
# The lead story's picture (its RSS item's, see news_sources.LEAD_IMAGE_HOSTS): fetched on a data
# refresh into its own cache, at most this large, within this many seconds; a redraw reads the cache.
LEAD_PHOTO_PIXELS = (360, 240)
LEAD_PHOTO_SECONDS = 12
# One story of each block of stories (news_blocks) lends it its article's picture: at most
# STORY_NEW_PAGES article pages are read for them a refresh, within STORY_PHOTO_SECONDS.
STORY_NEW_PAGES = 12
STORY_PHOTO_SECONDS = 30
STORY_PHOTO_PIXELS = (480, 360)
LEAD_PHOTO_USER_AGENT = "InkyPi Daily AI News/1.0"
# The lead's headline is set in a newspaper's serif banner face (Noto Serif SC at its heaviest,
# kept to GB 2312, tools/build_news_headline_font.py); a headline it cannot set whole keeps the
# page's face.
HEADLINE_FONT = Path(__file__).resolve().parents[2] / "static" / "fonts" / "NotoSerifSC-Black-Headline.ttf"
# Each outlet's logo (source_logos/<key>.png) by its story links' host, else by words in the
# feed's name.
SOURCE_LOGO_HOSTS = {
    "chinanews.com.cn": "chinanews", "chinanews.com": "chinanews", "bbc.co.uk": "bbc_news", "bbc.com": "bbc_news",
    "npr.org": "npr", "nytimes.com": "nyt", "theguardian.com": "guardian", "aljazeera.com": "al_jazeera",
    "france24.com": "france24", "dw.com": "dw", "pbs.org": "pbs_newshour", "abcnews.go.com": "abc_news",
    "abcnews.com": "abc_news", "rthk.hk": "rthk",
}
SOURCE_LOGO_NAMES = (
    ("中国新闻网", "chinanews"), ("中新网", "chinanews"), ("BBC", "bbc_news"), ("NPR", "npr"), ("纽约时报", "nyt"),
    ("NYTimes", "nyt"), ("卫报", "guardian"), ("Guardian", "guardian"), ("半岛", "al_jazeera"), ("法国24", "france24"),
    ("France 24", "france24"), ("德国之声", "dw"), ("PBS", "pbs_newshour"), ("ABC", "abc_news"), ("香港电台", "rthk"),
    ("RTHK", "rthk"),
)

# What an outlet is called on the page; another goes by its feed's name.
OUTLET_NAMES = {"chinanews": "中新网", "bbc_news": "BBC", "npr": "NPR", "nyt": "纽约时报", "guardian": "卫报",
                "al_jazeera": "半岛电视台", "france24": "法国24", "dw": "德国之声", "pbs_newshour": "PBS", "abc_news": "ABC",
                "rthk": "香港电台"}


class DailyAINews(NewsSourcesMixin, NewsMarketMixin, NewsBriefMixin, BasePlugin):
    def presentation_mode(self, settings):
        return PresentationMode.NO_CHANGE

    def generate_settings_template(self):
        params = super().generate_settings_template()
        params["style_settings"] = True
        params["api_key"] = {
            "required": True,
            "service": "OpenAI or Groq",
            "expected_key": "OPEN_AI_SECRET or GROQ_API_KEY",
        }
        params["available_fonts"] = get_available_font_names(default=DEFAULT_FONT)
        return params

    @staticmethod
    def _cache_only(settings):
        return any(common._enabled(settings.get(key))
                   for key in ("_theme_render_only", "_cached_render_only", "cached_render_only"))

    def generate_image(self, settings, device_config):
        settings = settings or {}
        dimensions = self.get_dimensions(device_config)

        tz_name = device_config.get_config("timezone") or "America/Los_Angeles"
        now = datetime.now(pytz.timezone(tz_name))

        try:
            brief = self._get_brief(settings, device_config, now)
        except TaskCancelled:
            raise
        except Exception as exc:
            if self._cache_only(settings):
                raise
            logger.exception("Daily AI news failed")
            brief = self._fallback_brief(settings, now, str(exc))
            brief = self._mark_source_provenance(
                brief,
                SourceProvenance.LOCAL_FALLBACK,
            )

        brief = self._simplify_chinese_payload(brief)
        if (not self._cache_only(settings) and brief.get("_source_provenance") not in
                {SourceProvenance.STALE_CACHE.value, SourceProvenance.LOCAL_FALLBACK.value}):
            self._write_news_context(brief, now)
        theme_context = settings.get("_inkypi_theme") or self.resolve_theme(settings, device_config, now=now)
        image = self._render(dimensions, settings, brief, now, theme_context)
        return attach_source_provenance(
            image,
            brief.get("_source_provenance", SourceProvenance.LOCAL_FALLBACK),
            detail="daily_ai_news",
        )

    def _write_news_context(self, brief: dict[str, Any], now: datetime) -> None:
        payload = brief.get("brief") if isinstance(brief, dict) else {}
        if not isinstance(payload, dict):
            return

        context_news = self._as_list(payload.get("top"), MAINLAND_NEWS_MAX + WORLD_NEWS_MAX)
        if not context_news:
            context_news = self._as_list(payload.get("mainland"), MAINLAND_NEWS_MAX) + self._as_list(payload.get("world"), WORLD_NEWS_MAX)
        if isinstance(payload.get("lead"), dict):
            context_news = [payload["lead"], *context_news]

        items = []
        for item in context_news[:MAINLAND_NEWS_MAX + WORLD_NEWS_MAX + 1]:
            if isinstance(item, dict):
                title = str(item.get("title") or "").strip()
                why = str(item.get("why") or "").strip()
            else:
                title = str(item or "").strip()
                why = ""
            if title:
                items.append({"title": title[:120], "why": why[:140]})

        write_context(
            "daily_ai_news",
            {
                "kind": "news",
                "source": "Daily AI News",
                "summary": str(payload.get("lede") or "").strip()[:160],
                "items": items,
                "sources": payload.get("sources") or [],
                "from_cache": bool(brief.get("from_cache")),
                "source_provenance": brief.get("_source_provenance"),
            },
            generated_at=brief.get("generated_at") or now,
            ttl_seconds=24 * 60 * 60,
        )

    def _get_brief(self, settings, device_config, now: datetime) -> dict[str, Any]:
        model = summary_model(settings.get("model"))
        feeds_text = self._effective_feeds_text(settings.get("feed_urls"))
        max_items = common._parse_int(settings.get("max_items"), 22, 6, 40)
        cache_only_render = self._cache_only(settings)
        force_refresh = common._enabled(settings.get("force_refresh")) and not cache_only_render
        date_key = now.strftime("%Y-%m-%d")
        cache_key = self._cache_key(
            date_key,
            model,
            feeds_text,
            max_items,
            settings.get("region_focus"),
        )
        cache_dir = self._cache_dir(create=False) if cache_only_render else self._cache_dir()
        cache_file = cache_dir / "brief.json"
        cached = common._safe_json_load(cache_file, {})
        cache_matches = cached.get("cache_key") == cache_key
        # A theme redraw only recolors the brief on screen. After local midnight
        # that is still the previous day's brief until the scheduled DATA
        # refresh, but never one built for other settings or another schema.
        if (
            cache_only_render
            and cached.get("brief")
            and not cache_matches
            and not self._brief_built_for_settings(
                cached,
                model,
                feeds_text,
                max_items,
                settings.get("region_focus"),
            )
        ):
            raise RuntimeError(
                "Theme-only redraw requires a matching Daily AI News cache."
            )
        if cached.get("brief") and (cache_only_render or (cache_matches and not force_refresh)):
            cached["from_cache"] = True
            provenance = SourceProvenance.FRESH_CACHE if cache_matches else SourceProvenance.STALE_CACHE
            return self._mark_source_provenance(cached, provenance)
        if cache_only_render:
            raise RuntimeError("Theme-only redraw requires a warm Daily AI News cache.")

        if (
            force_refresh
            and cache_matches
            and cached.get("date") == date_key
            and not self._allow_api_call(settings, date_key)
        ):
            cached["from_cache"] = True
            cached["notice"] = "已按今日 API 限额复用计划内最新缓存。"
            return self._mark_source_provenance(cached, SourceProvenance.FRESH_CACHE)

        recent_titles = self._load_recent_news_titles(now)
        items = self._drop_stale_items(self._fetch_items(feeds_text, max_items), now)
        items = self._rank_news_items(items, now, recent_titles)
        items = self._drop_recently_shown_items(items, recent_titles)
        items = self._diversify_news_items(items, max_items)
        if not items:
            stale = cached if cached.get("brief") else None
            if stale:
                stale["from_cache"] = True
                stale["warning"] = "新闻源暂不可用，显示旧缓存。"
                return self._mark_source_provenance(stale, SourceProvenance.STALE_CACHE)
            raise RuntimeError("No RSS items could be fetched.")

        stale = cached if cached.get("brief") else None
        stale_matches_current_settings = bool(stale and cache_matches)
        market_snapshot = self._fetch_market_snapshot(now, device_config)
        openai_key = device_config.load_env_key("OPEN_AI_SECRET") or device_config.load_env_key("OPENAI_API_KEY")
        groq_key = device_config.load_env_key("GROQ_API_KEY")
        claude_key = device_config.load_env_key("ANTHROPIC_API_KEY") or device_config.load_env_key("CLAUDE_API_KEY")
        can_call_ai = self._allow_api_call(settings, date_key)
        rss_needs_translation = self._rss_items_need_translation(items)

        if openai_key or groq_key or claude_key:
            if not can_call_ai:
                if stale_matches_current_settings or (stale and rss_needs_translation):
                    stale["from_cache"] = True
                    stale["warning"] = "已达到今日 API 调用上限，显示旧中文缓存。"
                    return self._mark_source_provenance(stale, SourceProvenance.STALE_CACHE)
                brief = self._rss_only_brief(items, "已达到今日 API 调用上限，使用 RSS 兜底。", recent_titles)
            else:
                try:
                    brief = self._summarize_with_ai(openai_key, groq_key, model, settings, items, market_snapshot, now,
                                                    recent_titles, claude_key=claude_key)
                except TaskCancelled:
                    raise
                except Exception as exc:
                    logger.warning("AI summary failed; using RSS fallback: %s", exc)
                    if stale_matches_current_settings or (stale and rss_needs_translation):
                        stale["from_cache"] = True
                        stale["warning"] = f"AI 摘要失败，显示旧中文缓存：{str(exc)[:80]}"
                        return self._mark_source_provenance(stale, SourceProvenance.STALE_CACHE)
                    brief = self._rss_only_brief(items, f"AI 摘要失败，使用 RSS 兜底：{str(exc)[:60]}", recent_titles)
        else:
            if stale and rss_needs_translation:
                stale["from_cache"] = True
                stale["warning"] = "未配置 AI 密钥，显示旧中文缓存。"
                return self._mark_source_provenance(stale, SourceProvenance.STALE_CACHE)
            brief = self._rss_only_brief(items, "未配置 AI 密钥，使用 RSS 兜底。", recent_titles)

        payload_model = brief.pop("_model", model)
        usage = brief.pop("_usage", None)
        used_ai = bool(brief.pop("_used_ai", False))
        payload_warning = brief.pop("_fallback_warning", "")
        payload = {
            "cache_key": cache_key,
            "date": date_key,
            "generated_at": now.isoformat(),
            "model": payload_model,
            "items": items[:max_items],
            "market_snapshot": market_snapshot,
            "brief": brief,
            "from_cache": False,
        }
        if payload_warning:
            payload["warning"] = payload_warning
        if usage:
            # The brief's tokens, to weigh the model's cost.
            payload["ai_usage"] = usage
        payload = self._simplify_chinese_payload(payload)
        common._safe_json_write(cache_file, payload)
        self._record_recent_news_titles(payload, now)
        if used_ai:
            self._record_api_call(date_key)
        return self._mark_source_provenance(payload, SourceProvenance.LIVE)

    @staticmethod
    def _mark_source_provenance(payload, provenance):
        result = dict(payload)
        result["_source_provenance"] = SourceProvenance(provenance).value
        return result

    def _cache_dir(self, create=True) -> Path:
        return self.cache_dir(leaf="cache", create=create)

    def _cache_key(self, date_key: str, model: str, feeds_text: str, max_items: int, region_focus: Any) -> str:
        raw = "\n".join([SUMMARY_SCHEMA_VERSION, date_key, model, feeds_text, str(max_items), str(region_focus or "")])
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _brief_built_for_settings(
        self,
        cached: dict[str, Any],
        model: str,
        feeds_text: str,
        max_items: int,
        region_focus: Any,
    ) -> bool:
        """Return whether a cached brief matches these settings on its own date."""
        date_key = cached.get("date")
        if not isinstance(date_key, str) or not date_key:
            return False
        return cached.get("cache_key") == self._cache_key(
            date_key,
            model,
            feeds_text,
            max_items,
            region_focus,
        )


    def _render(self, dimensions, settings, payload: dict[str, Any], now: datetime, theme_context=None) -> Image.Image:
        raw_title = str(settings.get("brief_title") or "").strip()
        title = DEFAULT_TITLE if not raw_title or raw_title == "二狗新闻" else raw_title
        title = self._simplify_chinese_text(title)
        payload = self._simplify_chinese_payload(payload)
        brief = payload.get("brief") or {}
        palette = self._page_palette(theme_context)
        lead, mainland, world = self._page_news(brief, payload)
        img = self._base_background(PAGE_SIZE, palette["background"], (theme_context or {}).get("mode", "day"))
        result = photo = None
        story_photos = {}
        try:
            photo = self._lead_picture(lead, settings) if lead else None
            if photo is not None:
                lead["photo"] = photo
            columns = [story_blocks(mainland), story_blocks(world)]
            story_photos = self._story_pictures(columns, settings)
            NewsPage(self, img, palette, DEFAULT_FONT).render(
                title=title,
                lead=lead,
                columns=list(zip(("国内", "国际"), columns)),
                quotes=self._page_quotes(payload),
                meta=self._page_meta(payload, now, lead, mainland, world),
            )
            result = img if tuple(dimensions) == PAGE_SIZE else self._fit_page(img, dimensions, palette["background"])
            return result
        finally:
            if result is not img:
                img.close()
            if photo is not None:
                photo.close()
            for picture in story_photos.values():
                picture.close()

    @staticmethod
    def _fit_page(page: Image.Image, dimensions, background) -> Image.Image:
        """The 800x480 page scaled to fit another display, centred on the page colour."""
        resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
        fitted = ImageOps.contain(page, tuple(int(value) for value in dimensions), method=resample)
        canvas = Image.new("RGB", tuple(int(value) for value in dimensions), background)
        canvas.paste(fitted, ((canvas.width - fitted.width) // 2, (canvas.height - fitted.height) // 2))
        return canvas

    def _page_palette(self, theme_context) -> dict[str, Any]:
        palette = dict(self._render_palette(theme_context))
        night = isinstance(theme_context, dict) and theme_context.get("mode") == "night"
        palette.update(PAGE_NIGHT_COLOURS if night else PAGE_DAY_COLOURS)
        return palette

    def _page_news(self, brief: dict[str, Any], payload: dict[str, Any]):
        """The lead story and the two columns, the lead never repeated in a column."""
        mainland = [self._page_item(item) for item in self._render_news_section_items(brief, payload, "mainland")]
        world = [self._page_item(item) for item in self._render_news_section_items(brief, payload, "world")]
        mainland = self._without_world_copies([item for item in mainland if item], world)
        world = [item for item in world if item]
        raw_lead = brief.get("lead") if isinstance(brief.get("lead"), dict) else None
        lead = self._page_item(raw_lead) if raw_lead else None
        section = str((raw_lead or {}).get("section") or "")
        if lead:
            mainland = [item for item in mainland if not self._similar_news_title(item["title"], lead["title"])]
            world = [item for item in world if not self._similar_news_title(item["title"], lead["title"])]
        elif mainland:
            lead, section = mainland.pop(0), "mainland"
        elif world:
            lead, section = world.pop(0), "world"
        if lead:
            lead["section"] = "world" if section == "world" else "mainland"
            # The lead's outlet: as the brief recorded it, else the RSS item its title matches.
            origin = raw_lead if raw_lead and (raw_lead.get("source") or raw_lead.get("link")) else {}
            self._add_origin(lead, payload, origin)
        for item in mainland + world:
            self._add_origin(item, payload)
        return lead, mainland, world

    def _add_origin(self, story: dict[str, Any], payload: dict[str, Any], origin: dict[str, Any] | None = None) -> None:
        """Where and when the story was published, from the RSS item its link names (one the brief kept
        no link for is found again by its title): its link, outlet, hour and the item's picture."""
        link = str(story.get("link") or (origin or {}).get("link") or "")
        items = [item for item in payload.get("items") or [] if isinstance(item, dict)]
        item = next((item for item in items if link and str(item.get("link") or "") == link), None)
        if item is None and not link:
            item = self._lead_item(story["title"], payload)
        origin = {**(item or {}), **{key: value for key, value in (origin or {}).items() if value}}
        story["link"] = str(link or origin.get("link") or "")
        source = str(origin.get("source") or "").strip()
        story["source_logo"] = self._source_logo_key(source, story["link"])
        story["source_name"] = OUTLET_NAMES.get(story["source_logo"], source[:6])
        story["time"] = self._story_time(origin.get("published"), payload)
        story["image_url"] = self._lead_image_url({"image": origin.get("image"), "link": story["link"]}, payload)

    def _story_time(self, published: Any, payload: dict[str, Any]) -> str:
        """The hour a story was published, in the brief's own time zone; its day when that is over a
        day before the brief."""
        moment = self._parse_published(str(published or ""))
        if moment is None:
            return ""
        try:
            generated = datetime.fromisoformat(str(payload.get("generated_at") or ""))
        except ValueError:
            generated = None
        if generated is None or generated.tzinfo is None:
            return f"{moment:%H:%M}"
        moment = moment.astimezone(generated.tzinfo)
        return f"{moment:%H:%M}" if generated - moment < timedelta(hours=24) else f"{moment.month}/{moment.day}"

    def _story_pictures(self, columns, settings) -> dict[str, Image.Image]:
        """{picture URL: photo}, one for each block of stories in ``columns``: that of the first of its
        stories to have one, which then opens the block. A story's is its RSS item's, else the one its
        article page names. Every block's first story is tried before any block's second; pages already
        read answer from what is kept, and at most STORY_NEW_PAGES new ones are read a refresh."""
        cached_only = self._cache_only(settings)
        directory = self._cache_dir(create=not cached_only) / "lead_photos"
        kept, context, budget = directory / "articles.json", task_context_or_default(STORY_PHOTO_SECONDS), STORY_NEW_PAGES
        places = [(blocks, index) for blocks in columns for index in range(len(blocks))]
        chosen = {}
        for depth in range(max((len(blocks[index]) for blocks, index in places), default=0)):
            for number, (blocks, index) in enumerate(places):
                if number in chosen or depth >= len(blocks[index]):
                    continue
                story = blocks[index][depth]
                link, url = story.get("link") or "", story.get("image_url") or ""
                if link and not url:
                    known = news_pictures.article_known(link, kept)
                    if not known and not cached_only:
                        if budget <= 0:
                            continue
                        budget -= 1
                    try:
                        url = news_pictures.article_picture(link, kept, http=get_http_client(), context=context,
                                                            cached_only=cached_only)
                    except TaskCancelled:
                        raise
                    except Exception as exc:  # noqa: BLE001 - the block's next story may have one.
                        logger.warning("Daily AI news story picture skipped: %s", type(exc).__name__)
                if url and url not in [other["photo_url"] for other in chosen.values()]:
                    chosen[number] = story
                    story["photo_url"] = url
        if not chosen:
            return {}
        try:
            photos = load_thumbnails([story["photo_url"] for story in chosen.values()], directory / "blocks",
                                     http=get_http_client(), context=context, cached_only=cached_only,
                                     safe_url=lead_image_url, user_agent=LEAD_PHOTO_USER_AGENT, size=STORY_PHOTO_PIXELS)
        except TaskCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - the blocks stand on the bare page.
            logger.warning("Daily AI news story photos skipped: %s", type(exc).__name__)
            return {}
        for number, story in chosen.items():
            if photos.get(story["photo_url"]) is not None:
                blocks, index = places[number]
                story["photo"] = photos[story["photo_url"]]
                blocks[index] = photo_first(blocks[index], story)
        return photos

    @staticmethod
    def _lead_image_url(origin: dict[str, Any], payload: dict[str, Any]) -> str:
        """The lead's picture: its RSS item's (found by the story's link), on an allowed host; "" for none."""
        url = lead_image_url(origin.get("image"))
        link = str(origin.get("link") or "")
        if url or not link:
            return url or ""
        return next((lead_image_url(item.get("image")) for item in payload.get("items") or []
                     if isinstance(item, dict) and str(item.get("link") or "") == link
                     and lead_image_url(item.get("image"))), "")

    def _lead_picture(self, lead: dict[str, Any], settings) -> Image.Image | None:
        """The picture under the lead's headline (news_pictures): its article page's photo, else its
        RSS item's, else the generated illustration of its topic."""
        cached_only = self._cache_only(settings)
        photo = None
        try:
            url = news_pictures.article_picture(
                lead.get("link"), self._cache_dir(create=not cached_only) / "lead_photos" / "articles.json",
                http=get_http_client(), context=task_context_or_default(LEAD_PHOTO_SECONDS), cached_only=cached_only)
        except TaskCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - the RSS picture or the topic's illustration stands in.
            logger.warning("Daily AI news article picture skipped: %s", type(exc).__name__)
            url = ""
        for candidate in dict.fromkeys(item for item in (url, lead.get("image_url")) if item):
            photo = self._lead_photo(candidate, settings)
            if photo is not None:
                return photo
        return news_pictures.topic_backdrop(news_art.topic_kind(lead.get("tag"), lead.get("title")))

    def _lead_photo(self, url: str, settings) -> Image.Image | None:
        """The lead's picture from its cache, fetched first on a data refresh; None when it is not at hand."""
        if not url:
            return None
        cached_only = self._cache_only(settings)
        try:
            found = load_thumbnails([url], self._cache_dir(create=not cached_only) / "lead_photos",
                                    http=get_http_client(), context=task_context_or_default(LEAD_PHOTO_SECONDS),
                                    cached_only=cached_only, safe_url=lead_image_url,
                                    user_agent=LEAD_PHOTO_USER_AGENT, size=LEAD_PHOTO_PIXELS)
        except TaskCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - a missing picture leaves the lead as it was.
            logger.warning("Daily AI news lead photo skipped: %s", type(exc).__name__)
            return None
        return found.get(url)

    @staticmethod
    def _source_logo_key(source: Any, link: Any) -> str:
        """The outlet's logo key from a story link's host, else from its feed's name; "" for none."""
        host = re.sub(r"^www\.", "", urlparse(str(link or "")).netloc.lower().split(":")[0])
        key = next((key for domain, key in SOURCE_LOGO_HOSTS.items() if host == domain or host.endswith("." + domain)),
                   "")
        name = str(source or "")
        return key or next((key for word, key in SOURCE_LOGO_NAMES if word.lower() in name.lower()), "")

    def _lead_item(self, title: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        """The RSS item a title comes from: the one that opens with the same words, else one much like it."""
        items = [(item, str(item.get("title") or "").strip()) for item in payload.get("items") or []
                 if isinstance(item, dict) and str(item.get("title") or "").strip()]
        whole = next((item for item, words in items if words.startswith(title) or title.startswith(words)), None)
        return whole or next((item for item, words in items if self._similar_news_title(title, words)), None)

    def _page_item(self, item) -> dict[str, str] | None:
        title, why = self._news_text(item)
        # Briefs cached before a sanitizer fix are tidied here as well.
        title = self._tidy_visible_text(title)
        if not title:
            return None
        # Cached tags from before the fixed vocabulary are mapped onto it too.
        tag = self._normalized_tag(item.get("tag"), title) if isinstance(item, dict) and "tag" in item else ""
        link = str(item.get("link") or "") if isinstance(item, dict) else ""
        return {"title": title, "why": self._tidy_visible_text(why), "tag": tag[:NEWS_TAG_MAX_CHARS], "link": link}

    def _page_quotes(self, payload: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
        groups = (payload.get("market_snapshot") or {}).get("groups") or {}
        quotes = {}
        for key in MARKET_GROUPS:
            rows = groups.get(key) if isinstance(groups.get(key), list) else []
            quotes[key] = [
                {
                    "label": MARKET_SHORT_NAMES.get(str(row.get("name") or ""), str(row.get("name") or row.get("symbol") or "")),
                    "price": row.get("price"),
                    "change_pct": row.get("change_pct"),
                }
                for row in rows[:3]
                if isinstance(row, dict)
            ]
        return quotes

    def _page_meta(self, payload: dict[str, Any], now: datetime, lead, mainland, world) -> dict[str, Any]:
        """The header's words and what each column's heading says of its outlets."""
        try:
            generated = datetime.fromisoformat(str(payload.get("generated_at") or ""))
        except ValueError:
            generated = now

        def outlets(stories):
            return list(dict.fromkeys(story["source_name"] for story in stories if story.get("source_name")))

        stories = [story for story in (lead, *mainland, *world) if story]
        count = len(outlets(stories))
        home, abroad = outlets(mainland), outlets(world)
        return {
            "date_text": news_date_text(generated),
            "detail": f"{generated:%H:%M} 更新" + (" · 缓存" if payload.get("from_cache") else ""),
            "note": f"今日 {len(stories)} 条" + (f" · {count} 家媒体" if count else ""),
            "warning": str(payload.get("warning") or "").strip(),
            "section_notes": {
                "国内": "chinanews" if home == [OUTLET_NAMES["chinanews"]] else f"{len(home)} 家媒体" if home else "",
                "国际": f"{len(abroad)} 家外媒" if abroad else "",
            },
        }

    @staticmethod
    def _render_palette(theme_context):
        if not isinstance(theme_context, dict) or theme_context.get("mode") != "night":
            return get_theme_palette("day")
        canonical = theme_context.get("palette")
        if not isinstance(canonical, dict):
            return get_theme_palette("night")
        red = canonical["accent"]
        muted = canonical["muted"]
        return {
            "background": (0, 0, 0),
            "header": (0, 0, 0),
            "ink": canonical["ink"],
            "muted": muted,
            "dim": muted,
            "rule": canonical["rule"],
            "red": red,
            "gold": tuple(
                round((accent * 3 + secondary) / 4)
                for accent, secondary in zip(red, muted)
            ),
            "cyan": tuple(
                round((accent + secondary) / 2)
                for accent, secondary in zip(red, muted)
            ),
            "green": tuple(
                round((accent + secondary * 3) / 4)
                for accent, secondary in zip(red, muted)
            ),
        }

    def _render_news_section_items(self, brief: dict[str, Any], payload: dict[str, Any], section: str) -> list[Any]:
        max_count = MAINLAND_NEWS_MAX if section == "mainland" else WORLD_NEWS_MAX
        existing = self._as_list(brief.get(section), max_count)
        # Only a brief from before the two sections splits its "top" list; an empty
        # section of a current brief must not borrow the other section's stories.
        if not existing and "mainland" not in brief and "world" not in brief:
            legacy_mainland, legacy_world = self._split_legacy_top_sections(brief.get("top"))
            existing = legacy_mainland if section == "mainland" else legacy_world

        target_count = self._section_display_limit(payload, section, len(existing))
        selected = existing[:target_count]
        if len(selected) < target_count:
            rss_items = [item for item in list(payload.get("items") or []) if isinstance(item, dict) and self._item_section(item) == section]
            selected = self._rss_news_cards(rss_items, target_count, selected)
        return selected[:target_count]

    def _section_display_limit(self, payload: dict[str, Any], section: str, existing_count: int) -> int:
        max_count = MAINLAND_NEWS_MAX if section == "mainland" else WORLD_NEWS_MAX
        if existing_count:
            return min(max_count, max(0, existing_count))
        rss_count = sum(
            1
            for item in list(payload.get("items") or [])
            if isinstance(item, dict) and self._item_section(item) == section
        )
        return min(max_count, max(0, rss_count))

    def _base_background(self, dimensions, bg, theme_mode="day") -> Image.Image:
        return Image.new("RGB", dimensions, bg)

    def _draw_title_wordmark(self, image: Image.Image, x, y, size, ink):
        source = self._load_title_wordmark()
        if source is None:
            return None

        try:
            target_w, target_h = [int(value) for value in size]
            resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
            art = ImageOps.contain(source.copy(), (target_w, target_h), method=resample)
            art = self._prepare_title_wordmark(art, ink)
            layer = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
            paste_x = int((target_w - art.width) / 2)
            paste_y = int((target_h - art.height) / 2)
            layer.alpha_composite(art, (paste_x, paste_y))
            image.paste(layer.convert("RGB"), (int(x), int(y)), layer.getchannel("A"))
            bbox = layer.getchannel("A").getbbox()
            if not bbox:
                return None
            return (int(x) + bbox[0], int(y) + bbox[1], int(x) + bbox[2], int(y) + bbox[3])
        except Exception as exc:
            logger.warning("Daily AI News title wordmark unavailable: %s", exc)
            return None

    @staticmethod
    def _prepare_title_wordmark(source: Image.Image, ink):
        wordmark = source.convert("RGBA")
        ink_rgb = tuple(int(value) for value in tuple(ink)[:3])
        if sum(ink_rgb) < 384:
            return wordmark

        pixels = wordmark.load()
        for y in range(wordmark.height):
            for x in range(wordmark.width):
                r, g, b, a = pixels[x, y]
                if not a:
                    continue
                is_red_accent = r > 120 and r > g * 1.25 and r > b * 1.25
                if not is_red_accent:
                    pixels[x, y] = ink_rgb + (a,)
        return wordmark

    @staticmethod
    @lru_cache(maxsize=1)
    def _load_title_wordmark():
        path = PLUGIN_DIR / TITLE_WORDMARK_IMAGE
        if not path.is_file():
            return None
        try:
            return Image.open(path).convert("RGBA")
        except Exception as exc:
            logger.warning("Could not load Daily AI News title wordmark %s: %s", path, exc)
            return None

    @lru_cache(maxsize=128)
    def _font(self, family: str, size: int, weight: str = "normal"):
        if str(family or "").strip().lower() == DEFAULT_FONT.lower():
            font = self._microsoft_yahei_font(size, weight)
            if font:
                return font

        seen = set()
        for candidate in (family, DEFAULT_FONT, "方正新楷近似", "FandolKai"):
            if not candidate or candidate in seen:
                continue
            seen.add(candidate)
            try:
                font = get_font(candidate, size, weight)
                if font:
                    return font
            except OSError:
                continue
            except Exception:
                continue
        return ImageFont.load_default()

    @staticmethod
    @lru_cache(maxsize=8)
    def _headline_font(size: int):
        """The serif banner face at ``size``; None when its file is missing."""
        if not HEADLINE_FONT.is_file():
            return None
        try:
            return load_font(HEADLINE_FONT, int(size))
        except OSError as exc:
            logger.warning("Daily AI News headline font unavailable: %s", exc)
            return None

    def _microsoft_yahei_font(self, size: int, weight: str = "normal"):
        return get_base_ui_font(
            int(size),
            bold=str(weight or "normal").lower() == "bold",
        )

    def _news_text(self, item) -> tuple[str, str]:
        if isinstance(item, dict):
            return str(item.get("title") or ""), str(item.get("why") or "")
        return str(item), ""

    def _is_chinese_title(self, text: str) -> bool:
        """A displayable RSS title: mostly Chinese, not an English one with a translated word."""
        cjk = len(re.findall(r"[\u3400-\u9fff]", text))
        latin = len(re.findall(r"[A-Za-z]", text))
        return cjk >= 2 and cjk * 2 >= latin

    def _has_cjk(self, text: str) -> bool:
        return bool(re.search(r"[\u3400-\u9fff]", text))

    def _tw(self, draw, text: str, font) -> int:
        return text_width(draw, text, font)
