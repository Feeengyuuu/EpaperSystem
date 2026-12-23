"""What NASA's picture shows, in Chinese: a title and one or two sentences, written by Claude from NASA's own
explanation. Asked once a picture and kept; without ANTHROPIC_API_KEY the page goes without."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import NamedTuple

from runtime.refresh_contracts import TaskCancelled, TaskDeadlineExceeded
from utils import claude_http
from utils.atomic_file import atomic_write_json
from utils.secret_redaction import redact_sensitive_text

logger = logging.getLogger(__name__)

SCHEMA = 1
EFFORT = "low"
TIMEOUT_SECONDS, LEAST_SECONDS = 40, 12
MAX_CACHE_BYTES = 16 * 1024
TITLE_MOST, SUMMARY_LEAST, SUMMARY_MOST = 40, 12, 110
CHINESE = re.compile(r"[\u4e00-\u9fff]")
SYSTEM = (
    "你为家里墙上的一块电子相框写 NASA 每日天文图的中文说明，读者不懂天文。只用给出的英文原文里的事实，不要补充。\n"
    "title：准确、自然的中文标题，不超过 20 个字；天体编号（如 NGC 1055）保留原文。\n"
    "summary：一到两句，共 45 到 75 个字。先说画面里看到的是什么，再说它最有意思的一点。"
    "用平常的词，不用比喻，不写“这张图片”“本图”，不提作者和链接。"
)
REPLY = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "summary": {"type": "string"}},
    "required": ["title", "summary"],
    "additionalProperties": False,
}


class PictureNotes(NamedTuple):
    title: str
    summary: str
    cached: bool = False


def _digest(record):
    return hashlib.sha256(f"{record.title_en}\n{record.explanation}".encode("utf-8")).hexdigest()


def _path(folder, record):
    return folder / f"notes-{record.date}-{_digest(record)[:20]}.json"


def _checked(reply, cached=False):
    """The reply as notes; ValueError for one the page cannot use."""
    if not isinstance(reply, dict):
        raise ValueError("notes are not an object")
    title, summary = (" ".join(str(reply.get(key) or "").split()) for key in ("title", "summary"))
    if not CHINESE.search(title) or len(title) > TITLE_MOST:
        raise ValueError("notes have no usable title")
    if not CHINESE.search(summary) or not SUMMARY_LEAST <= len(summary) <= SUMMARY_MOST:
        raise ValueError("notes have no usable summary")
    return PictureNotes(title, summary, cached)


def cached_notes(folder, record):
    """The notes kept for exactly this picture and explanation, or None."""
    try:
        path = _path(folder, record)
        if path.stat().st_size > MAX_CACHE_BYTES:
            return None
        kept = json.loads(path.read_text(encoding="utf-8"))
        return _checked(kept, True) if kept.get("schema") == SCHEMA and kept.get("source") == _digest(record) else None
    except (OSError, ValueError, AttributeError):
        return None


def picture_notes(folder, record, api_key, context=None, ask=claude_http.ask_json):
    """The notes on ``record``: kept ones, else Claude's; None when there is nothing to tell or to ask."""
    if kept := cached_notes(folder, record):
        return kept
    if not api_key or not str(record.explanation or "").strip():
        return None
    timeout = TIMEOUT_SECONDS
    if context is not None:
        context.raise_if_cancelled()
        timeout = min(timeout, context.remaining_seconds() - LEAST_SECONDS)
        if timeout < LEAST_SECONDS:
            return None
    try:
        reply = ask(api_key, system=SYSTEM, schema=REPLY, effort=EFFORT, timeout=timeout,
                    prompt=f"标题：{record.title_en}\n\n原文：{record.explanation[:6000]}")
        notes = _checked(json.loads(reply.text))
        atomic_write_json(_path(folder, record), {
            "schema": SCHEMA, "source": _digest(record), "title": notes.title, "summary": notes.summary, "model": reply.model})
    except (TaskCancelled, TaskDeadlineExceeded):
        raise
    except Exception as exc:  # an extra: the page keeps its titles without it
        logger.warning("APOD notes unavailable: %s", redact_sensitive_text(f"{type(exc).__name__}: {exc}")[:200])
        return None
    if context is not None:
        context.raise_if_cancelled()
    return notes
