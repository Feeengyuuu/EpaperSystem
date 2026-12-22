import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.bay_traffic_cams import bay_traffic_cams as plugin_module  # noqa: E402
from plugins.bay_traffic_cams import sources  # noqa: E402
from plugins.bay_traffic_cams.render import _lapse_label, age_label, render_page, route_colour  # noqa: E402
from runtime.refresh_contracts import TaskContext  # noqa: E402

NOW = datetime(2026, 10, 24, 10, 50, tzinfo=sources.PACIFIC)
BASE = "https://cwwp2.dot.ca.gov/data/d4/cctv/image"


@pytest.fixture(autouse=True)
def no_message_signs(monkeypatch):
    """The message signs are left out here (tests/test_bay_traffic_cams_signs.py has them): no test
    reaches Caltrans for them."""
    def offline(*_args):
        raise OSError("offline in tests")

    monkeypatch.setattr(sources, "fetch_signs", offline)


def _row(name, route, direction, lat, lon, frequency="15", in_service="true"):
    camera_id = name.split(" ", 1)[0].lower()
    static = {"currentImageURL": f"{BASE}/{camera_id}/{camera_id}.jpg", "referenceImageUpdateFrequency": frequency,
              "referenceImage1UpdateAgoURL": f"{BASE}/{camera_id}/previous/{camera_id}-1.jpg"}
    for step in range(2, 13):
        static[f"referenceImage{step}UpdatesAgoURL"] = f"{BASE}/{camera_id}/previous/{camera_id}-{step}.jpg"
    return {"cctv": {"inService": in_service, "imageData": {"static": static},
                     "location": {"locationName": name, "route": route, "direction": direction,
                                  "latitude": str(lat), "longitude": str(lon), "nearbyPlace": "Fremont"}}}


def test_places_read_as_tidy_names_with_the_chinese_side():
    def place(name):
        return sources.place_label({"locationName": f"TVX -- I-880 : {name}"})

    assert place("MOWRY LOOP OR") == "Mowry Loop 入口"
    assert place("WASHINGTON BL") == "Washington Blvd"
    assert place("W84 at Newark Bl") == "Newark Blvd"
    assert place("AT JNO MILLBRAE AVE OC") == "Millbrae Ave 以北"
    assert place("Just West of Pacheco Boulevard") == "Pacheco Boulevard 以西"
    assert place("AT JCT-84") == "84 号交汇"
    assert place("San Pablo Dam Road Offramp - Looking West") == "San Pablo Dam Road 出口"


def test_cameras_near_home_come_nearest_first_with_three_hourly_stills():
    payload = {"data": [
        _row("TVB12 -- I-680 : WASHINGTON BL", "I-680", "South", 37.53, -121.93, frequency="60"),
        _row("TVB11 -- I-880 : MOWRY LOOP OR", "I-880", "South", 37.54, -121.99),
        _row("TVZ99 -- I-80 : Far Away", "I-80", "West", 38.4, -122.5),
        _row("TVB13 -- I-880 : Down", "I-880", "North", 37.55, -121.99, in_service="false"),
    ]}
    cameras = sources.normalize_cameras(payload, sources.FREMONT)["cameras"]

    assert [camera["id"] for camera in cameras] == ["TVB11", "TVB12"]
    # Every 15 minutes: updates 4, 8 and 12 back are one, two and three hours ago.
    assert [url.rsplit("-", 1)[1] for url in cameras[0]["history"]] == ["4.jpg", "8.jpg", "12.jpg"]
    assert [url.rsplit("-", 1)[1] for url in cameras[1]["history"]] == ["1.jpg", "2.jpg", "3.jpg"]
    assert sources.compass_label(cameras[1]["bearing"]) in {"东", "东南"}
    with pytest.raises(ValueError):
        sources.normalize_cameras({"data": [payload["data"][2]]}, sources.FREMONT)


def test_the_main_view_patrols_the_district_landmarks_first_and_holds_within_a_slot():
    rows = [_row(f"TVA{index} -- I-880 : Place {index}", "I-880", "South", 37.548 + index / 1000, -121.988)
            for index in range(5)]
    rows += [_row(f"TVF{index} -- I-80 : Far Place {index}", "I-80", "West", 38.0 + index / 100, -122.3)
             for index in range(40)]
    rows.append(_row("TVK1 -- I-80 : Bay Bridge Toll Plaza", "I-80", "West", 37.82, -122.31))
    data = sources.normalize_cameras({"data": rows}, sources.FREMONT)
    assert len(data["cameras"]) == 5 and len(data["patrol"]) == 46
    assert data["patrol"][0]["id"] == "TVK1" and data["patrol"][0]["landmark"]

    first = sources.patrol(data["patrol"], NOW, {"TVA0"})
    assert first == sources.patrol(data["patrol"], NOW + timedelta(minutes=5), {"TVA0"})
    assert "TVA0" not in {camera["id"] for camera in first}
    slots = [sources.patrol(data["patrol"], NOW + timedelta(minutes=15 * slot))[0]["id"] for slot in range(60)]
    assert len(set(slots)) > 10
    # The toll plaza is one of 46 cameras but weighs four times as much as any other.
    assert slots.count("TVK1") >= 2


def test_stills_caltrans_never_renewed_give_the_strip_to_more_of_the_patrol():
    camera = {"history": ["a", "b"]}
    fresh = {"a": {"taken": (NOW - timedelta(hours=1, minutes=4)).isoformat()},
             "b": {"taken": (NOW - timedelta(hours=2, minutes=10)).isoformat()}}
    assert sources.history_is_fresh(camera, fresh, NOW)
    stale = dict(fresh, b={"taken": (NOW - timedelta(days=3)).isoformat()})
    assert not sources.history_is_fresh(camera, stale, NOW)
    assert not sources.history_is_fresh(camera, {"a": fresh["a"], "b": {}}, NOW)
    assert not sources.history_is_fresh(camera, dict(fresh, a={"taken": "2026-10-24T09:50:00"}), NOW)
    assert not sources.history_is_fresh(camera, dict(fresh, a={"taken": (NOW + timedelta(minutes=20)).isoformat()}), NOW)


def test_cancel_after_drawing_releases_output_and_input_frames(monkeypatch):
    from plugins.bay_traffic_cams import render

    plugin = plugin_module.BayTrafficCams({"id": "bay_traffic_cams"})
    still = _road()
    output = Image.new("RGB", (800, 480))
    monkeypatch.setattr(plugin, "get_dimensions", lambda _: output.size)
    monkeypatch.setattr(plugin, "_payload", lambda *a, **kw: {"frames": {"a": {"image": still}}})

    def cancel(_):
        raise plugin_module.TaskCancelled("cancelled")

    def draw(*args):
        monkeypatch.setattr(plugin_module, "_checkpoint", cancel)
        return output

    monkeypatch.setattr(render, "render_page", draw)
    with pytest.raises(plugin_module.TaskCancelled):
        plugin.generate_image({"_inkypi_theme": {"mode": "day"}}, None)
    for image in (still, output):
        with pytest.raises(ValueError, match="closed"):
            image.load()
    # Some cameras send the epoch for a still they never renewed: no time at all.
    assert sources.frame_time({"Last-Modified": "Thu, 01 Jan 1970 00:00:00 GMT"}) is None


def test_a_time_lapse_still_caltrans_did_not_renew_shows_its_own_date():
    fresh = {"taken": (NOW - timedelta(hours=2, minutes=5)).isoformat()}
    old = {"taken": (NOW - timedelta(hours=20)).isoformat()}
    assert _lapse_label(fresh, 2, NOW) == "2小时前 · 08:45"
    assert _lapse_label(old, 2, NOW) == "10-23 14:50"
    assert _lapse_label({}, 3, NOW) == "3小时前"


def test_the_wall_covers_other_roads_before_a_second_view_of_one():
    cameras = [{"id": f"C{index}", "route": route, "direction": direction}
               for index, (route, direction) in enumerate(
                   [("I-880", "South"), ("I-880", "South"), ("I-880", "North"), ("SR-84", "West"), ("I-680", "South")])]

    assert [camera["id"] for camera in sources.choose(cameras, 4)] == ["C0", "C2", "C3", "C4"]
    assert [camera["id"] for camera in sources.choose(cameras, 4, "c3")][0] == "C3"


def test_unavailable_cards_and_black_frames_are_told_from_road_views():
    card = Image.new("RGB", (320, 260), (255, 255, 255))
    ImageDraw.Draw(card).text((60, 100), "Temporarily Unavailable", fill=(0, 0, 90))
    black = Image.new("RGB", (320, 260), (2, 2, 2))
    ImageDraw.Draw(black).rectangle((0, 240, 320, 260), fill=(140, 140, 140))
    road = _road()

    assert sources.is_placeholder(card) and sources.is_placeholder(black)
    assert not sources.is_placeholder(road)


def test_a_no_video_frame_over_a_garbled_feed_is_told_from_a_night_road():
    garbled = Image.new("RGB", (320, 260), (10, 40, 12))
    ImageDraw.Draw(garbled).rectangle((110, 20, 135, 230), fill=(20, 200, 40))
    ImageDraw.Draw(garbled).rectangle((0, 40, 320, 80), fill=(14, 14, 70))
    night = Image.new("RGB", (320, 260), (30, 30, 34))
    for x in range(20, 300, 40):
        ImageDraw.Draw(night).ellipse((x, 120, x + 8, 128), fill=(250, 200, 120))
    assert sources.is_placeholder(garbled)
    assert not sources.is_placeholder(night)


def test_ages_mark_a_still_that_stopped_updating():
    assert age_label({"taken": (NOW - timedelta(minutes=3)).isoformat()}, NOW) == ("3分钟前", False)
    assert age_label({"taken": (NOW - timedelta(minutes=30)).isoformat()}, NOW) == ("30分钟前", True)
    assert age_label({"taken": (NOW + timedelta(hours=1)).isoformat()}, NOW) == ("时间未知", True)
    assert age_label({"taken": "bad", "fetched": NOW.isoformat()}, NOW) == ("时间未知", True)
    assert age_label({"taken": (NOW - timedelta(hours=2)).isoformat()}, NOW) == ("2小时前", True)
    assert age_label(None, NOW) == ("", False)
    assert route_colour("I-880") != route_colour("SR-84")


def _road():
    """A road view: sky over grey asphalt with white lane lines and the caption bar."""
    image = Image.new("RGB", (320, 260), (150, 190, 230))
    draw = ImageDraw.Draw(image)
    draw.polygon(((0, 240), (130, 90), (190, 90), (320, 240)), fill=(95, 95, 98))
    draw.rectangle((0, 140, 60, 240), fill=(70, 110, 60))
    for x in (150, 170):
        draw.line((x, 95, x + (x - 160) * 6, 240), fill=(245, 245, 245), width=3)
    draw.rectangle((0, 240, 320, 260), fill=(85, 85, 85))
    return image


class _Response:
    def __init__(self, data):
        self.data, self.headers = data, {"Last-Modified": "Sat, 24 Oct 2026 17:48:00 GMT"}


def _jpeg(colour=None):
    from io import BytesIO

    image = Image.new("RGB", (320, 260), colour) if colour else _road()
    buffer = BytesIO()
    image.save(buffer, "JPEG")
    return buffer.getvalue()


def test_placeholder_preserves_last_road_frame_and_its_age_until_expiry(monkeypatch, tmp_path):
    monkeypatch.setenv("BAY_TRAFFIC_CAMS_CACHE_DIR", str(tmp_path))
    plugin = plugin_module.BayTrafficCams({"id": "bay_traffic_cams"})
    context = TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 60)
    url = f"{BASE}/tva0/tva0.jpg"
    road = _jpeg()
    stills = iter([road, _jpeg((255, 255, 255)), road])

    class Http:
        def request_bytes(self, *args, **kwargs):
            return _Response(next(stills))

    monkeypatch.setattr(plugin_module, "get_http_client", Http)
    path = plugin._frames_dir() / (plugin._frame_name(url) + ".jpg")
    for minute, network, live in ((0, True, True), (1, True, False), (2, False, False), (3, True, True)):
        when = NOW + timedelta(minutes=minute)
        frames = plugin._load_frames([url], when, allow_network=network, context=context)
        assert path.read_bytes() == road and url in frames
        try:
            assert frames[url]["live"] is live
            assert frames[url]["fetched"] == (when if live else NOW).isoformat()
        finally:
            frames[url]["image"].close()
    assert not plugin._load_frames([url], NOW + timedelta(days=8), allow_network=False, context=context)


def test_cancel_loading_side_cameras_closes_the_main_frame(monkeypatch, tmp_path):
    monkeypatch.setenv("BAY_TRAFFIC_CAMS_CACHE_DIR", str(tmp_path))
    plugin = plugin_module.BayTrafficCams({"id": "bay_traffic_cams"})
    context = TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 60)
    frame = _road()
    calls = []

    def load(*args, **kwargs):
        if calls:
            raise plugin_module.TaskCancelled("cancel")
        calls.append(True)
        return {"main": {"image": frame}}

    monkeypatch.setattr(plugin, "_load_frames", load)
    with pytest.raises(plugin_module.TaskCancelled):
        plugin._payload({}, NOW, allow_network=False, context=context)
    with pytest.raises(ValueError, match="closed"):
        frame.load()


def test_patrol_skips_a_two_hour_old_road_view_when_another_camera_is_current(monkeypatch, tmp_path):
    rows = [_row(f"TVA{i} -- I-880 : Road {i}", "I-880", "South", 37.55 + i / 1000, -121.99)
            for i in range(7)]
    data = sources.normalize_cameras({"data": rows}, sources.FREMONT)
    leads = sources.patrol(data["patrol"], NOW, {c["id"] for c in sources.choose(data["cameras"], 4)})
    first, second = leads[:2]
    monkeypatch.setenv("BAY_TRAFFIC_CAMS_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(sources, "fetch_cameras", lambda home, context: data)

    class Http:
        def request_bytes(self, method, url, **kwargs):
            response = _Response(_jpeg())
            if url == first["image"]:
                response.headers["Last-Modified"] = "Sat, 24 Oct 2026 15:48:00 GMT"
            return response

    monkeypatch.setattr(plugin_module, "get_http_client", lambda: Http())
    plugin = plugin_module.BayTrafficCams({"id": "bay_traffic_cams"})
    context = TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 60)
    payload = plugin._payload({}, NOW, allow_network=True, context=context)
    try:
        assert payload["cameras"][0]["id"] == second["id"]
        assert len({camera["image"] for camera in payload["cameras"]}) == 5
        assert all(age_label(payload["frames"][c["image"]], NOW)[1] is False for c in payload["cameras"])
    finally:
        for frame in payload["frames"].values():
            frame["image"].close()


def test_current_nearby_cameras_can_replace_a_stalled_unpinned_patrol(monkeypatch, tmp_path):
    rows = [_row(f"TVA{i} -- I-880 : Road {i}", "I-880", "South", 37.55 + i / 1000, -121.99)
            for i in range(9)]
    data = sources.normalize_cameras({"data": rows}, sources.FREMONT)
    data["patrol"] = data["cameras"][5:]
    stopped = {camera["image"] for camera in data["patrol"]}
    monkeypatch.setenv("BAY_TRAFFIC_CAMS_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(sources, "fetch_cameras", lambda home, context: data)
    requests = []

    class Http:
        def request_bytes(self, method, url, **kwargs):
            requests.append(url)
            response = _Response(_jpeg())
            if url in stopped:
                response.headers["Last-Modified"] = "Sat, 24 Oct 2026 15:48:00 GMT"
            return response

    monkeypatch.setattr(plugin_module, "get_http_client", Http)
    plugin = plugin_module.BayTrafficCams({"id": "bay_traffic_cams"})
    context = TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 60)
    for network in (True, False):
        payload = plugin._payload({}, NOW, allow_network=network, context=context)
        try:
            assert [c["id"] for c in payload["cameras"]] == [f"TVA{i}" for i in range(5)]
            assert len(set(requests)) == len(requests) == 12
            # None of the five. The row below takes them, each once and marked by its age, on a
            # cache-only redraw as well: those passed over for the main view come back from disk.
            assert stopped.isdisjoint(camera["image"] for camera in payload["cameras"]) and not payload["lapse"]
            assert sorted(camera["id"] for camera in payload["extras"]) == ["TVA5", "TVA6", "TVA7", "TVA8"]
            extras = [payload["frames"][camera["image"]] for camera in payload["extras"]]
            assert all(age_label(frame, NOW)[1] for frame in extras)
            assert {frame["live"] for frame in extras} == {network}
        finally:
            for frame in payload["frames"].values():
                frame["image"].close()


def test_a_redraw_from_cache_in_the_next_patrol_slot_keeps_the_wall_full(monkeypatch, tmp_path):
    rows = [_row(f"TVA{i} -- I-880 : Road {i}", "I-880", "South", 37.55 + i / 1000, -121.99) for i in range(60)]
    data = sources.normalize_cameras({"data": rows}, sources.FREMONT)
    monkeypatch.setenv("BAY_TRAFFIC_CAMS_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(sources, "fetch_cameras", lambda home, context: data)

    class Http:
        def request_bytes(self, method, url, **kwargs):
            return _Response(_jpeg())

    monkeypatch.setattr(plugin_module, "get_http_client", Http)
    plugin = plugin_module.BayTrafficCams({"id": "bay_traffic_cams"})
    context = TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 60)
    walls = []
    for minutes, network in ((0, True), (16, False), (47, False)):
        payload = plugin._payload({}, NOW + timedelta(minutes=minutes), allow_network=network, context=context)
        _close_frames(payload)
        walls.append([camera["id"] for camera in payload["cameras"] + payload["extras"]])
    assert len(set(walls[0])) == 9 and all(sorted(wall) == sorted(walls[0]) and wall[0] == walls[0][0] for wall in walls)


def _close_frames(payload):
    for frame in payload["frames"].values():
        frame["image"].close()


def test_preserve_pinned_still_and_replace_a_stale_side_without_repeating_a_request(monkeypatch, tmp_path):
    rows = [_row(f"TVA{i} -- I-880 : Road {i}", "I-880", "South", 37.55 + i / 1000, -121.99)
            for i in range(8)]
    data = sources.normalize_cameras({"data": rows}, sources.FREMONT)
    monkeypatch.setenv("BAY_TRAFFIC_CAMS_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(sources, "fetch_cameras", lambda home, context: data)
    requests = []

    class Http:
        def request_bytes(self, method, url, **kwargs):
            requests.append(url)
            response = _Response(_jpeg())
            if "tva0" in url or "tva1" in url:
                response.headers["Last-Modified"] = "Sat, 24 Oct 2026 15:48:00 GMT"
            return response

    monkeypatch.setattr(plugin_module, "get_http_client", Http)
    plugin = plugin_module.BayTrafficCams({"id": "bay_traffic_cams"})
    context = TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 60)
    for network in (True, False):
        payload = plugin._payload({"mainCamera": "TVA0"}, NOW, allow_network=network, context=context)
        try:
            assert [camera["id"] for camera in payload["cameras"]] == ["TVA0", "TVA2", "TVA3", "TVA4", "TVA5"]
            assert payload["provenance"] is plugin_module.SourceProvenance.STALE_CACHE
            assert len(set(requests)) == len(requests) == 10
        finally:
            for frame in payload["frames"].values():
                frame["image"].close()


def test_patrol_limits_spare_requests_and_releases_unused_full_resolution_frames(monkeypatch, tmp_path):
    monkeypatch.setenv("BAY_TRAFFIC_CAMS_CACHE_DIR", str(tmp_path))
    urls = [f"{BASE}/tv{i}/tv{i}.jpg" for i in range(10)]
    requested = []

    class Http:
        def request_bytes(self, method, url, **kwargs):
            requested.append(url)
            return _Response(_jpeg())

    monkeypatch.setattr(plugin_module, "get_http_client", Http)
    plugin = plugin_module.BayTrafficCams({"id": "bay_traffic_cams"})
    context = TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 60)
    # All cameras have stopped at the same capture. Keep the first still with its true age.
    now = NOW + timedelta(hours=2)
    for network in (True, False):
        frames = plugin._load_frames(urls, now, allow_network=network, context=context, want=1)
        try:
            assert requested == urls[:3]
            assert list(frames) == [urls[0]]
            assert age_label(frames[urls[0]], now) == ("2小时前", True)
        finally:
            for frame in frames.values():
                frame["image"].close()


def test_a_camera_that_is_down_gives_way_to_the_next_nearest(monkeypatch, tmp_path):
    rows = [_row(f"TVA{index} -- {route} : Place {index}", route, "South", 37.548 + index / 1000, -121.988)
            for index, route in enumerate(["I-880", "I-680", "SR-84", "SR-238", "SR-262", "US-101", "SR-92"])]
    cameras = sources.normalize_cameras({"data": rows}, sources.FREMONT)
    monkeypatch.setenv("BAY_TRAFFIC_CAMS_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(sources, "fetch_cameras", lambda home, context: cameras)

    class Http:
        def request_bytes(self, method, url, **kwargs):
            return _Response(_jpeg((255, 255, 255)) if "tva1" in url else _jpeg())

    monkeypatch.setattr(plugin_module, "get_http_client", lambda: Http())
    plugin = plugin_module.BayTrafficCams({"id": "bay_traffic_cams"})
    context = TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 60)
    payload = plugin._payload({"mainCamera": "TVA0"}, NOW, allow_network=True, context=context)
    try:
        assert [camera["id"] for camera in payload["cameras"]] == ["TVA0", "TVA2", "TVA3", "TVA4", "TVA5"]
        assert len(payload["cameras"][0]["history"]) == 3
        assert all(url in payload["frames"] for url in payload["cameras"][0]["history"])
        image = render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, NOW)
        assert image.size == (800, 480)
    finally:
        for frame in payload["frames"].values():
            frame["image"].close()


@pytest.mark.parametrize("mode", ["day", "night"])
def test_page_renders_with_no_cameras(mode):
    image = render_page((800, 480), {"cameras": [], "frames": {}}, {"_inkypi_theme": {"mode": mode}}, NOW)

    assert image.size == (800, 480)


def _wall_camera(index, **changes):
    return {"id": f"TVA{index}", "route": "I-880", "direction": "South", "place": f"Place {index}", "town": "",
            "image": f"https://cwwp2.dot.ca.gov/{index}.jpg", "history": [], "distance_km": 2.0 + index,
            "bearing": 200, **changes}


def _flat_wall(count=9, **changes):
    """Cameras with one flat colour each, so a monitor's picture is known by its pixels."""
    cameras = [_wall_camera(index) for index in range(count)]
    frames = {camera["image"]: {"image": Image.new("RGB", (320, 260), (40 + 20 * index, 90, 200 - 20 * index)), "live": True,
                                "taken": (NOW - timedelta(minutes=2)).isoformat()} for index, camera in enumerate(cameras)}
    return {"cameras": cameras[:5], "extras": cameras[5:], "frames": frames, **changes}


def _record_codes(monkeypatch):
    from plugins.bay_traffic_cams import wall

    codes, original = [], wall._code
    monkeypatch.setattr(wall, "_code", lambda canvas, xy, text, *args, **kwargs: codes.append(text) or original(
        canvas, xy, text, *args, **kwargs))
    return codes


@pytest.mark.parametrize("style", [None, "wall", "crt"])
def test_the_video_wall_shows_nine_cameras_whole_to_their_edges(monkeypatch, style):
    from plugins.bay_traffic_cams import wall

    codes = _record_codes(monkeypatch)
    payload = _flat_wall()
    image = render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}, **({"frameStyle": style} if style else {})}, NOW)

    boxes = [wall.MAIN, *wall.SIDE, *wall.STRIP]
    assert len(boxes) == 9
    for index, (left, top, right, bottom) in enumerate(boxes):
        colour = (40 + 20 * index, 90, 200 - 20 * index)
        foot = bottom - (wall.MAIN_CAPTION if index == 0 else wall.CAPTION) - 1
        assert [image.getpixel(spot) for spot in ((left, foot), (right - 1, foot), (right - 1, top))] == [colour] * 3
    # The monitors fill the page: nothing but seams between them, and none beyond its edge.
    assert max(box[2] for box in boxes) == 800 and max(box[3] for box in boxes) == 480
    assert all(first[2] <= second[0] or second[2] <= first[0] or first[3] <= second[1] or second[3] <= first[1]
               for index, first in enumerate(boxes) for second in boxes[index + 1:])
    assert [f"{number:02d}" for number in range(1, 10)] == [code for code in codes if len(code) == 2]
    assert "9/9 ONLINE" in codes


def test_a_time_lapse_keeps_the_selected_number_and_one_more_camera_ends_the_row(monkeypatch):
    payload = _flat_wall(6, lapse=True)
    history = [f"https://cwwp2.dot.ca.gov/h{hours}.jpg" for hours in (1, 2, 3)]
    payload["cameras"][0]["history"] = history
    for hours, url in enumerate(history, 1):
        payload["frames"][url] = {"image": Image.new("RGB", (320, 260), (0, 0, 60 * hours)),
                                  "taken": (NOW - timedelta(hours=hours)).isoformat()}
    from plugins.bay_traffic_cams import wall

    codes = _record_codes(monkeypatch)
    image = render_page((800, 480), payload, {}, NOW)

    # Oldest first, then camera 06; the past stills are not counted as cameras.
    assert [image.getpixel((box[0] + 100, box[1] + 60)) for box in wall.STRIP] == [
        (0, 0, 180), (0, 0, 120), (0, 0, 60), (140, 90, 100)]
    assert [code for code in codes if len(code) == 2] == ["01", "01", "01", "01", "02", "03", "04", "05", "06"]
    assert "6/6 ONLINE" in codes


def test_the_wall_says_which_cameras_are_not_current(monkeypatch):
    from plugins.bay_traffic_cams import render, wall

    codes, words = _record_codes(monkeypatch), []
    original = render.PageCanvas.text
    monkeypatch.setattr(render.PageCanvas, "text", lambda self, xy, text, *args, **kwargs: words.append(str(text)) or original(
        self, xy, text, *args, **kwargs))
    payload = _flat_wall()
    images = [camera["image"] for camera in payload["cameras"]]
    del payload["frames"][images[1]]
    payload["frames"][images[2]]["taken"] = (NOW - timedelta(hours=5)).isoformat()
    payload["frames"][images[3]]["live"] = False
    image = render_page((800, 480), payload, {}, NOW)

    assert "NO SIGNAL" in codes and "7/9 ONLINE" in codes
    # A still from cache is as current as the time it was taken.
    assert "停更5小时" in words and not any("缓存" in text for text in words)
    left, top, right, _bottom = wall.SIDE[0]
    assert image.getpixel((right - 5, top + 5)) == wall.DEAD_SCREEN


@pytest.mark.parametrize("place, shown", [
    ("Mowry Ave", "Mowry Ave"),
    ("San Mateo Bridge Toll Plaza 以东", "San Mateo Br Toll 以东"),
    ("Page Mill Road / Oregon Expressw", "Page Mill Rd"),
    ("N101 Broadway On Off Ramp Northv", "Broadway Ramps"),
    ("Buchanan Street Offramp South Vi", "Buchanan St Ramp"),
])
def test_a_long_place_is_shortened_as_signs_do_and_not_cut(place, shown):
    from plugins.bay_traffic_cams import wall
    from utils.page_canvas import PageCanvas

    canvas = PageCanvas(wall.PALETTE)
    assert wall._caption(canvas, _wall_camera(1, place=place, distance_km=57.3), wall.STRIP[0]) == shown
    assert wall._caption(canvas, _wall_camera(1, place=place), wall.MAIN, large=True) == place


def test_the_patrol_strip_names_its_cameras_on_guide_signs_whole():
    from plugins.bay_traffic_cams import render

    def camera(index, place, town):
        return {"id": f"TVB{index}", "route": "I-80", "direction": "East", "place": place, "town": town,
                "image": f"https://cwwp2.dot.ca.gov/b{index}.jpg", "history": [], "distance_km": 9.0, "bearing": 0}

    lead = {**camera(0, "Gilman Street", "Albany"), "patrol": True}
    extras = [camera(1, "I-780 以南", "Benicia"), camera(2, "Loveridge Road 以东 Antioch Hwy Bridge", "Pittsburg")]
    frames = {item["image"]: {"image": _road(), "taken": NOW.isoformat()} for item in [lead, *extras]}
    signs = []
    original = render._guide_sign
    render._guide_sign = lambda canvas, text, xy, height, max_width, **kwargs: (
        signs.append((text, height)) or original(canvas, text, xy, height, max_width, **kwargs))
    try:
        render_page((800, 480), {"cameras": [lead], "extras": extras, "frames": frames},
                    {"_inkypi_theme": {"mode": "day"}, "frameStyle": "modern"}, NOW)
    finally:
        render._guide_sign = original
    strip = [text for text, height in signs if height == render.PATROL_SIGN_HEIGHT]
    # The town joins the place when both fit; a long place keeps its own name rather than both cut.
    assert strip[0] == "I-780 以南 · Benicia" and "Pittsburg" not in strip[1]


def test_the_still_index_drops_cameras_not_fetched_for_a_week(monkeypatch, tmp_path):
    import json

    monkeypatch.setenv("BAY_TRAFFIC_CAMS_CACHE_DIR", str(tmp_path))
    plugin = plugin_module.BayTrafficCams({"id": "bay_traffic_cams"})
    index = plugin._frames_dir() / "frames.json"
    old = {f"old{number:04d}": {"taken": None, "fetched": (NOW - timedelta(days=8)).isoformat()}
           for number in range(5000)}
    kept = {"recent": {"taken": None, "fetched": (NOW - timedelta(days=6)).isoformat()}}
    broken = {"no-time": {"taken": None}, "not-an-entry": 5, "bad-time": {"fetched": "soon"}}
    index.write_text(json.dumps({**old, **kept, **broken}), encoding="utf-8")
    assert index.stat().st_size > 256 * 1024

    class Http:
        def request_bytes(self, method, url, **kwargs):
            return _Response(_jpeg())

    monkeypatch.setattr(plugin_module, "get_http_client", lambda: Http())
    url = "https://cwwp2.dot.ca.gov/data/d4/cctv/image/tva0/tva0.jpg"
    context = TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 60)
    frames = plugin._load_frames([url], NOW, allow_network=True, context=context)
    try:
        assert frames[url]["live"] and frames[url]["fetched"] == NOW.isoformat()
    finally:
        for frame in frames.values():
            frame["image"].close()

    saved = json.loads(index.read_text(encoding="utf-8"))
    assert set(saved) == {"recent", plugin._frame_name(url)}
    # Small enough for Bay Commute, which reads this index for the stills it shares.
    assert index.stat().st_size < 256 * 1024
