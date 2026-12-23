"""The Bambu Monitor page: the printer's camera edge to edge at the top left, the filaments under
it, and one column that answers what the printer is doing, until when, and whether it needs anyone.

A print under way shows its percentage and the time left, and runs along the foot of the picture
like a video's progress bar. A printer at rest shows its state instead, any fault in Bambu Lab's own
words, the last job and only the readings that still mean something. Everything here is drawn from
the status dictionary; nothing is fetched.
"""

import colorsys
import json
import logging
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from utils.content_fonts import content_font
from utils.image_utils import text_width
from utils.theme_utils import contrast_ratio

logger = logging.getLogger(__name__)

HERE = Path(__file__).resolve().parent
LOGO = HERE / "bambulab_logo.png"
ICONS = HERE / "icons"
ERROR_TEXTS = HERE / "error_texts.json"

WHITE = (255, 255, 255)
DAY = {
    "paper": WHITE,
    "ink": (0, 0, 0),
    "rule": (120, 126, 132),
    "track": (222, 225, 229),
    "green": (0, 150, 64),
    "orange": (214, 104, 0),
    "red": (200, 30, 50),
}
NIGHT = {
    "paper": (9, 18, 22),
    "ink": (238, 244, 240),
    "rule": (69, 91, 84),
    "track": (44, 60, 64),
    "green": (52, 211, 122),
    "orange": (255, 168, 66),
    "red": (255, 104, 112),
}

PICTURE = (0, 0, 540, 338)
# The camera looks down at the plate; what matters is at the top of a frame taller than the box.
PICTURE_CENTERING = (0.5, 0.0)
SCRIM_HEIGHT = 76
BAR_HEIGHT = 8
BAR_KNOB = 9
COLUMN = (562, 780)
LOGO_SIZE = (112, 32)
HEADLINE_TOP = 78
READINGS_BOTTOM = 468
READING_PITCH = 34
SLOTS = 4
SPOOL_RADIUS = 31
SPOOL_BAND = 11
SUPERSAMPLE = 4
# Above this a nozzle or bed that is no longer heated is still worth a warning.
WARM_C = 45

STATES = {
    "IDLE": ("空闲", "ink", "可以开始新的打印"),
    "PRINTING": ("打印中", "green", ""),
    "PREPARE": ("准备中", "green", "马上开始打印"),
    "SLICING": ("切片中", "green", "正在准备打印文件"),
    "PAUSED": ("已暂停", "orange", ""),
    "DONE": ("打印完成", "green", "可以取件了"),
    "ERROR": ("打印失败", "red", "打印中途停止"),
    "CANCELLED": ("已取消", "ink", "可以开始新的打印"),
    "OFFLINE": ("已关机", "ink", ""),
    "UNREACHABLE": ("连接失败", "red", "读不到打印机的状态"),
    "CONFIG": ("待设置", "orange", "请在网页里填好打印机信息"),
}
UNKNOWN_STATE = ("状态未知", "ink", "打印机没有说明状态")
STATE_ALIASES = {"RUNNING": "PRINTING", "FINISH": "DONE", "FINISHED": "DONE", "FAILED": "ERROR", "PAUSE": "PAUSED"}
# The states with a percentage worth showing. While it prepares, the printer still reports the
# last job's progress.
PROGRESS_STATES = frozenset({"PRINTING", "PAUSED"})
# Codes that only say the job was cancelled: a wish, not a fault.
CANCEL_CODES = frozenset({"0300-400C", "0500-400E"})
SPEEDS = {"1": "静音", "2": "标准", "3": "运动", "4": "狂暴"}
WEEKDAYS = "一二三四五六日"


def font(size, bold=True):
    return content_font(int(size), bold=bold, profile="instrument" if size >= 20 else "news")


@lru_cache(maxsize=1)
def _error_texts():
    try:
        return json.loads(ERROR_TEXTS.read_text(encoding="utf-8"))["texts"]
    except (OSError, ValueError, KeyError) as exc:
        logger.warning("Bambu error texts unavailable: %s", exc)
        return {}


@lru_cache(maxsize=24)
def _icon(name, size, colour):
    with Image.open(ICONS / f"{name}.png") as source:
        mask = source.getchannel("A").resize((size, size), Image.Resampling.LANCZOS)
    icon = Image.new("RGBA", (size, size), (*colour, 0))
    icon.putalpha(mask)
    return icon


@lru_cache(maxsize=2)
def _logo(ink):
    """Bambu Lab's own logo; its black takes the page's ink."""
    with Image.open(LOGO) as source:
        art = source.convert("RGBA")
    art = ImageOps.contain(art.crop(art.getchannel("A").getbbox()), LOGO_SIZE, Image.Resampling.LANCZOS)
    logo = Image.new("RGBA", art.size, (*ink, 0))
    logo.putalpha(art.getchannel("A"))
    return logo


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def error_code(error):
    """A printer error as Bambu Studio writes it (0500-400B); small internal codes stay unnamed."""
    text = str(error if error is not None else "").strip()
    if text.isdigit():
        code = int(text)
        return f"{code >> 16:04X}-{code & 0xFFFF:04X}" if code > 0xFFFF else ""
    return text


def error_text(code):
    """Bambu Lab's own words for ``code``, "" when its table does not list it."""
    return _error_texts().get(code.replace("-", ""), "")


def state_key(status):
    state = str(status.get("state") or "UNKNOWN").upper()
    state = STATE_ALIASES.get(state, state)
    if state in {"ERROR", "IDLE"} and error_code(status.get("error")) in CANCEL_CODES:
        return "CANCELLED"
    return state


def slot_label(tray_id):
    """Bambu Studio's slot name: AMS unit letter and 1-based tray, e.g. 0-1 -> A2."""
    unit, _, tray = str(tray_id or "").partition("-")
    if unit.isdigit() and tray.isdigit() and int(unit) < 26:
        return f"{chr(65 + int(unit))}{int(tray) + 1}"
    return str(tray_id or "?")


def visible_trays(trays):
    """At most one AMS unit's worth of trays, the one holding the tray in use."""
    trays = [tray for tray in trays if isinstance(tray, dict)]
    active = next((index for index, tray in enumerate(trays) if tray.get("active")), 0)
    start = (active // SLOTS) * SLOTS
    return trays[start:start + SLOTS]


def filament_colour(value):
    """The filament's own colour from the printer's RRGGBBAA, None when it reports none."""
    raw = str(value or "").strip().lstrip("#")
    try:
        return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)) if len(raw) >= 6 else None
    except ValueError:
        return None


def colour_name(rgb):
    hue, saturation, value = colorsys.rgb_to_hsv(*(channel / 255 for channel in rgb))
    if value < 0.18:
        return "黑色"
    if saturation < 0.14:
        return "白色" if value > 0.84 else "灰色" if value > 0.25 else "黑色"
    degrees = hue * 360
    if 12 <= degrees < 45 and value < 0.65:
        return "棕色"
    if (degrees < 15 or degrees >= 345) and saturation < 0.7 and value > 0.85:
        return "粉色"
    for limit, name in ((15, "红色"), (42, "橙色"), (68, "黄色"), (165, "绿色"), (195, "青色"), (255, "蓝色"),
                        (290, "紫色"), (345, "粉色")):
        if degrees < limit:
            return name
    return "红色"


def duration_text(minutes):
    value = number(minutes)
    if value is None or value < 0:
        return ""
    hours, rest = divmod(int(value), 60)
    if not hours:
        return f"{rest}分钟"
    return f"{hours}小时{rest}分" if rest else f"{hours}小时"


def finish_text(status):
    """When the print will be done, naming tomorrow (or later) as such."""
    minutes = number(status.get("remaining_minutes"))
    clock = status.get("finish_at")
    if not clock or not minutes or minutes <= 0:
        return ""
    try:
        read = datetime.strptime(str(status.get("updated_at")), "%Y-%m-%d %H:%M")
    except ValueError:
        return f"{clock} 打完"
    days = ((read + timedelta(minutes=int(minutes))).date() - read.date()).days
    day = {0: "", 1: "明天 "}.get(days, f"{days} 天后 ")
    return f"{day}{clock} 打完"


def layer_text(status):
    layer, total = number(status.get("layer")), number(status.get("total_layers"))
    return f"第 {layer:.0f} / {total:.0f} 层" if layer and total and layer > 0 and total > 0 else ""


def progress_of(status):
    return int(max(0, min(100, number(status.get("progress")) or 0)))


class StatusPage:
    """One drawing of the page for one status."""

    def __init__(self, status, dimensions, colours, picture=None):
        self.status, self.colours, self.picture = status, colours, picture
        self.ink, self.paper = colours["ink"], colours["paper"]
        self.image = Image.new("RGB", dimensions, self.paper)
        self.draw = ImageDraw.Draw(self.image)
        self.state = state_key(status)
        self.word, tone, self.note = STATES.get(self.state, UNKNOWN_STATE)
        self.tone = colours[tone]

    def render(self):
        self._picture()
        self._filaments()
        self._head()
        if self.state in PROGRESS_STATES:
            self._printing_column()
        else:
            self._resting_column()
        return self.image

    # Text -----------------------------------------------------------------------------------------

    def _width(self, text, face):
        return text_width(self.draw, text, face)

    def _text(self, xy, text, size, fill=None, anchor="la", width=None, least=11):
        """``text`` at ``size``, smaller down to ``least`` and then cut short to fit ``width``."""
        text, face = str(text), font(size)
        if width is not None:
            while size > least and self._width(text, face) > width:
                size -= 1
                face = font(size)
            text = self._shorten(text, face, width)
        self.draw.text(xy, text, font=face, fill=fill or self.ink, anchor=anchor)
        return self._width(text, face)

    def _shorten(self, text, face, width):
        if self._width(text, face) <= width:
            return text
        while text and self._width(text.rstrip() + "…", face) > width:
            text = text[:-1]
        return text.rstrip() + "…"

    def _wrap(self, text, size, width, lines):
        """Lines of ``text``: Latin breaks between words, Chinese anywhere but before a closing mark."""
        face, rest, wrapped = font(size), " ".join(str(text).replace("_", " ").split()), []
        while rest and len(wrapped) < lines - 1 and self._width(rest, face) > width:
            cut = len(rest)
            while cut > 1 and self._width(rest[:cut].rstrip(), face) > width:
                cut -= 1
            at = cut
            while at > 1 and (rest[at] in "，。；：、！？）》”" or
                              (rest[at - 1].isascii() and rest[at].isascii()
                               and not rest[at - 1].isspace() and not rest[at].isspace())):
                at -= 1
            cut = at if at > 1 else cut
            wrapped.append(rest[:cut].rstrip())
            rest = rest[cut:].lstrip()
        return [*wrapped, self._shorten(rest, face, width)] if rest else wrapped

    def _paragraph(self, x, y, text, size, width, lines, leading=5):
        """Wrapped text from ``y``; returns the y below it."""
        for line in self._wrap(text, size, width, lines):
            self.draw.text((x, y), line, font=font(size), fill=self.ink)
            y += size + leading
        return y

    def _paste_icon(self, name, x, middle, size, colour=None):
        icon = _icon(name, size, tuple(colour or self.ink))
        self.image.paste(icon, (round(x), round(middle - size / 2)), icon)

    def _rule(self, y):
        self.draw.line((*(COLUMN[0], y), *(COLUMN[1], y)), fill=self.colours["rule"], width=1)

    # Picture --------------------------------------------------------------------------------------

    def _picture(self):
        left, top, right, bottom = PICTURE
        size = (right - left, bottom - top)
        progress = self.state in PROGRESS_STATES
        if self.picture is None:
            self.draw.rectangle((left, top, right - 1, bottom - 1), fill=self.colours["track"])
            middle = ((left + right) // 2, (top + bottom) // 2)
            self._paste_icon("no_camera", middle[0] - 32, middle[1] - 22, 64)
            self._text((middle[0], middle[1] + 34), "没有摄像头画面", 18, anchor="mm")
            if progress:
                self._progress_bar(bottom, on_picture=False)
            return
        frame = ImageOps.fit(self.picture.convert("RGB"), size, Image.Resampling.LANCZOS, centering=PICTURE_CENTERING)
        if self.state == "OFFLINE":
            # Grey: the last picture of a printer that is off now.
            frame = ImageOps.grayscale(frame).convert("RGB")
        shade = Image.new("L", (1, size[1]), 0)
        for offset in range(SCRIM_HEIGHT):
            shade.putpixel((0, size[1] - SCRIM_HEIGHT + offset), round(190 * (offset / SCRIM_HEIGHT) ** 0.8))
        frame.paste((0, 0, 0), (0, 0, *size), shade.resize(size))
        self.image.paste(frame, (left, top))
        base = bottom - (BAR_HEIGHT + 22 if progress else 20)
        layers = layer_text(self.status) if progress else ""
        layers_w = self._text((right - 18, base), layers, 16, WHITE, "rm") if layers else 0
        caption, old = self._caption()
        self._text((18, base), caption, 16, NIGHT["orange"] if old else WHITE, "lm", right - 54 - layers_w)
        if progress:
            self._progress_bar(bottom, on_picture=True)

    def _caption(self):
        """When the picture was taken; and whether it, or the reading beside it, is an old one."""
        taken = self.status.get("camera_updated_at")
        if self.status.get("warning"):
            read = str(self.status.get("updated_at") or "").rpartition(" ")[2]
            return f"连不上打印机，这是 {read} 的状态", True
        if not taken:
            return "", False
        named = " ".join(str(self.status.get(key) or "") for key in ("machine_name", "machine_model")).strip()
        old = bool(self.status.get("camera_stale")) and self.state != "OFFLINE"
        kind = "关机前的画面" if self.state == "OFFLINE" else "旧画面" if old else "实拍"
        return f"{kind} {taken}" + (f" · {named}" if named else ""), old

    def _progress_bar(self, bottom, on_picture):
        """The print's progress along the foot of the picture, like the bar under a video."""
        left, _top, right, _bottom = PICTURE
        top = bottom - BAR_HEIGHT
        self.draw.rectangle((left, top, right - 1, bottom - 1), fill=(120, 126, 132) if on_picture else self.colours["rule"])
        x = left + round((right - left) * progress_of(self.status) / 100)
        if x > left:
            self.draw.rectangle((left, top, x - 1, bottom - 1), fill=self.tone)
        knob = max(left + BAR_KNOB + 2, min(right - BAR_KNOB - 3, x))
        middle = top + BAR_HEIGHT // 2
        self._disc(knob, middle, BAR_KNOB, WHITE)
        self._disc(knob, middle, BAR_KNOB - 4, self.tone)

    def _disc(self, cx, cy, radius, fill):
        size = 2 * radius + 1
        mask = Image.new("L", (size * SUPERSAMPLE,) * 2, 0)
        ImageDraw.Draw(mask).ellipse((0, 0, size * SUPERSAMPLE - 1, size * SUPERSAMPLE - 1), fill=255)
        self.image.paste(tuple(fill), (cx - radius, cy - radius), mask.resize((size, size), Image.Resampling.LANCZOS))

    # Filaments ------------------------------------------------------------------------------------

    def _filaments(self):
        left, right, middle = 18, PICTURE[2] - 10, (PICTURE[3] + self.image.height) // 2
        trays = visible_trays(self.status.get("ams") or [])
        if not trays:
            self._text(((left + right) // 2, middle), "没有读到料盘", 16, anchor="mm")
            return
        pitch = (right - left) // SLOTS
        for index, tray in enumerate(trays):
            self._filament(left + index * pitch, middle, pitch, tray)

    def _filament(self, x, middle, pitch, tray):
        colour = filament_colour(tray.get("color"))
        kind = str(tray.get("type") or "FIL").upper()
        kind = "" if kind == "FIL" else kind
        remain = number(tray.get("remain"))
        remain = min(100.0, remain) if remain is not None and remain >= 0 else None
        active = bool(tray.get("active"))
        cx = x + SPOOL_RADIUS
        self._spool(cx, middle, colour, 100 if remain is None else remain)
        if active:
            self._disc(cx, middle, SPOOL_RADIUS - SPOOL_BAND - 3, self.ink)
        self._text((cx, middle), slot_label(tray.get("id")), 15, self.paper if active else None, "mm")
        text_x = cx + SPOOL_RADIUS + 9
        room = x + pitch - 5 - text_x
        if not colour and not kind:
            self._text((text_x, middle), "空", 17, anchor="lm")
            return
        lines = [(kind or "耗材", 17, None), (colour_name(colour) if colour else "颜色未知", 14, None)]
        if active:
            lines.append(("使用中", 14, self.colours["green"]))
        elif remain is not None:
            lines.append((f"剩 {remain:.0f}%", 14, None))
        y = middle - (len(lines) - 1) * 10.5
        for text, size, fill in lines:
            self._text((text_x, y), text, size, fill, "lm", room)
            y += 21

    def _spool(self, cx, cy, colour, remain):
        """A spool from its side: its winding is as long as the filament left on it."""
        scale, radius = SUPERSAMPLE, SPOOL_RADIUS
        size = 2 * radius + 2
        art = Image.new("RGB", (size * scale,) * 2, self.paper)
        draw = ImageDraw.Draw(art)
        centre = size * scale / 2

        def box(r):
            return (centre - r * scale, centre - r * scale, centre + r * scale, centre + r * scale)

        draw.ellipse(box(radius), fill=self.colours["track"] if colour else self.paper)
        if colour:
            draw.pieslice(box(radius), -90, -90 + 360 * remain / 100, fill=colour)
        # A filament close to the page's own tone still needs an edge.
        edge = self.ink if colour and contrast_ratio(colour, self.paper) < 1.6 else colour or self.colours["rule"]
        draw.ellipse(box(radius), outline=edge, width=scale if colour else 2 * scale)
        draw.ellipse(box(radius - SPOOL_BAND), fill=self.paper, outline=edge, width=scale)
        self.image.paste(art.resize((size, size), Image.Resampling.LANCZOS), (cx - size // 2, cy - size // 2))

    # Column ---------------------------------------------------------------------------------------

    def _head(self):
        x0, x1 = COLUMN
        logo = _logo(tuple(self.ink))
        self.image.paste(logo, (x0, 18), logo)
        date, _, clock = str(self.status.get("updated_at") or "").rpartition(" ")
        self._text((x1, 14), clock or "--:--", 22, anchor="ra")
        try:
            day = datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            return
        self._text((x1, 40), f"{day.month}月{day.day}日 周{WEEKDAYS[day.weekday()]}", 12, anchor="ra")

    def _printing_column(self):
        x0, x1 = COLUMN
        width = x1 - x0
        y = HEADLINE_TOP
        word_w = self._text((x0, y + 12), self.word, 22, self.tone, "lm")
        stage = str(self.status.get("stage") or "")
        if stage and stage != "正在打印" and not stage.lstrip("-").isdigit():
            self._text((x1, y + 13), stage, 14, anchor="rm", width=width - word_w - 10)
        self._text((x0 - 4, y + 102), f"{progress_of(self.status)}%", 84, anchor="ls", width=width + 6, least=40)
        left = duration_text(self.status.get("remaining_minutes"))
        nearly = progress_of(self.status) == 100 or left == "0分钟"
        self._text((x0, y + 118), "马上打完" if nearly else f"还剩 {left}" if left else "剩余时间未知", 22, width=width)
        self._text((x0, y + 148), finish_text(self.status), 16, width=width)
        y += 180
        code = self._fault()
        if code:
            # What to do about a fault matters more than the fan and the speed.
            self._fault_lines(y, code, 4)
            self._readings(("nozzle", "bed"))
        else:
            self._paragraph(x0, y, self.status.get("file") or "没有任务名称", 16, width, 2)
            self._readings(("nozzle", "bed", "fan", "speed"))

    def _resting_column(self):
        x0, x1 = COLUMN
        width = x1 - x0
        y = HEADLINE_TOP
        self._text((x0 - 2, y), self.word, 50, self.tone, width=width, least=30)
        y += 68
        if self.status.get("message"):
            y = self._paragraph(x0, y, self.note, 15, width, 2) + 10
            self._paragraph(x0, y, self.status["message"], 15, width, 6)
            return
        code = self._fault()
        if code and self.state == "IDLE":
            y = self._fault_lines(y + 4, code, 5)
        else:
            y = self._paragraph(x0, y, self._resting_note(), 16, width, 2)
            if code:
                y = self._fault_lines(y + 12, code, 4)
        if self.status.get("file"):
            y += 14
            self._rule(y)
            self._text((x0, y + 13), "上次打印" if self.state in {"IDLE", "OFFLINE"} else "打印任务", 13)
            self._text((x1, y + 13), self._last_result(), 13, anchor="ra")
            self._paragraph(x0, y + 34, self.status["file"], 16, width, 2)
        # The temperatures of a printer that is off are the last ones it sent, not its own now.
        if self.state != "OFFLINE":
            self._readings(("nozzle", "bed"))

    def _resting_note(self):
        since = number(self.status.get("offline_since"))
        if self.state == "OFFLINE" and since:
            moment = datetime.fromtimestamp(since)
            today = moment.date() == datetime.now().date()
            return moment.strftime("从 %H:%M 起" if today else f"从 {moment.month}月{moment.day}日 %H:%M 起")
        if self.state == "PREPARE" and not str(self.status.get("stage") or "").lstrip("-").isdigit():
            return self.status.get("stage") or self.note
        return self.note

    def _last_result(self):
        """How far the last job got; nothing where the printer has already forgotten."""
        progress = progress_of(self.status)
        if self.state in {"DONE", "PREPARE", "SLICING"} or not progress:
            return ""
        return "已打完" if progress == 100 else f"停在 {progress}%"

    def _fault(self):
        code = error_code(self.status.get("error"))
        return "" if self.state in {"CANCELLED", "OFFLINE"} else code

    def _fault_lines(self, y, code, lines):
        """The fault in Bambu Lab's words under its code, which finds it on their help pages."""
        x0, x1 = COLUMN
        text = error_text(code)
        named = code.replace("-", "").isalnum() and len(code) == 9
        red = self.colours["red"]
        self._paste_icon("alert", x0, y + 9, 20, red)
        self._text((x0 + 26, y + 9), f"故障 {code}" if named else "故障", 16, red, "lm", x1 - x0 - 26)
        return self._paragraph(x0, y + 26, text or ("请在 Bambu Handy 里查看" if named else code), 15, x1 - x0, lines)

    def _readings(self, names):
        """Icon, name and value rows ending at the column's foot, the rule above them."""
        x0, x1 = COLUMN
        top = READINGS_BOTTOM - READING_PITCH * len(names)
        self._rule(top - 6)
        for index, name in enumerate(names):
            middle = top + READING_PITCH * index + READING_PITCH // 2
            label, value, extra, colour = getattr(self, f"_{name}_reading")()
            self._paste_icon(name, x0, middle, 22, colour)
            self._text((x0 + 32, middle), label, 15, anchor="lm")
            right = x1
            if extra:
                right -= self._text((x1, middle + 1), extra, 13, anchor="rm") + 6
            self._text((right, middle), value, 20, anchor="rm")

    def _heater(self, label, key):
        now, target = number(self.status.get(key)), number(self.status.get(f"{key}_target"))
        if now is None:
            return label, "--", "", None
        value = f"{now:.0f}°"
        if target:
            return label, value, f"/ {target:.0f}°", self.colours["red"]
        return (label, value, "还烫", self.colours["orange"]) if now >= WARM_C else (label, value, "", None)

    def _nozzle_reading(self):
        return self._heater("喷嘴", "nozzle")

    def _bed_reading(self):
        return self._heater("热床", "bed")

    def _fan_reading(self):
        fan = number(self.status.get("fan"))
        return "风扇", "--" if fan is None else f"{fan:.0f}%", "", None

    def _speed_reading(self):
        speed = str(self.status.get("speed") or "")
        return "速度", SPEEDS.get(speed, speed or "--"), "", None
