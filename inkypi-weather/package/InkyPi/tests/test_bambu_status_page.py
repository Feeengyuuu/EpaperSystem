"""The Bambu Monitor page as drawn: what each printer state shows, and what it leaves out."""

import json
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from plugins.bambu_monitor import bambu_monitor as monitor
from plugins.bambu_monitor import status_page as page

SIZE = (800, 480)
GREY = (18, 52, 86)
AMS = [
    {"id": "0-0", "active": False, "type": "PLA", "color": "F2862EFF", "remain": -1},
    {"id": "0-1", "active": True, "type": "PETG", "color": "111111FF", "remain": 54},
    {"id": "0-2", "active": False, "type": "PLA", "color": "FFFFFFFF", "remain": 92},
    {"id": "0-3", "active": False, "type": "FIL", "color": "", "remain": -1},
]
PRINTING = {
    "host": "192.0.2.55", "serial": "SERIAL1234567890", "machine_name": "", "machine_model": "",
    "updated_at": "2026-12-23 10:30", "source": "live", "state": "RUNNING", "stage": "正在打印",
    "progress": 63, "remaining_minutes": 147, "finish_at": "12:57", "layer": 87, "total_layers": 240,
    "file": "desk_organizer_v4", "nozzle": 219, "nozzle_target": 220, "bed": 64, "bed_target": 65,
    "fan": 70, "speed": "2", "error": 0, "camera_updated_at": "10:30", "ams": AMS,
}
RESTING = PRINTING | {"state": "IDLE", "stage": "", "nozzle": 11, "nozzle_target": 0, "bed": 12, "bed_target": 0}
STORAGE_FAULT = 0x0500402F


@pytest.fixture
def show(monkeypatch):
    """Draw a status; returns the image and every text on it with its box."""

    def draw(status, colours=page.DAY, picture=GREY):
        texts = {}
        original = ImageDraw.ImageDraw.text

        def record(self, xy, text, *args, **kwargs):
            if self._image.mode == "RGB":
                texts[str(text)] = self.textbbox(xy, str(text), font=kwargs.get("font"), anchor=kwargs.get("anchor"))
            return original(self, xy, text, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(ImageDraw.ImageDraw, "text", record)
            frame = Image.new("RGB", (1280, 720), picture) if picture else None
            image = page.StatusPage(status, SIZE, colours, frame).render()
        return image, texts

    return draw


def test_a_print_leads_with_its_percentage_and_the_time_left(show):
    image, texts = show(PRINTING)

    assert {"打印中", "63%", "还剩 2小时27分", "12:57 打完", "desk organizer v4", "第 87 / 240 层"} <= set(texts)
    assert {"219°", "/ 220°", "64°", "/ 65°", "70%", "标准"} <= set(texts)
    percent = texts["63%"]
    assert percent[3] - percent[1] >= 55 and percent[0] >= page.COLUMN[0] - 6
    # The bar at the foot of the picture has run 63% of its width.
    middle = page.PICTURE[3] - 2
    assert image.getpixel((300, middle)) == page.DAY["green"]
    assert image.getpixel((420, middle)) != page.DAY["green"]


def test_the_picture_fills_the_corner_edge_to_edge_in_its_own_colours(show):
    image, _texts = show(RESTING)

    for point in ((0, 0), (539, 0), (0, 200), (539, 200)):
        assert image.getpixel(point) == GREY
    assert image.getpixel((540, 200)) == page.DAY["paper"]


def test_everything_drawn_stays_on_the_page(show):
    wide = {"file": "W" * 90, "machine_name": "W" * 28, "machine_model": "M" * 16, "stage": "W" * 40}
    for status in (PRINTING, RESTING, PRINTING | {"progress": 100}, PRINTING | {"error": STORAGE_FAULT}):
        _image, texts = show(status | wide)
        for text, (left, top, right, bottom) in texts.items():
            assert left >= 0 and top >= 0 and right <= 790 and bottom <= 478, text


@pytest.mark.parametrize(
    ("state", "word"),
    [("IDLE", "空闲"), ("FINISH", "打印完成"), ("FAILED", "打印失败"), ("OFFLINE", "已关机"), ("PREPARE", "准备中"),
     ("SOMETHING", "状态未知")],
)
def test_a_printer_that_is_not_printing_leads_with_its_state(show, state, word):
    _image, texts = show(RESTING | {"state": state, "progress": 37})

    assert texts[word][3] - texts[word][1] >= 36
    assert "37%" not in texts and "风扇" not in texts and "速度" not in texts
    assert not any("还剩" in text or "打完" in text or text.startswith("第 ") for text in texts)


def test_a_fault_is_explained_in_bambu_labs_words(show):
    _image, texts = show(RESTING | {"error": STORAGE_FAULT})

    assert "故障 0500-402F" in texts
    assert any(text.startswith("SD卡数据异常") for text in texts)
    # An idle printer with a fault is not declared ready.
    assert "可以开始新的打印" not in texts
    assert "可以开始新的打印" in show(RESTING)[1]


def test_a_fault_during_a_print_takes_the_place_of_fan_and_speed(show):
    _image, texts = show(PRINTING | {"state": "PAUSE", "error": STORAGE_FAULT})

    assert {"已暂停", "63%", "故障 0500-402F", "喷嘴", "热床"} <= set(texts)
    assert "风扇" not in texts and "速度" not in texts


def test_an_unlisted_code_and_a_plain_reason_are_still_shown(show):
    assert "请在 Bambu Handy 里查看" in show(RESTING | {"error": 0x0FFF0FFF})[1]
    assert "Filament runout" in show(RESTING | {"error": "Filament runout"})[1]


@pytest.mark.parametrize("code", [0x0300400C, 0x0500400E])
def test_a_cancelled_job_is_not_a_failure(show, code):
    _image, texts = show(RESTING | {"state": "FAILED", "error": code, "progress": 12})

    assert "已取消" in texts and "停在 12%" in texts
    assert "打印失败" not in texts and not any("故障" in text for text in texts)


def test_a_preparing_printer_does_not_show_the_last_jobs_progress(show):
    _image, texts = show(PRINTING | {"state": "PREPARE", "stage": "加热热床", "progress": 100})

    assert "加热热床" in texts and "打印任务" in texts
    assert "100%" not in texts and "已打完" not in texts


def test_a_switched_off_printer_shows_a_grey_picture_and_no_temperatures(show):
    since = datetime.now().replace(hour=9, minute=15).timestamp()
    image, texts = show(RESTING | {"state": "OFFLINE", "offline_since": since, "error": STORAGE_FAULT,
                                   "camera_updated_at": "09:12", "camera_stale": True})

    assert {"从 09:15 起", "关机前的画面 09:12"} <= set(texts)
    assert "喷嘴" not in texts and not any("故障" in text for text in texts)
    red, green, blue = image.getpixel((270, 100))
    assert red == green == blue
    earlier = datetime(2026, 1, 2, 21, 5).timestamp()
    assert "从 1月2日 21:05 起" in show(RESTING | {"state": "OFFLINE", "offline_since": earlier})[1]


def test_old_pictures_and_old_readings_say_so(show):
    assert "实拍 10:30" in show(RESTING)[1]
    assert "旧画面 09:12" in show(RESTING | {"camera_updated_at": "09:12", "camera_stale": True})[1]
    _image, texts = show(RESTING | {"source": "stale", "warning": "No route to host"})
    assert "连不上打印机，这是 10:30 的状态" in texts


def test_a_page_without_a_picture_says_so_and_keeps_the_progress_bar(show):
    image, texts = show(PRINTING, picture=None)

    assert "没有摄像头画面" in texts
    assert image.getpixel((300, page.PICTURE[3] - 2)) == page.DAY["green"]


def test_filaments_show_material_colour_and_what_is_left(show):
    image, texts = show(PRINTING)

    assert {"A1", "A2", "A3", "A4", "PLA", "PETG", "橙色", "黑色", "白色", "使用中", "剩 92%", "空"} <= set(texts)
    middle = (page.PICTURE[3] + SIZE[1]) // 2
    # The ring is the filament's own colour.
    assert image.getpixel((18 + 5, middle)) == (0xF2, 0x86, 0x2E)


def test_a_black_filament_keeps_an_edge_on_the_night_page(show):
    black = [{"id": "0-0", "active": False, "type": "PLA", "color": "0A1418FF", "remain": -1}]
    image, _texts = show(RESTING | {"ams": black}, colours=page.NIGHT)

    middle = (page.PICTURE[3] + SIZE[1]) // 2
    assert max(sum(image.getpixel((x, middle))) for x in range(16, 22)) > 350


def test_heaters_name_a_target_only_when_heating_and_warn_while_hot(show):
    assert "还烫" not in show(RESTING)[1]
    texts = show(RESTING | {"state": "FINISH", "bed": 52})[1]
    assert "52°" in texts and "还烫" in texts
    assert "/ 0°" not in texts


def test_the_printers_name_shows_only_when_set_and_its_address_never(show):
    named = PRINTING | {"machine_name": "Workshop", "machine_model": "P1S"}
    assert "实拍 10:30 · Workshop P1S" in show(named)[1]
    for text in show(named)[1]:
        assert named["host"] not in text and "7890" not in text


def test_setup_and_connection_cards_show_their_message(monkeypatch):
    drawn = []
    original = page.StatusPage.__init__

    def record(self, status, *args, **kwargs):
        drawn.append(status)
        original(self, status, *args, **kwargs)

    monkeypatch.setattr(page.StatusPage, "__init__", record)
    plugin = monitor.BambuMonitor({"id": "bambu_monitor"})
    plugin._render_setup_required(SIZE, "", "SERIAL", False)
    plugin._render_error(SIZE, "bad access code", host="192.0.2.55", serial="SERIAL")

    assert [(status["state"], status["message"]) for status in drawn] == [
        ("CONFIG", "还缺：打印机 IP、访问码"), ("UNREACHABLE", "bad access code")]


def test_value_formatters():
    assert [page.duration_text(value) for value in (18, 65, 120, None, -1)] == ["18分钟", "1小时5分", "2小时", "", ""]
    night = {"updated_at": "2026-12-23 23:00", "finish_at": "01:00", "remaining_minutes": 120}
    assert page.finish_text(night) == "明天 01:00 打完"
    assert page.finish_text(night | {"remaining_minutes": 0}) == ""
    assert page.layer_text({"layer": 0, "total_layers": 0}) == ""
    assert [page.slot_label(value) for value in ("0-1", "1-3", "254")] == ["A2", "B4", "254"]


@pytest.mark.parametrize(
    ("error", "code"),
    [(83902475, "0500-400B"), ("83902475", "0500-400B"), (0, ""), ("0", ""), (1, ""), (None, ""),
     ("Filament runout", "Filament runout")],
)
def test_error_codes_read_like_bambu_studio(error, code):
    assert page.error_code(error) == code


@pytest.mark.parametrize(
    ("colour", "name"),
    [("F2862E", "橙色"), ("E0382E", "红色"), ("00AE42", "绿色"), ("8E9089", "灰色"), ("111111", "黑色"),
     ("FFFFFF", "白色"), ("6B3F23", "棕色"), ("0A2CA5", "蓝色"), ("F4EE2A", "黄色"), ("F55A74", "粉色")],
)
def test_filament_colours_have_everyday_names(colour, name):
    assert page.colour_name(page.filament_colour(colour)) == name


def test_visible_trays_show_the_unit_holding_the_active_tray():
    trays = [{"id": f"{index // 4}-{index % 4}", "active": index == 5} for index in range(8)]

    assert [tray["id"] for tray in page.visible_trays(trays)] == ["1-0", "1-1", "1-2", "1-3"]
    for tray in trays:
        tray["active"] = False
    assert [tray["id"] for tray in page.visible_trays(trays)] == ["0-0", "0-1", "0-2", "0-3"]


def test_night_keeps_the_themes_ground_and_a_fault_red():
    theme = {"mode": "night", "palette": {"background": (1, 2, 3), "ink": (240, 241, 242), "rule": (70, 71, 72)}}
    colours = monitor._render_colors(theme)

    assert (colours["paper"], colours["ink"], colours["rule"]) == ((1, 2, 3), (240, 241, 242), (70, 71, 72))
    red, green, blue = colours["red"]
    assert red > 2 * green and red > 2 * blue


def test_the_error_table_and_icons_are_whole():
    table = json.loads(page.ERROR_TEXTS.read_text(encoding="utf-8"))
    assert len(table["texts"]) > 400 and all(len(code) == 8 for code in table["texts"])
    assert {path.stem for path in Path(page.ICONS).glob("*.png")} == {"nozzle", "bed", "fan", "speed", "alert", "no_camera"}
