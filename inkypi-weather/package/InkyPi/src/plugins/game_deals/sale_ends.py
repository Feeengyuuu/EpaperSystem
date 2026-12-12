"""When each offer's Steam discount ends, and whether Steam is giving the game away to keep.

Steam's keyless batch lookup (the one that names the offers in Chinese) also carries each app's
running discount: ``best_purchase_option.active_discounts[].discount_end_date`` and, for a
giveaway, ``is_free_temporarily`` with ``best_purchase_option.free_to_keep_ends`` (Unix seconds).
One small request per offer refresh; a failed one only leaves the offers without their end.
"""

from __future__ import annotations

import json

from .names import ITEMS_URL, MAX_RESPONSE_BYTES


# 2020-01-01 through 2100-01-01: anything else is not a sale's end.
_EARLIEST, _LATEST = 1577836800, 4102444800


def end_time(value):
    """A sale's end as Unix seconds, or 0."""
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return number if _EARLIEST <= number <= _LATEST and not isinstance(value, bool) else 0


def current_offers(deals, now):
    """A price with a known end is valid only before it, even on a fresh snapshot."""
    stamp = now.timestamp()
    return tuple(deal for deal in deals
                 if not (end := end_time(deal.get("sale_ends"))) or end > stamp)


def sale_window(row):
    """The end fields of an offer (a cached one, or from ``sale_ends``), validated."""
    return {"sale_ends": end_time(row.get("sale_ends")), "free_to_keep": row.get("free_to_keep") is True}


def _item_window(item):
    option = item.get("best_purchase_option") if isinstance(item.get("best_purchase_option"), dict) else {}
    free = item.get("is_free_temporarily") is True or option.get("is_free_to_keep") is True
    if free:
        return {"sale_ends": end_time(option.get("free_to_keep_ends")), "free_to_keep": True}
    discounts = option.get("active_discounts") if isinstance(option.get("active_discounts"), list) else []
    ends = [end for end in (end_time(discount.get("discount_end_date")) for discount in discounts
                            if isinstance(discount, dict)) if end]
    return {"sale_ends": min(ends) if ends else 0, "free_to_keep": False}


def sale_ends(http, app_ids, *, context=None, user_agent):
    """{app id: {"sale_ends", "free_to_keep"}} for the offers' Steam apps, from one request."""
    wanted = [app_id for app_id in dict.fromkeys(map(str, app_ids))
              if app_id.isdecimal() and 0 < len(app_id) <= 12][:25]
    if not wanted:
        return {}
    query = {"ids": [{"appid": int(app_id)} for app_id in wanted],
             "context": {"language": "english", "country_code": "US"}, "data_request": {}}
    result = http.request_json(
        "GET", ITEMS_URL, params={"input_json": json.dumps(query, separators=(",", ":"))},
        context=context, timeout=8, max_bytes=MAX_RESPONSE_BYTES,
        headers={"User-Agent": user_agent}, allow_redirects=False,
    )
    items = (result.data or {}).get("response", {}).get("store_items") if isinstance(result.data, dict) else None
    if not isinstance(items, list):
        raise ValueError("unexpected Steam store items response")
    found = {}
    for item in items:
        if not isinstance(item, dict) or item.get("success") != 1:
            continue
        app_id = str(item.get("appid") or "")
        if app_id in wanted:
            found[app_id] = _item_window(item)
    return found
