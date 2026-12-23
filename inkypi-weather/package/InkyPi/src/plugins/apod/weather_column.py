"""The NASA page's right column: what space weather is doing, in words and pictures.

From the top: how disturbed Earth's field is now and how far south the aurora reaches; an alert when one is out;
the next 48 hours of Kp; solar wind, field, flares and radio; the nearest asteroid; tonight's planets. Drawn on
black with white words; colour is only in the drawings and the bars.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import lru_cache
import math
from pathlib import Path
import re
from typing import Mapping
from zoneinfo import ZoneInfo

from PIL import Image, ImageOps

from utils.content_fonts import content_font
from utils.local_wordmark import load_source_logo

PACIFIC = ZoneInfo("America/Los_Angeles")
ASSETS = Path(__file__).resolve().parent / "assets"
LEFT, RIGHT, TOP, BOTTOM = 516, 788, 12, 470
WHITE = (255, 255, 255)
GREEN, YELLOW, ORANGE, RED = (0, 230, 40), (255, 225, 0), (255, 140, 0), (235, 30, 30)
RULE = (110, 116, 122)
GAP_MIN, GAP_MAX = 8, 15
CHART_MIN, CHART_MAX = 70, 128
WEEKDAYS = "一二三四五六日"

# A Kp level: (the state's name, its drawing, its bar's colour, where NOAA says the aurora may be seen).
LEVELS = {
    0: ("地磁平静", "calm", GREEN, "极光只在北极圈附近"),
    3: ("小幅扰动", "calm", GREEN, "极光只在北极圈附近"),
    4: ("地磁活跃", "aurora", YELLOW, "极光最南到阿拉斯加、加拿大"),
    5: ("弱磁暴", "aurora", ORANGE, "极光最南到密歇根、缅因"),
    6: ("中等磁暴", "aurora", ORANGE, "极光最南到纽约、爱达荷"),
    7: ("强磁暴", "storm", RED, "极光最南到伊利诺伊、俄勒冈"),
    8: ("严重磁暴", "storm", RED, "极光最南到阿拉巴马、北加州"),
    9: ("极端磁暴", "storm", RED, "极光最南到佛罗里达、南得州"),
}
STORM_KP, BAY_KP = 5, 8
ALERT_KINDS = {"ALERT": "警报", "WARNING": "预警", "WATCH": "观察", "SUMMARY": "回顾"}
RADIO_LEVELS = ("正常", "R1 轻微中断", "R2 中等中断", "R3 强烈中断", "R4 严重中断", "R5 完全中断")
PLANET_ICONS = {"水星": "mercury", "金星": "venus", "火星": "mars", "木星": "jupiter", "土星": "saturn"}
# The asteroid strip reaches this many lunar distances, on a square-root scale.
STRIP_REACH = 10.0


def number(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def level_of(kp):
    """The whole Kp level a reading belongs to: NOAA counts 4.67 ("5-") as 5."""
    return max(0, min(9, round(kp)))


def level_facts(kp):
    level = level_of(kp)
    return LEVELS[max(key for key in LEVELS if key <= level)]


def local(value):
    """An ISO stamp or an aware moment as Bay Area time, else None."""
    try:
        moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(PACIFIC)


def day_word(moment, now):
    days = (moment.date() - now.date()).days
    return {0: "今天", 1: "明天"}.get(days, f"周{WEEKDAYS[moment.weekday()]}" if 0 < days < 7 else f"{moment.month}/{moment.day}")


def aurora_copy(kp):
    """(can the Bay see the aurora, how far south it reaches) at this Kp."""
    if level_of(kp) >= BAY_KP:
        return "湾区有机会看到极光", level_facts(kp)[3]
    return "湾区看不到极光", level_facts(kp)[3]


def headline_copy(headline):
    """NOAA's alert headline in Chinese; one of a kind not known here stays as NOAA wrote it."""
    text = " ".join(str(headline or "").split())
    expected = bool(re.search(r"expected|predicted", text, re.I))
    if found := re.search(r"K-index of (\d)", text, re.I):
        kp = int(found[1])
        return f"{'预计 Kp 将达' if expected else 'Kp 已达'} {kp}，{level_facts(kp)[0]}"
    if found := re.search(r"Category G(\d)", text, re.I):
        return f"预计有 G{found[1]} 级{level_facts(int(found[1]) + 4)[0]}"
    if re.search(r"sudden impulse", text, re.I):
        return "日冕物质即将冲击地球磁场" if expected else "日冕物质已冲击地球磁场"
    if re.search(r"type (ii|iv) radio", text, re.I):
        return "太阳射电爆发，可能抛出日冕物质"
    if re.search(r"radio burst", text, re.I):
        return "太阳射电爆发"
    if re.search(r"electron.*flux", text, re.I):
        return "高能电子偏多，卫星易受干扰"
    if re.search(r"proton", text, re.I):
        return "预计太阳质子流量超标" if expected else "太阳质子流量超标"
    if found := re.search(r"x-ray.*?exceeded ([MX]\d+)", text, re.I):
        return f"太阳爆发 {found[1].upper()} 级以上耀斑"
    return text


def alert_copy(weather, now):
    """(title, detail) of what NOAA or NASA has out; ("", "") when nothing is."""
    alert = weather.alert if isinstance(weather.alert, Mapping) else None
    if alert:
        kind = ALERT_KINDS.get(str(alert.get("kind") or "").upper(), "警报")
        until = local(alert.get("valid_until")) if alert.get("valid_until") else None
        detail = f"有效到{day_word(until, now)} {until:%H:%M}" if until and until > now else ""
        return f"{kind}：{headline_copy(alert.get('headline')) or alert.get('severity') or '详情未知'}", detail
    event = weather.donki_event if isinstance(weather.donki_event, Mapping) else None
    if event:
        arrival = local(event.get("predicted_arrival_utc")) if event.get("predicted_arrival_utc") else None
        if arrival:
            return "日冕物质正飞向地球", f"预计{day_word(arrival, now)} {arrival:%H:%M} 到达"
        if event.get("class_type"):
            return f"太阳爆发 {event['class_type']} 级耀斑", ""
        return f"NASA 记录到 {event.get('kind') or '太阳活动'}", ""
    return ("", "") if weather.alert_state == "confirmed_empty" else ("NOAA 告警暂时读不到", "")


def forecast_rows(weather):
    """The next 48 hours' (Bay Area start, Kp) by three hours."""
    envelope = getattr(weather.kp, "envelope", None)
    rows = envelope.payload.get("forecast_48h") if envelope is not None else None
    found = [(local(row.get("time_tag")), number(row.get("kp"))) for row in rows or () if isinstance(row, Mapping)]
    return [(start, kp) for start, kp in found if start is not None and kp is not None][:16]


def wind_copy(speed):
    if speed is None:
        return "—", "暂无读数"
    return f"{speed:.0f} km/s", "慢速" if speed < 400 else "正常" if speed < 500 else "偏快" if speed < 700 else "高速"


def field_copy(bz):
    """The field's north-south part: only a southward one lets the solar wind's energy in."""
    if bz is None:
        return "—", "暂无读数"
    words = "向北，较安稳" if bz >= 0 else "略微向南" if bz > -5 else "向南，易起扰动" if bz > -10 else "向南，易起磁暴"
    return f"{bz:+.0f} nT".replace("-", "−"), words


def flare_copy(weather):
    xray, chances = weather.xray or {}, weather.flare_probabilities or {}
    chance = next(iter(chances.get("x") or ()), None)
    if chance is None:
        chance = (weather.probabilities or {}).get("r3_r5")
    return (str(xray.get("peak_class") or xray.get("current_class") or "—"),
            f"大耀斑机会 {chance:.0f}%" if number(chance) is not None else "暂无预报")


def radio_copy(scales):
    radio, storm = number((scales or {}).get("r")), number((scales or {}).get("s"))
    value = RADIO_LEVELS[max(0, min(5, int(radio)))] if radio is not None else "—"
    return value, "暂无读数" if storm is None else f"辐射风暴 S{storm:.0f}" if storm else "太阳辐射正常"


def asteroid_copy(neo, now):
    """(name line, detail line) of the nearest asteroid on its way."""
    when = local(neo.get("when")) if neo.get("when") else None
    size = number(neo.get("size_m"))
    parts = [f"{neo['lunar']:.1f} 倍月球距离" if neo["lunar"] >= 0.1 else "不到 0.1 倍月球距离"]
    if when:
        parts.append(f"{day_word(when, now)} {when:%H:%M}")
    if size:
        parts.append(f"约 {size:.0f} 米" if size < 1000 else f"约 {size / 1000:.1f} 公里")
    return f"小行星 {neo.get('name') or ''}".strip(), "  ".join(parts)


def tonight_planets(sky):
    """(name, direction and hour) of tonight's planets, brightest first."""
    planets = []
    for planet in ((sky or {}).get("planets") or {}).get("planets") or []:
        when = local(planet.get("when")) if planet.get("when") else None
        if planet.get("name") in PLANET_ICONS and when:
            planets.append((planet["name"], f"{planet.get('direction') or ''} {when.hour}时".strip()))
    return planets[:3]


@lru_cache(maxsize=32)
def _picture(folder, name, side):
    with Image.open(ASSETS / folder / f"{name}.png") as source:
        art = source.convert("RGBA")
    return ImageOps.contain(art.crop(art.getchannel("A").getbbox()), (side, side), Image.Resampling.LANCZOS)


class WeatherColumn:
    """One drawing of the column for one reading."""

    def __init__(self, canvas, draw, weather, sky, rendered_at):
        self.canvas, self.draw, self.weather, self.sky = canvas, draw, weather, sky or {}
        self.now = local(rendered_at)

    def render(self):
        """Every section that has something to say, the room left over given to the chart and the gaps."""
        sections = [(66, self._now)]
        if any(self.alert):
            sections.append((34 if self.alert[1] else 28, self._alert))
        sections += [(None, self._forecast), (100, self._readings)]
        if self.neo:
            sections.append((58, self._asteroid))
        if self.planets:
            sections.append((32, self._planets))
        sections.append((12, self._source))
        fixed = sum(height for height, _draw in sections if height)
        room = BOTTOM - TOP - fixed
        chart = max(CHART_MIN, min(CHART_MAX, room - (len(sections) - 1) * 12))
        gap = max(GAP_MIN, (room - chart) / (len(sections) - 1))
        y = TOP
        for height, draw in sections:
            height = height or chart
            draw(round(y), height)
            y += height + gap

    @property
    def alert(self):
        return alert_copy(self.weather, self.now)

    @property
    def neo(self):
        objects = [neo for neo in (self.sky.get("neos") or {}).get("objects") or [] if number(neo.get("lunar")) is not None]
        return min(objects, key=lambda neo: neo["lunar"]) if objects else None

    @property
    def planets(self):
        return tonight_planets(self.sky)

    # Drawing --------------------------------------------------------------------------------------

    def _text(self, x, y, text, size, *, bold=False, anchor="la", width=None, least=10):
        """``text`` in white, smaller down to ``least`` and then cut short to fit ``width``; its width."""
        font = content_font(size, bold, profile="news")
        while width is not None and size > least and self.draw.textlength(text, font=font) > width:
            size -= 1
            font = content_font(size, bold, profile="news")
        if width is not None and self.draw.textlength(text, font=font) > width:
            while text and self.draw.textlength(text + "…", font=font) > width:
                text = text[:-1]
            text += "…"
        self.draw.text((x, y), text, font=font, fill=WHITE, anchor=anchor)
        return self.draw.textlength(text, font=font)

    def _paste(self, folder, name, x, middle, side):
        """The drawing centred in a ``side`` px wide place from ``x``, on ``middle``."""
        art = _picture(folder, name, side)
        self.canvas.paste(art, (round(x + (side - art.width) / 2), round(middle - art.height / 2)), art)

    # Sections -------------------------------------------------------------------------------------

    def _now(self, y, height):
        kp = number((self.weather.current_kp or {}).get("value"))
        words, art = level_facts(kp)[:2] if kp is not None else ("暂无读数", "calm")
        self._paste("art", art, LEFT, y + height / 2, 64)
        x = LEFT + 76
        self._text(x, y + 14, words, 26, bold=True, anchor="lm")
        if kp is not None:
            self._text(RIGHT, y + 14, f"Kp {kp:.0f}" if kp == int(kp) else f"Kp {kp:.1f}", 18, bold=True, anchor="rm")
            bay, reach = aurora_copy(kp)
            self._text(x, y + 40, bay, 13, bold=True, anchor="lm", width=RIGHT - x)
            self._text(x, y + 58, reach, 12, anchor="lm", width=RIGHT - x)

    def _alert(self, y, height):
        title, detail = self.alert
        self._paste("art", "warning", LEFT, y + height / 2, 28)
        x, middle = LEFT + 36, y + (9 if detail else height / 2)
        self._text(x, middle, title, 14, bold=True, anchor="lm", width=RIGHT - x)
        if detail:
            self._text(x, y + 27, detail, 12, anchor="lm", width=RIGHT - x)

    def _forecast(self, y, height):
        """A bar for every three hours, coloured by its level, with the storm line and each day's start."""
        rows = forecast_rows(self.weather)
        self._text(LEFT, y + 7, "未来 48 小时地磁", 13, bold=True, anchor="lm")
        if not rows:
            self._text((LEFT + RIGHT) / 2, y + height / 2 + 8, "预报暂时读不到", 13, anchor="mm")
            return
        peak = max(range(len(rows)), key=lambda index: rows[index][1])
        start, most = rows[peak]
        self._text(RIGHT, y + 7, f"最高 {most:.0f}  {day_word(start, self.now)}{start.hour}时", 12, anchor="rm")
        top, base = y + 22, y + height - 15
        bars = RIGHT - 28
        room, pitch = base - top, (bars - LEFT) / len(rows)
        high = max(6.0, most + 0.5)
        storm = round(base - room * STORM_KP / high)
        for x in range(LEFT, bars, 6):
            self.draw.line((x, storm, x + 2, storm), fill=WHITE)
        self._text(RIGHT, storm, "磁暴", 12, anchor="rm")
        self.draw.line((LEFT, base, bars, base), fill=WHITE)
        for index, (moment, kp) in enumerate(rows):
            left = LEFT + index * pitch
            self.draw.rectangle((round(left + 2), round(base - max(3, room * kp / high)), round(left + pitch - 2), base - 1),
                                fill=level_facts(kp)[2])
        ends = LEFT
        for index, (moment, _kp) in enumerate(rows):
            if index and moment.date() == rows[index - 1][0].date():
                continue
            x = LEFT + index * pitch
            label = day_word(moment, self.now)
            if x < ends or x + 26 > RIGHT:
                continue
            if index:
                self.draw.line((round(x), base, round(x), base + 12), fill=WHITE)
            ends = x + 8 + self._text(x + (4 if index else 0), base + 8, label, 12, anchor="lm")

    def _readings(self, y, height):
        weather, middle = self.weather, (LEFT + RIGHT) // 2
        cells = (("wind", "太阳风", *wind_copy(number((weather.solar_wind or {}).get("speed_km_s")))),
                 ("field", "行星际磁场", *field_copy(number((weather.magnetic_field or {}).get("bz_nt")))),
                 ("flare", "最强耀斑", *flare_copy(weather)),
                 ("radio", "短波通信", *radio_copy(weather.current_scales)))
        for index, (art, label, value, note) in enumerate(cells):
            left, top = (LEFT, middle + 4)[index % 2], y + (index // 2) * (height - 46)
            self._paste("art", art, left, top + 23, 34)
            x, width = left + 42, (middle if index % 2 == 0 else RIGHT) - left - 42
            self._text(x, top + 5, label, 12, anchor="lm", width=width)
            self._text(x, top + 21, value, 16, bold=True, anchor="lm", width=width)
            self._text(x, top + 39, note, 12, anchor="lm", width=width)

    def _asteroid(self, y, height):
        """The nearest asteroid's words, over a strip from Earth with the Moon at one lunar distance."""
        name, detail = asteroid_copy(self.neo, self.now)
        self._paste("art", "asteroid", LEFT, y + 17, 34)
        self._text(LEFT + 42, y + 8, name, 14, bold=True, anchor="lm", width=RIGHT - LEFT - 42)
        self._text(LEFT + 42, y + 26, detail, 12, anchor="lm", width=RIGHT - LEFT - 42)
        line, start, end = y + height - 9, LEFT + 20, RIGHT - 8
        self.draw.line((start, line, end, line), fill=RULE)

        def place(lunar):
            return start + (end - start) * math.sqrt(max(0.0, min(STRIP_REACH, lunar)) / STRIP_REACH)

        self._paste("sky_icons", "earth", LEFT, line, 18)
        moon, rock = place(1.0), max(LEFT + 26, place(self.neo["lunar"]))
        self._paste("sky_icons", "moon", moon - 6, line, 12)
        self._paste("sky_icons", "asteroid_near", rock - 8, line, 16)

    def _planets(self, y, height):
        """Tonight's planets, each with where and when it stands highest."""
        middle = y + height / 2
        self._paste("art", "telescope", LEFT, middle, 30)
        x, pitch = LEFT + 40, (RIGHT - LEFT - 40) / len(self.planets)
        for index, (name, place) in enumerate(self.planets):
            left = x + index * pitch
            self._paste("sky_icons", PLANET_ICONS[name], left, middle, 20)
            self._text(left + 25, middle - 8, name, 13, bold=True, anchor="lm")
            self._text(left + 25, middle + 8, place, 12, anchor="lm", width=pitch - 27)

    def _source(self, y, height):
        """Where the readings come from, and since when the oldest of them stands."""
        observed = local(self.weather.oldest_core_observed_at_utc)
        text = f"NOAA 观测于{day_word(observed, self.now)} {observed:%H:%M}" if observed else "NOAA 数据暂时读不到"
        if observed and observed.date() == (self.now - timedelta(days=1)).date():
            text = f"NOAA 观测于昨天 {observed:%H:%M}"
        self._text(LEFT, y + height / 2, text, 11, anchor="lm")
        if self.neo or self.planets:
            logo = load_source_logo(ASSETS / "logos" / "jpl.png", height, WHITE)
            if logo is not None:
                self.canvas.paste(logo, (RIGHT - logo.width, y), logo)
