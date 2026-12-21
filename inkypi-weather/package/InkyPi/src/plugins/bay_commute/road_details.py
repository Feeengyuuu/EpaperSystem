"""Short labels for the Caltrans closure list, independent of camera coverage."""

import math

from .render import FACILITIES, KINDS
from .sources import PACIFIC


WORK = {
    "AC Paving/Overlay": "路面铺设", "Bridge Inspection": "桥梁检查", "Bridge Joint Repair": "桥梁接缝维修",
    "Bridge Repair": "桥梁维修", "Drainage Work": "排水施工", "Electrical Work": "电气施工",
    "Emergency Work": "紧急抢修", "Flooding": "道路积水", "Highway Construction": "公路施工",
    "Horizontal Boring": "水平钻孔", "Maintenance Operation": "道路养护", "Sweeping Operation": "道路清扫",
    "Tree Work": "树木养护", "Utility Work": "管线施工",
}
FACILITY = {**FACILITIES, "Toll Bridge": "收费桥", "Ferry": "渡轮", "Surface Street": "地面道路"}


def work_label(row):
    work = str(row.get("work") or "").strip()
    return WORK.get(work, work) or FACILITY.get(row.get("facility"), "道路管制")


def restriction(row):
    kind, facility = row.get("kind"), row.get("facility")
    if kind == "Full" and facility in FACILITY:
        return FACILITY[facility] + ("停航" if facility == "Ferry" else "全封闭")
    if kind == "Lane" and facility in {"On Ramp", "Off Ramp", "Connector"}:
        return FACILITY[facility] + "封道"
    return KINDS.get(kind, kind or "道路管制")


def location(row):
    """Use the cross street for ramps. Avoid repeating the shield or city above."""
    begin, end = (str(row.get(k) or "").strip() for k in ("begin", "end_location"))
    if row.get("facility") == "Off Ramp":
        begin, end = end, begin
    route = str(row.get("route") or "")
    title = row.get("place") or row.get("begin") or ""
    omit = {"", str(title).casefold(), route.casefold(), "route " + route.split("-")[-1]}
    landmarks = [s for s in (begin, end) if s.casefold() not in omit]
    if landmarks:
        if row.get("facility") in {"On Ramp", "Off Ramp"}:
            return landmarks[0]
        return " – ".join(dict.fromkeys(landmarks))
    destination = str(row.get("end_place") or "").strip()
    if destination.casefold() not in omit:
        return destination
    return FACILITY.get(row.get("facility"), "") or work_label(row)


def local_date(stamp, now):
    local = stamp.astimezone(PACIFIC)
    offset = (local.date() - now.astimezone(PACIFIC).date()).days
    return {-1: "昨天", 0: "今天", 1: "明天"}.get(offset, local.strftime("%m/%d"))


def time_to_change(state, start, end, now):
    """Time until a scheduled boundary, never a promise to reopen or a progress estimate."""
    if state == "unverified":
        return None
    target = start if state == "planned" else end
    if not target or target.timestamp() <= now.timestamp():
        return None
    minutes = math.ceil((target.timestamp() - now.timestamp()) / 60)
    hours, minutes = divmod(minutes, 60)
    days, remainder = divmod(hours, 24)
    if days:
        value = ("约" if minutes else "") + (f"{days}天{remainder}小时" if remainder else f"{days}天")
    elif hours:
        value = f"{hours}小时{minutes:02d}分" if minutes else f"{hours}小时"
    else:
        value = f"{minutes}分钟"
    return ("距计划开始" if state == "planned" else "距计划结束"), value
