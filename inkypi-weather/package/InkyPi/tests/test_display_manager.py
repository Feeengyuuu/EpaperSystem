import inspect
import time
from pathlib import Path

import pytest
from PIL import Image

from display import display_manager as display_manager_module
from display.display_manager import DisplayManager, DisplayUnavailableError
from runtime.refresh_contracts import TaskCancelled, TaskContext
from runtime.runtime_state import RuntimeStateStore


class FakeDeviceConfig:
    def __init__(self, tmp_path):
        self.display_dir = tmp_path / "display"
        self.current_image_file = self.display_dir / "current_image.png"
        self.display_revision_file = tmp_path / "run" / "display_revision"
        self.data_dir = tmp_path / "data"
        self.display_dir.mkdir()
        self.data_dir.mkdir()
        self.values = {
            "display_type": "fake",
            "orientation": "horizontal",
            "inverted_image": False,
            "image_settings": {
                "saturation": 1.0,
                "brightness": 1.0,
                "sharpness": 1.0,
                "contrast": 1.0,
                "inky_saturation": 0.5,
            },
        }

    def get_config(self, key=None, default=None):
        if key is None:
            return dict(self.values)
        return self.values.get(key, default)

    def get_resolution(self):
        return (8, 6)


class FakeDisplay:
    def __init__(self):
        self.calls = []
        self.error = None

    def display_image(self, image, image_settings=()):
        self.calls.append((image.copy(), tuple(image_settings)))
        if self.error is not None:
            raise self.error


def _manager(tmp_path):
    config = FakeDeviceConfig(tmp_path)
    manager = DisplayManager.__new__(DisplayManager)
    manager.device_config = config
    manager.display = FakeDisplay()
    manager.bind_runtime_state(RuntimeStateStore(config.data_dir / "runtime_state.json"))
    return manager


def _context():
    return TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 5)


def test_display_manager_only_publishes_current_image_after_hardware_success(tmp_path):
    manager = _manager(tmp_path)
    first = manager.display_image(
        Image.new("RGB", (8, 6), "red"),
        task_context=_context(),
        logical_target={"id": "one"},
    )
    before = Path(manager.device_config.current_image_file).read_bytes()
    manager.display.error = RuntimeError("busy")

    with pytest.raises(RuntimeError, match="busy"):
        manager.display_image(
            Image.new("RGB", (8, 6), "blue"),
            task_context=_context(),
            logical_target={"id": "two"},
        )

    assert Path(manager.device_config.current_image_file).read_bytes() == before
    assert manager.transaction.current().commit_id == first.commit_id


def test_display_manager_wires_the_runtime_revision_marker(tmp_path):
    manager = _manager(tmp_path)

    assert (
        manager.transaction.revision_marker_path
        == manager.device_config.display_revision_file
    )


def test_prepare_image_applies_pipeline_without_mutating_source(tmp_path):
    manager = _manager(tmp_path)
    source = Image.new("RGB", (4, 3), "red")

    prepared = manager.prepare_image(source)

    assert source.size == (4, 3)
    assert prepared.size == (8, 6)
    assert prepared is not source


def test_display_image_default_is_immutable_tuple():
    parameter = inspect.signature(DisplayManager.display_image).parameters[
        "image_settings"
    ]

    assert parameter.default == ()


def test_successful_hardware_write_is_the_commit_linearization_point(tmp_path):
    manager = _manager(tmp_path)

    class CancelAfterHardware:
        def __init__(self):
            self.checks = 0

        def raise_if_cancelled(self):
            self.checks += 1
            if self.checks >= 3:
                raise TaskCancelled("cancelled after hardware")

    context = CancelAfterHardware()
    commit = manager.display_image(
        Image.new("RGB", (8, 6), "green"),
        task_context=context,
        logical_target={"id": "linearized"},
    )

    assert context.checks == 2
    assert commit.hardware_written is True
    assert manager.transaction.current().commit_id == commit.commit_id


def test_display_manager_can_force_same_pixels_to_hardware(tmp_path):
    manager = _manager(tmp_path)
    image = Image.new("RGB", (8, 6), "green")
    manager.display_image(
        image,
        task_context=_context(),
        logical_target={"id": "same"},
    )

    forced = manager.display_image(
        image,
        task_context=_context(),
        logical_target={"id": "same"},
        force_hardware_write=True,
    )

    assert len(manager.display.calls) == 2
    assert forced.hardware_written is True


def test_hardware_initialization_failure_creates_degraded_manager(tmp_path, monkeypatch):
    config = FakeDeviceConfig(tmp_path)
    config.values["display_type"] = "epd7in5_V2"

    class FailingWaveshareDisplay:
        def __init__(self, _device_config):
            raise OSError("display HAT unavailable")

    monkeypatch.setattr(
        display_manager_module,
        "WaveshareDisplay",
        FailingWaveshareDisplay,
    )

    manager = DisplayManager(config)

    assert isinstance(manager.initialization_error, OSError)
    with pytest.raises(DisplayUnavailableError, match="display HAT unavailable"):
        manager.display.display_image(Image.new("RGB", (8, 6), "white"))


def _plain_prepare(image, orientation, inverted, resolution, fit_settings, enhancements):
    """Run every pipeline step through Pillow with no step left out."""

    from PIL import ImageEnhance

    prepared = image.copy().rotate({"horizontal": 0, "vertical": 90}[orientation], expand=1)
    width, height = prepared.size
    wanted_width, wanted_height = resolution
    wanted_ratio = wanted_width / wanted_height
    left = top = 0
    crop_width, crop_height = width, height
    if width / height > wanted_ratio:
        crop_width = int(height * wanted_ratio)
        if "keep-width" not in fit_settings:
            left = (width - crop_width) // 2
    else:
        crop_height = int(width / wanted_ratio)
        if "keep-width" not in fit_settings:
            top = (height - crop_height) // 2
    prepared = prepared.crop((left, top, left + crop_width, top + crop_height))
    prepared = prepared.resize((wanted_width, wanted_height), Image.LANCZOS)
    if inverted:
        prepared = prepared.rotate(180)
    if prepared.mode not in ("RGB", "L"):
        prepared = prepared.convert("RGB")
    prepared = ImageEnhance.Brightness(prepared).enhance(enhancements.get("brightness", 1.0))
    prepared = ImageEnhance.Contrast(prepared).enhance(enhancements.get("contrast", 1.0))
    prepared = ImageEnhance.Color(prepared).enhance(enhancements.get("saturation", 1.0))
    return ImageEnhance.Sharpness(prepared).enhance(enhancements.get("sharpness", 1.0))


def _noise_image(mode, size, seed):
    import random

    bands = len(Image.new(mode if mode != "P" else "RGB", (1, 1)).getbands())
    data = random.Random(seed).randbytes(size[0] * size[1] * bands)
    image = Image.frombytes(mode if mode != "P" else "RGB", size, data)
    if mode == "P":
        image = image.quantize(16)
    image.info["inkypi_theme_mode"] = "night"
    image.info["dpi"] = (72, 72)
    return image


_NEUTRAL = {"brightness": 1.0, "contrast": 1.0, "saturation": 1.0, "sharpness": 1.0}


@pytest.mark.parametrize("mode", ["RGB", "L", "RGBA", "P"])
@pytest.mark.parametrize("size", [(8, 6), (6, 8), (16, 12), (19, 7), (5, 11), (800, 480)])
@pytest.mark.parametrize(
    ("orientation", "inverted", "fit_settings"),
    [
        ("horizontal", False, ()),
        ("vertical", False, ()),
        ("horizontal", True, ("keep-width",)),
        ("vertical", True, ("keep-width",)),
    ],
)
@pytest.mark.parametrize(
    "enhancements",
    [
        {},
        _NEUTRAL,
        {"brightness": 1, "contrast": 1, "saturation": 1, "sharpness": 1},
        {**_NEUTRAL, "brightness": 1.2},
        {**_NEUTRAL, "contrast": 0.8},
        {**_NEUTRAL, "saturation": 1.5},
        {**_NEUTRAL, "sharpness": 2.0},
        {"brightness": 0.9, "contrast": 1.1, "saturation": 0.0, "sharpness": 0.5},
    ],
)
def test_prepare_image_matches_the_plain_pillow_pipeline_exactly(
    tmp_path,
    mode,
    size,
    orientation,
    inverted,
    fit_settings,
    enhancements,
):
    manager = _manager(tmp_path)
    resolution = (800, 480) if size == (800, 480) else (8, 6)
    manager.device_config.get_resolution = lambda: resolution
    manager.device_config.values.update(
        orientation=orientation,
        inverted_image=inverted,
        image_settings=dict(enhancements),
    )
    source = _noise_image(mode, size, seed=len(mode) * 1000 + size[0] * 31 + size[1])
    source_bytes, source_info = source.tobytes(), dict(source.info)

    prepared = manager.prepare_image(source, image_settings=fit_settings)
    expected = _plain_prepare(
        source, orientation, inverted, resolution, fit_settings, enhancements,
    )

    assert prepared is not source
    assert (prepared.mode, prepared.size) == (expected.mode, expected.size)
    assert prepared.tobytes() == expected.tobytes()
    assert prepared.info == expected.info == {}
    assert (source.tobytes(), source.info) == (source_bytes, source_info)


def test_neutral_enhancement_settings_run_no_enhancer(tmp_path, monkeypatch):
    from utils import image_utils

    def unexpected(_image):
        raise AssertionError("a neutral factor must not build an enhancer")

    for name in ("Brightness", "Contrast", "Color", "Sharpness"):
        monkeypatch.setattr(image_utils.ImageEnhance, name, unexpected)
    manager = _manager(tmp_path)
    source = _noise_image("RGB", (8, 6), seed=7)

    prepared = manager.prepare_image(source)

    assert prepared is not source
    assert prepared.tobytes() == source.tobytes()


def test_prepare_image_keeps_rejecting_an_unknown_orientation(tmp_path):
    manager = _manager(tmp_path)
    manager.device_config.values["orientation"] = "diagonal"

    with pytest.raises(UnboundLocalError):
        manager.prepare_image(Image.new("RGB", (8, 6), "red"))


def test_driver_that_failed_at_startup_is_tried_again_by_a_page_write(tmp_path, monkeypatch):
    panel = FakeDisplay()
    attempts = []

    def driver(_config):
        attempts.append(1)
        if len(attempts) < 3:
            raise OSError("panel not answering")
        return panel

    monkeypatch.setattr(display_manager_module, "InkyDisplay", driver)
    config = FakeDeviceConfig(tmp_path)
    config.values["display_type"] = "inky"
    manager = DisplayManager(config, RuntimeStateStore(config.data_dir / "runtime_state.json"))

    with pytest.raises(DisplayUnavailableError):
        manager.display_image(Image.new("RGB", (8, 6), "red"), task_context=_context())
    manager.display_image(Image.new("RGB", (8, 6), "red"), task_context=_context())
    manager.display_image(Image.new("RGB", (8, 6), "blue"), task_context=_context())

    assert len(attempts) == 3
    assert len(panel.calls) == 2
