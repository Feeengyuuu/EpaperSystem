"""Mandatory source failures stop optional work and retain useful diagnostics."""

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from plugins.apod.space_weather import (
    KP_ENDPOINT, SCALES_ENDPOINT, SpaceWeatherRepository, refresh_space_weather,
    SourceResult, require_current_core,
)


def test_strict_core_admission_stops_optional_requests_and_reports_source(tmp_path):
    calls = []
    kp = (Path(__file__).parent / 'fixtures/apod/noaa_kp_objects.json').read_bytes()

    class Http:
        def request_bytes(self, method, endpoint, **kwargs):
            calls.append(endpoint)
            if endpoint == SCALES_ENDPOINT:
                return SimpleNamespace(data=json.dumps({'bad': 'shape'}).encode())
            if endpoint == KP_ENDPOINT:
                return SimpleNamespace(data=kp)
            raise AssertionError('Optional source requested after mandatory failure')

    repository = SpaceWeatherRepository(cache_dir=tmp_path, http=Http())
    with pytest.raises(RuntimeError, match='core admission') as failure:
        refresh_space_weather(
            repository, nasa_api_key='test-key',
            now_utc=datetime(2026, 7, 22, 12, 20, tzinfo=timezone.utc),
            context=None, require_live_core=True,
        )
    assert calls == [SCALES_ENDPOINT, KP_ENDPOINT]
    assert 'scales' in str(failure.value)
    assert 'unavailable' in str(failure.value)
    assert 'key -1 is missing or invalid' in str(failure.value)
    assert 'test-key' not in str(failure.value)


def test_a_day_noaa_is_late_with_its_nowcast_still_passes_current_cycle_admission(tmp_path):
    # NOAA marks the running interval "estimated" only once the day's forecast is out. Until then
    # the newest reading is the finished interval before it: current, not stale.
    fixtures = Path(__file__).parent / 'fixtures/apod'
    kp = [
        {'time_tag': '2026-07-22T06:00:00', 'kp': 2.33, 'observed': 'observed', 'noaa_scale': None},
        {'time_tag': '2026-07-22T09:00:00', 'kp': 3.0, 'observed': 'observed', 'noaa_scale': None},
        {'time_tag': '2026-07-22T12:00:00', 'kp': 2.67, 'observed': 'predicted', 'noaa_scale': None},
        {'time_tag': '2026-07-22T15:00:00', 'kp': 2.0, 'observed': 'predicted', 'noaa_scale': None},
    ]

    class Http:
        def request_bytes(self, method, endpoint, **kwargs):
            body = (fixtures / 'noaa_scales.json').read_bytes() if endpoint == SCALES_ENDPOINT else json.dumps(kp).encode()
            return SimpleNamespace(data=body)

    repository = SpaceWeatherRepository(cache_dir=tmp_path, http=Http())
    # 12:40: the 09:00 reading is 3 h 40 min old by its tag, 40 minutes after its interval ended.
    scales, reading = repository.refresh_core(
        now_utc=datetime(2026, 7, 22, 12, 40, tzinfo=timezone.utc), context=None)

    assert reading.envelope.payload['current']['time_tag'] == '2026-07-22T09:00:00Z'
    assert (reading.state, reading.error) == ('live', None)
    require_current_core(scales, reading)


def test_core_failure_details_are_bounded_and_redacted():
    failure = SourceResult(
        name='scales', state='live', envelope=None,
        error='request failed https://example.test/?api_key=hidden-secret\n' + 'x' * 1000,
    )
    with pytest.raises(RuntimeError) as error:
        require_current_core(failure)
    text = str(error.value)
    assert 'state=live' in text
    assert 'hidden-secret' not in text
    assert '\n' not in text
    assert len(text) < 400


@pytest.mark.parametrize('state', ['fresh_cache', 'stale_cache', 'unavailable'])
def test_cached_core_never_passes_current_cycle_admission(state):
    with pytest.raises(RuntimeError, match='scales'):
        require_current_core(SourceResult(name='scales', state=state, envelope=None))


def test_live_core_preserves_optional_error_contract_for_snapshot_adapters():
    require_current_core(SimpleNamespace(state='live'), SimpleNamespace(state='live'))


@pytest.mark.parametrize('product_key', ['-1', '0'])
def test_single_missing_noaa_scale_is_unknown_not_zero_and_keeps_the_rest(product_key):
    # 2026-10-05: NOAA served a null current G scale for about 12 hours, which
    # rejected the whole APOD refresh. One missing scale is now unknown.
    from plugins.apod.space_weather import normalize_scales

    raw = json.loads((Path(__file__).parent / 'fixtures/apod/noaa_scales.json').read_text())
    raw[product_key]['G']['Scale'] = None
    payload = normalize_scales(raw, now_utc=datetime(2026, 7, 22, 12, 20, tzinfo=timezone.utc))

    row = next(item for item in payload['timeline'] if item['product_key'] == product_key)
    assert row['g'] is None
    assert isinstance(row['r'], int) and isinstance(row['s'], int)
    if product_key == '0':
        assert payload['current']['g'] is None


@pytest.mark.parametrize('product_key', ['-1', '0'])
def test_all_missing_noaa_scales_still_reject_the_product(product_key):
    from plugins.apod.space_weather import normalize_scales

    raw = json.loads((Path(__file__).parent / 'fixtures/apod/noaa_scales.json').read_text())
    for letter in ('G', 'R', 'S'):
        raw[product_key][letter]['Scale'] = ''
    with pytest.raises(ValueError, match=f'product_key={product_key}.*all missing'):
        normalize_scales(raw, now_utc=datetime(2026, 7, 22, 12, 20, tzinfo=timezone.utc))


def test_cached_scales_accept_one_unknown_current_scale_but_not_all():
    from plugins.apod.space_weather import _validate_cached_scales, normalize_scales

    raw = json.loads((Path(__file__).parent / 'fixtures/apod/noaa_scales.json').read_text())
    raw['0']['G']['Scale'] = None
    payload = json.loads(json.dumps(
        normalize_scales(raw, now_utc=datetime(2026, 7, 22, 12, 20, tzinfo=timezone.utc)),
        default=dict,
    ))
    _validate_cached_scales(payload)

    payload['current'] = {'g': None, 'r': None, 's': None}
    with pytest.raises(ValueError, match='all missing'):
        _validate_cached_scales(payload)
