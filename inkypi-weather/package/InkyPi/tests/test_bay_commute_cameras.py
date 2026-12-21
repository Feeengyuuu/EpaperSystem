"""Nearby camera evidence must agree with the road and remain optional/offline-safe."""

import hashlib
import io
import json
from datetime import timedelta
from types import SimpleNamespace

from PIL import Image
import pytest

from plugins.bay_commute import nearby_cameras as subject
from plugins.bay_commute.bay_commute import BayCommute
from plugins.bay_commute.command_render import render_page
from runtime.refresh_contracts import TaskCancelled, TaskDeadlineExceeded
from tests.test_bay_commute import NOW, context, road_data, tide_data


URL = "https://cwwp2.dot.ca.gov/data/d4/cctv/image/tvc53.jpg"
CAMERA = {"id": "TVC53", "route": "880", "direction": "North",
          "latitude": 37.3342, "longitude": -121.9366, "image": URL}


def closure(**kwargs):
    return {**road_data()["items"][0], "begin_lat": CAMERA["latitude"], "begin_lon": CAMERA["longitude"], **kwargs}


def payload(rows=None):
    return {"roads": {"state": "live", "fetched_at": NOW.isoformat(),
                      "data": {"items": rows if rows is not None else [closure()], "source_updated_at": NOW.isoformat()}},
            "tides": {"state": "live", "fetched_at": NOW.isoformat(), "data": tide_data()},
            "buoy": {"state": "unavailable", "data": {}}, "routes": ["I-880"], "station": "9414523"}


def stored_frame(root, fetched=NOW):
    root.mkdir(parents=True)
    # A textured grayscale road-like frame avoids the provider's unavailable-frame detector.
    image = Image.new("RGB", (320, 200))
    image.putdata([((40 if (x // 40 + y // 40) % 2 else 190),) * 3 for y in range(200) for x in range(320)])
    raw = io.BytesIO()
    image.save(raw, format="JPEG")
    name = hashlib.sha256(URL.encode()).hexdigest()[:24]
    (root / f"{name}.jpg").write_bytes(raw.getvalue())
    (root / "frames.json").write_text(json.dumps({name: {"fetched": fetched.isoformat()}}))
    return raw.getvalue()


def test_matching_requires_real_coordinates_road_direction_and_distance():
    wrong = [{**CAMERA, "route": "680"}, {**CAMERA, "direction": "South"},
             {**CAMERA, "latitude": 37.39}, {**CAMERA, "latitude": None},
             {**CAMERA, "image": "https://example.com/untrusted.jpg"}]
    assert [item["id"] for item in subject.matching_cameras(closure(), [*wrong, CAMERA])] == ["TVC53"]
    assert subject.matching_cameras(closure(begin_lat=None), [CAMERA]) == []
    assert subject.matching_cameras(closure(direction=""), [CAMERA]) == []
    assert len(subject.matching_cameras(closure(direction="North / South"), [CAMERA])) == 1


def test_cached_redraw_reuses_shared_camera_without_network_or_writes(tmp_path, monkeypatch):
    shared = tmp_path / "traffic"
    (shared / "sources").mkdir(parents=True)
    (shared / "sources/cameras-home.json").write_text(json.dumps({"fetched_at": NOW.isoformat(),
                                                                "data": {"cameras": [CAMERA]}}))
    stored_frame(shared / "frames")
    monkeypatch.setenv("BAY_TRAFFIC_CAMS_CACHE_DIR", str(shared))
    own = tmp_path / "commute"
    monkeypatch.setenv("BAY_COMMUTE_CACHE_DIR", str(own))
    monkeypatch.setattr(subject, "get_http_client", lambda: (_ for _ in ()).throw(AssertionError("network forbidden")))
    before = {str(p): p.stat().st_mtime_ns for p in shared.rglob("*") if p.is_file()}
    results = subject.load_nearby(BayCommute({"id": "bay_commute"}), payload(), NOW,
                                  context=context(), allow_network=False)
    try:
        assert results[closure()["id"]]["camera_id"] == "TVC53"
        assert results[closure()["id"]]["distance_km"] == 0
        assert not results[closure()["id"]]["stale"]
        assert not own.exists()
        assert before == {str(p): p.stat().st_mtime_ns for p in shared.rglob("*") if p.is_file()}
    finally:
        for frame in results.values():
            if frame.get("image") is not None:
                frame["image"].close()


def test_stills_expire_without_inventing_freshness(tmp_path, monkeypatch):
    stored_frame(tmp_path / "frames", NOW - timedelta(hours=7))
    name = hashlib.sha256(URL.encode()).hexdigest()[:24]
    assert subject._read_frame(tmp_path / "frames", name, NOW) is None
    meta = tmp_path / "frames/frames.json"
    meta.write_text(json.dumps({name: {"fetched": (NOW - timedelta(hours=2)).isoformat()}}))
    result = subject._read_frame(tmp_path / "frames", name, NOW)
    assert result["stale"] and result["fetched"] == (NOW - timedelta(hours=2)).isoformat()
    result["image"].close()


def test_directory_refresh_and_usable_still_are_cached(tmp_path, monkeypatch):
    monkeypatch.setenv("BAY_COMMUTE_CACHE_DIR", str(tmp_path / "commute"))
    monkeypatch.setenv("BAY_TRAFFIC_CAMS_CACHE_DIR", str(tmp_path / "traffic"))
    raw = stored_frame(tmp_path / "sample")
    calls = []
    raw_camera = {"cctv": {"inService": "true", "location": {**CAMERA, "locationName": "TVC53 road"},
                            "imageData": {"static": {"currentImageURL": URL}}}}
    def directory(*args, **kwargs):
        calls.append("directory")
        return SimpleNamespace(data={"data": [raw_camera]})
    def frame(*args, **kwargs):
        calls.append("frame")
        return SimpleNamespace(data=raw)
    monkeypatch.setattr(subject, "get_http_client", lambda: SimpleNamespace(request_json=directory, request_bytes=frame))
    plugin = BayCommute({"id": "bay_commute"})
    for minute in (0, 5):
        result = subject.load_nearby(plugin, payload(), NOW + timedelta(minutes=minute),
                                    context=context(), allow_network=True)
        assert result[closure()["id"]]["status"] == "available"
        result[closure()["id"]]["image"].close()
    assert calls == ["directory", "frame"]


def test_unavailable_nearest_camera_falls_back_then_reuses_that_fresh_still(tmp_path, monkeypatch):
    monkeypatch.setenv("BAY_COMMUTE_CACHE_DIR", str(tmp_path / "commute"))
    monkeypatch.setenv("BAY_TRAFFIC_CAMS_CACHE_DIR", str(tmp_path / "traffic"))
    raw = stored_frame(tmp_path / "sample")
    unavailable = io.BytesIO()
    Image.new("RGB", (320, 200), "white").save(unavailable, "JPEG")
    farther = {**CAMERA, "id": "TVC54", "latitude": CAMERA["latitude"] + .002,
               "image": URL.replace("tvc53", "tvc54")}
    monkeypatch.setattr(subject, "_catalog", lambda *a, **k: [CAMERA, farther])
    calls = []
    def frame(method, url, **kwargs):
        calls.append(url)
        return SimpleNamespace(data=unavailable.getvalue() if url == URL else raw)
    monkeypatch.setattr(subject, "get_http_client", lambda: SimpleNamespace(request_bytes=frame))
    plugin = BayCommute({"id": "bay_commute"})
    for minute in (0, 5):
        result = subject.load_nearby(plugin, payload(), NOW + timedelta(minutes=minute),
                                    context=context(), allow_network=True)
        assert result[closure()["id"]]["camera_id"] == "TVC54"
        result[closure()["id"]]["image"].close()
    assert calls == [URL, farther["image"]]


def test_optional_deadline_falls_back_but_owner_cancellation_propagates(tmp_path, monkeypatch):
    monkeypatch.setenv("BAY_COMMUTE_CACHE_DIR", str(tmp_path / "commute"))
    monkeypatch.setenv("BAY_TRAFFIC_CAMS_CACHE_DIR", str(tmp_path / "traffic"))
    plugin = BayCommute({"id": "bay_commute"})
    monkeypatch.setattr(subject, "_catalog", lambda *a, **k: (_ for _ in ()).throw(TaskDeadlineExceeded("optional")))
    results = subject.load_nearby(plugin, payload(), NOW, context=context(), allow_network=True)
    assert results[closure()["id"]]["status"] == "no_match"
    monkeypatch.setattr(subject, "_catalog", lambda *a, **k: (_ for _ in ()).throw(TaskCancelled("owner")))
    with pytest.raises(TaskCancelled):
        subject.load_nearby(plugin, payload(), NOW, context=context(), allow_network=True)


@pytest.mark.parametrize("mode", ["day", "night"])
def test_real_render_keeps_arbitrary_places_timestamps_and_empty_state_readable(mode):
    rows = [closure(id="long", place="A very long unfamiliar municipality with a distant interchange", route="I-80"),
            closure(id="chinese", place="旧金山湾区中文地点", kind="Full", facility="Off Ramp", indefinite=True)]
    page = render_page((800, 480), payload(rows), {"themeMode": mode}, NOW)
    bounds = page.info["bay_text_bounds"]
    assert any(text == "出口匝道全封闭" for text, _ in bounds)
    assert any(text == "时间未定" for text, _ in bounds)
    assert not {"示意", "暂无匹配画面", "镜头暂不可用", "同路向 2 km 内"} & dict(bounds).keys()
    assert "Union St" in dict(bounds) and "电气施工" in dict(bounds)
    assert all(0 <= box[0] <= box[2] <= 800 and 0 <= box[1] <= box[3] <= 480 for _, box in bounds)
    assert page.size == (800, 480)
    page.close()


@pytest.mark.parametrize("mode", ["day", "night"])
def test_closures_use_real_access_roads_and_schedule_when_there_is_no_frame(mode):
    rows = [closure(id="in", place="Alamo", kind="Full", facility="On Ramp", begin="Stone Valley Rd",
                    end_location="Route 680", route="I-680", work="Highway Construction", direction="South"),
            closure(id="out", place="Menlo Park", kind="Full", facility="Off Ramp", begin="Route 84",
                    route="SR-84", end_location="Marsh Road", work="Drainage Work", confirmed=False,
                    start=(NOW + timedelta(minutes=123)).isoformat())]
    data = {**payload(rows), "nearby_cameras": {"in": {"status": "no_match"}, "out": {"status": "unavailable"}}}
    with render_page((800, 480), data, {"themeMode": mode}, NOW) as page:
        texts = dict(page.info["bay_text_bounds"])
        assert {"Stone Valley Rd", "Marsh Road", "入口匝道全封闭", "出口匝道全封闭", "公路施工", "排水施工"} <= texts.keys()
        assert {"距计划结束", "6小时30分", "距计划开始", "2小时03分", "明天", "05:00"} <= texts.keys()
        assert not {"示意", "暂无匹配画面", "镜头暂不可用"} & texts.keys()
        assert [m["id"] for m in page.info["bay_map_markers"]] == ["in", "out"]


def test_actual_still_keeps_capture_information_and_location_but_stale_road_has_no_countdown():
    data = payload([closure(id="near", begin="Adeline St", end_location="Union St"),
                    closure(id="old", place="Alamo", route="I-680")])
    data["roads"]["state"] = "stale_cache"
    with Image.new("RGB", (320, 200), "#267948") as frame:
        data["nearby_cameras"] = {"near": {"image": frame, "status": "available", "stale": True,
                                           "distance_km": .71, "fetched": (NOW - timedelta(hours=2)).isoformat()}}
        with render_page((800, 480), data, {}, NOW) as page:
            texts = dict(page.info["bay_text_bounds"])
            assert any("Adeline St" in text and "Union St" in text for text in texts)
            assert any("缓存" in text and "0.71 km" in text for text in texts)
            assert any("09/29 20:30" in text for text in texts)
            assert "待确认" in texts and not any("距计划" in text for text in texts)
            index = next(i for i, marker in enumerate(page.info["bay_map_markers"]) if marker["id"] == "near")
            assert page.getpixel((411, 183 + 113 * index)) == (38, 121, 72)


def test_indefinite_bridge_flooding_is_not_construction_and_has_no_fake_reopening_time():
    data = payload([closure(facility="Toll Bridge", work="Flooding", kind="Full", indefinite=True,
                            end_location="Frontage Road", confirmed=False)])
    with render_page((800, 480), data, {}, NOW) as page:
        texts = dict(page.info["bay_text_bounds"])
        assert {"收费桥全封闭", "道路积水", "时间未定", "时段内待核实", "至 Frontage Road"} <= texts.keys()
        assert not {"管制中", "施工中", "距计划结束", "实时发车"} & texts.keys()


def test_next_tide_is_first_across_midnight_and_missing_tides_are_last():
    data = payload()
    with render_page((800, 480), data, {}, NOW) as page:
        texts = dict(page.info["bay_text_bounds"])
        assert texts["下次低潮"][0] < texts["下次高潮"][0]
        assert texts["今天"][0] < texts["明天"][0]
    data["tides"]["data"]["extremes"] = [
        row for row in data["tides"]["data"]["extremes"] if row["type"] == "H"]
    with render_page((800, 480), data, {}, NOW) as page:
        texts = dict(page.info["bay_text_bounds"])
        assert texts["下次高潮"][0] < texts["下次低潮"][0] <= texts["暂无预测"][0]


def test_countdown_uses_elapsed_minutes_over_dst_and_does_not_round_near_events_to_zero():
    from datetime import datetime

    from plugins.bay_commute.road_details import time_to_change
    from plugins.bay_commute.sources import PACIFIC

    first = datetime(2026, 11, 1, 1, 30, tzinfo=PACIFIC, fold=0)
    second = first.replace(fold=1)
    assert time_to_change("planned", second, None, first) == ("距计划开始", "1小时")
    assert time_to_change("active", NOW, NOW + timedelta(seconds=1), NOW) == ("距计划结束", "1分钟")


@pytest.mark.parametrize("state, label", [("unavailable", "数据暂缺"), ("live", "暂无班次")])
def test_bart_no_data_is_distinct_from_an_empty_departure_board(state, label):
    data = payload([closure(place="Redwood City", direction="North / South", route="SR-84")])
    data["bart"] = {"state": state, "data": {"station": "Rockridge", "lines": []}}
    with render_page((800, 480), data, {}, NOW) as page:
        texts = dict(page.info["bay_text_bounds"])
        assert ({"数据暂缺", "暂无班次", "实时发车"} & texts.keys()) == {label}
        assert "Redwood City" in texts and texts["Redwood City"][2] < texts["NORTH"][0]


def test_closure_camera_files_are_kept_beside_the_page_cache_not_inside_it(tmp_path, monkeypatch):
    own = tmp_path / "commute"
    monkeypatch.setenv("BAY_COMMUTE_CACHE_DIR", str(own))
    monkeypatch.setenv("BAY_TRAFFIC_CAMS_CACHE_DIR", str(tmp_path / "traffic"))
    raw = stored_frame(tmp_path / "sample")
    raw_camera = {"cctv": {"inService": "true", "location": {**CAMERA, "locationName": "TVC53 road"},
                            "imageData": {"static": {"currentImageURL": URL}}}}
    monkeypatch.setattr(subject, "get_http_client", lambda: SimpleNamespace(
        request_json=lambda *a, **k: SimpleNamespace(data={"data": [raw_camera]}),
        request_bytes=lambda *a, **k: SimpleNamespace(data=raw)))
    plugin = BayCommute({"id": "bay_commute"})
    # The page's own readings fill its folder to the file budget.
    for index in range(16):
        plugin._write_cache("buoy", {"station": str(index)}, {"schema": 2})
    readings = sorted(path.name for path in own.iterdir())

    result = subject.load_nearby(plugin, payload(), NOW, context=context(), allow_network=True)
    result[closure()["id"]]["image"].close()
    plugin._write_cache("buoy", {"station": "0"}, {"schema": 2})

    cameras = subject.camera_root(own)
    assert cameras.parent == own.parent and own not in cameras.parents and cameras != own
    assert {path.name for path in (cameras / "camera_frames").iterdir()} == {
        hashlib.sha256(URL.encode()).hexdigest()[:24] + ".jpg", "frames.json"}
    assert any((cameras / "camera_sources").iterdir())
    # Writing a reading with the stills on disk removes none of the page's readings.
    assert sorted(path.name for path in own.iterdir()) == readings and len(readings) == 16


def test_a_stale_still_is_decoded_once_when_no_camera_has_a_fresh_one(tmp_path, monkeypatch):
    monkeypatch.setenv("BAY_COMMUTE_CACHE_DIR", str(tmp_path / "commute"))
    shared = tmp_path / "traffic"
    monkeypatch.setenv("BAY_TRAFFIC_CAMS_CACHE_DIR", str(shared))
    stored_frame(shared / "frames", NOW - timedelta(hours=1))
    farther = {**CAMERA, "id": "TVC54", "latitude": CAMERA["latitude"] + .002, "image": URL.replace("tvc53", "tvc54")}
    monkeypatch.setattr(subject, "_catalog", lambda *a, **k: [CAMERA, farther])
    reads = []
    read = subject._read_frame

    def counted(directory, name, now):
        frame = read(directory, name, now)
        if frame:
            reads.append(frame["image"])
        return frame

    monkeypatch.setattr(subject, "_read_frame", counted)
    plugin = BayCommute({"id": "bay_commute"})

    result = subject.load_nearby(plugin, payload(), NOW, context=context(), allow_network=False)

    entry = result[closure()["id"]]
    assert entry["camera_id"] == "TVC53" and entry["stale"] and len(reads) == 1
    assert entry["image"] is reads[0] and entry["image"].getpixel((0, 0)) is not None
    entry["image"].close()


def test_stale_stills_left_unused_are_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("BAY_COMMUTE_CACHE_DIR", str(tmp_path / "commute"))
    shared = tmp_path / "traffic"
    monkeypatch.setenv("BAY_TRAFFIC_CAMS_CACHE_DIR", str(shared))
    raw = stored_frame(shared / "frames", NOW - timedelta(hours=1))
    farther = {**CAMERA, "id": "TVC54", "latitude": CAMERA["latitude"] + .002, "image": URL.replace("tvc53", "tvc54")}
    name = hashlib.sha256(farther["image"].encode()).hexdigest()[:24]
    (shared / "frames" / f"{name}.jpg").write_bytes(raw)
    index = json.loads((shared / "frames/frames.json").read_text())
    index[name] = {"fetched": (NOW - timedelta(hours=2)).isoformat()}
    (shared / "frames/frames.json").write_text(json.dumps(index))
    monkeypatch.setattr(subject, "_catalog", lambda *a, **k: [CAMERA, farther])
    opened = []
    read = subject._read_frame
    monkeypatch.setattr(subject, "_read_frame",
                        lambda *args: (opened.append(frame := read(*args)) or frame))
    plugin = BayCommute({"id": "bay_commute"})

    result = subject.load_nearby(plugin, payload(), NOW, context=context(), allow_network=False)

    entry = result[closure()["id"]]
    spare = next(frame["image"] for frame in opened if frame and frame["image"] is not entry["image"])
    assert entry["camera_id"] == "TVC53" and len([frame for frame in opened if frame]) == 2
    with pytest.raises(ValueError):
        spare.getpixel((0, 0))
    entry["image"].close()


def test_the_camera_wall_directory_is_parsed_again_only_when_its_file_changes(tmp_path, monkeypatch):
    sources_dir = tmp_path / "sources"
    sources_dir.mkdir()
    path = sources_dir / "cameras-home.json"
    path.write_text(json.dumps({"fetched_at": NOW.isoformat(), "data": {"cameras": [CAMERA]}}))
    parses = []
    read = subject._read_json
    monkeypatch.setattr(subject, "_read_json", lambda *args: parses.append(1) or read(*args))

    first = subject._shared_catalog(tmp_path, NOW)
    assert subject._shared_catalog(tmp_path, NOW) == first == [CAMERA] and len(parses) == 1
    # The kept rows still go stale with the directory's own time.
    assert subject._shared_catalog(tmp_path, NOW + timedelta(hours=13)) == []
    other = {**CAMERA, "id": "TVC99"}
    path.write_text(json.dumps({"fetched_at": (NOW + timedelta(minutes=1)).isoformat(),
                                "data": {"cameras": [CAMERA], "patrol": [other, {"id": "nowhere"}]}}))
    assert subject._shared_catalog(tmp_path, NOW) == [CAMERA, other] and len(parses) == 2
    path.unlink()
    assert subject._shared_catalog(tmp_path, NOW) == [] and not subject._DIRECTORY_FILES
