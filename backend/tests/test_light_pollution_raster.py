import asyncio
import threading
import time
from unittest.mock import MagicMock

import numpy as np
import pytest
import rasterio
from rasterio.crs import CRS
from rasterio.transform import from_origin

import cache
import services.light_pollution as lp


def _pixel_center_latlon(ds: rasterio.DatasetReader, row: int, col: int):
    """Return (lat, lon) in EPSG:4326 for the center of pixel (row, col)."""
    lon, lat = ds.xy(row, col)
    return (lat, lon)


@pytest.fixture
def synthetic_light_pollution_dataset(tmp_path):
    """Create a synthetic EPSG:4326 float32 GeoTIFF with valid, zero, negative, nodata, and NaN pixels."""
    tif_path = tmp_path / "synthetic_viirs.tif"

    # Use 0.1-degree pixels so round(lat, 2) / round(lon, 2) stays firmly inside each pixel center
    # Origin at lon=-93.0, lat=39.5 (top-left)
    data = np.array(
        [
            [0.0, -1.5, 0.1],
            [1.0, 10.0, 100.0],
            [1000.0, -9999.0, np.nan],
        ],
        dtype=np.float32,
    )

    aff = from_origin(-93.0, 39.5, 0.1, 0.1)
    with rasterio.open(
        tif_path,
        "w",
        driver="GTiff",
        height=data.shape[0],
        width=data.shape[1],
        count=1,
        dtype="float32",
        crs=CRS.from_epsg(4326),
        transform=aff,
        nodata=-9999.0,
    ) as dst:
        dst.write(data, 1)

    with rasterio.open(tif_path) as ds:
        prev_ds = lp._light_pollution_dataset
        lp._light_pollution_dataset = ds
        try:
            yield ds
        finally:
            lp._light_pollution_dataset = prev_ds


@pytest.mark.asyncio
async def test_light_pollution_exact_score_parity_and_fallbacks(
    synthetic_light_pollution_dataset, monkeypatch
):
    """Verify exact logarithmic score math and distance-based fallbacks on synthetic GeoTIFF."""
    monkeypatch.setattr(cache, "redis_client", None)
    ds = synthetic_light_pollution_dataset

    # Valid pixels
    lat_zero, lon_zero = _pixel_center_latlon(ds, 0, 0)  # radiance=0.0 -> 0.0
    lat_neg, lon_neg = _pixel_center_latlon(ds, 0, 1)  # radiance=-1.5 -> 0.0
    lat_rural, lon_rural = _pixel_center_latlon(ds, 0, 2)  # radiance=0.1
    lat_sub, lon_sub = _pixel_center_latlon(ds, 1, 0)  # radiance=1.0
    lat_city, lon_city = _pixel_center_latlon(ds, 1, 1)  # radiance=10.0
    lat_bright, lon_bright = _pixel_center_latlon(ds, 1, 2)  # radiance=100.0
    lat_clamp, lon_clamp = _pixel_center_latlon(ds, 2, 0)  # radiance=1000.0 -> clamped to 1.0

    assert await lp.get_light_pollution_score(lat_zero, lon_zero) == 0.0
    assert await lp.get_light_pollution_score(lat_neg, lon_neg) == 0.0
    assert await lp.get_light_pollution_score(lat_rural, lon_rural) == pytest.approx(
        float(np.log10(np.float32(0.1) + 1) / 2.3)
    )
    assert await lp.get_light_pollution_score(lat_sub, lon_sub) == pytest.approx(
        float(np.log10(1.0 + 1) / 2.3)
    )
    assert await lp.get_light_pollution_score(lat_city, lon_city) == pytest.approx(
        float(np.log10(10.0 + 1) / 2.3)
    )
    assert await lp.get_light_pollution_score(lat_bright, lon_bright) == pytest.approx(
        float(np.log10(100.0 + 1) / 2.3)
    )
    assert await lp.get_light_pollution_score(lat_clamp, lon_clamp) == 1.0

    # NoData pixel -> falls back to _get_distance_based_score(round(lat, 2), round(lon, 2))
    lat_nodata, lon_nodata = _pixel_center_latlon(ds, 2, 1)
    expected_nodata = await lp._get_distance_based_score(
        round(lat_nodata, 2), round(lon_nodata, 2)
    )
    assert await lp.get_light_pollution_score(lat_nodata, lon_nodata) == expected_nodata

    # NaN pixel -> falls back
    lat_nan, lon_nan = _pixel_center_latlon(ds, 2, 2)
    expected_nan = await lp._get_distance_based_score(
        round(lat_nan, 2), round(lon_nan, 2)
    )
    assert await lp.get_light_pollution_score(lat_nan, lon_nan) == expected_nan

    # Out-of-bounds -> falls back
    expected_oob = await lp._get_distance_based_score(10.0, 10.0)
    assert await lp.get_light_pollution_score(10.0, 10.0) == expected_oob

    # Read error -> falls back
    broken_ds = MagicMock()
    broken_ds.transform = ds.transform
    broken_ds.height = ds.height
    broken_ds.width = ds.width
    broken_ds.nodata = ds.nodata
    broken_ds.read.side_effect = RuntimeError("simulated GDAL error")
    monkeypatch.setattr(lp, "_light_pollution_dataset", broken_ds)
    expected_err = await lp._get_distance_based_score(round(lat_sub, 2), round(lon_sub, 2))
    assert await lp.get_light_pollution_score(lat_sub, lon_sub) == expected_err

    # Unloaded dataset -> falls back
    monkeypatch.setattr(lp, "_light_pollution_dataset", None)
    assert await lp.get_light_pollution_score(lat_sub, lon_sub) == expected_err


@pytest.mark.asyncio
async def test_light_pollution_concurrent_gather_and_lock_mutual_exclusion(
    synthetic_light_pollution_dataset, monkeypatch
):
    """Verify concurrent asyncio.gather calls run off the event loop and serialize dataset access."""
    monkeypatch.setattr(cache, "redis_client", None)
    real_ds = synthetic_light_pollution_dataset
    loop_thread_id = threading.get_ident()

    class ThreadSafeCheckProxy:
        def __init__(self, ds):
            self._ds = ds
            self._in_read = False
            self._check_lock = threading.Lock()
            self.overlap_detected = False
            self.thread_ids = set()

        @property
        def transform(self):
            return self._ds.transform

        @property
        def height(self):
            return self._ds.height

        @property
        def width(self):
            return self._ds.width

        @property
        def nodata(self):
            return self._ds.nodata

        def read(self, *args, **kwargs):
            with self._check_lock:
                if self._in_read:
                    self.overlap_detected = True
                self._in_read = True
                self.thread_ids.add(threading.get_ident())
            try:
                time.sleep(0.002)
                return self._ds.read(*args, **kwargs)
            finally:
                with self._check_lock:
                    self._in_read = False

    proxy = ThreadSafeCheckProxy(real_ds)
    monkeypatch.setattr(lp, "_light_pollution_dataset", proxy)

    coords = [
        _pixel_center_latlon(real_ds, 0, 0),
        _pixel_center_latlon(real_ds, 1, 0),
        _pixel_center_latlon(real_ds, 1, 1),
        _pixel_center_latlon(real_ds, 1, 2),
        _pixel_center_latlon(real_ds, 2, 0),
    ] * 6

    results = await asyncio.gather(
        *(lp.get_light_pollution_score(lat, lon) for lat, lon in coords)
    )

    assert len(results) == len(coords)
    assert proxy.overlap_detected is False
    assert loop_thread_id not in proxy.thread_ids
    assert len(proxy.thread_ids) >= 1
    assert results[0] == 0.0
    assert results[1] == pytest.approx(float(np.log10(2.0) / 2.3))
    assert results[4] == 1.0


@pytest.mark.asyncio
async def test_light_pollution_close_waits_for_active_read(
    synthetic_light_pollution_dataset, monkeypatch
):
    """Verify close_light_pollution_data waits for an in-flight read and subsequent reads fall back."""
    monkeypatch.setattr(cache, "redis_client", None)
    real_ds = synthetic_light_pollution_dataset
    read_started = threading.Event()
    allow_read_finish = threading.Event()
    events = []

    class BlockingReadProxy:
        def __init__(self, ds):
            self._ds = ds
            self.closed = False

        @property
        def transform(self):
            return self._ds.transform

        @property
        def height(self):
            return self._ds.height

        @property
        def width(self):
            return self._ds.width

        @property
        def nodata(self):
            return self._ds.nodata

        def read(self, *args, **kwargs):
            read_started.set()
            allow_read_finish.wait(timeout=2.0)
            assert not self.closed, "Dataset was closed while read was in progress"
            val = self._ds.read(*args, **kwargs)
            events.append("read_finished")
            return val

        def close(self):
            self.closed = True
            events.append("closed")

    proxy = BlockingReadProxy(real_ds)
    monkeypatch.setattr(lp, "_light_pollution_dataset", proxy)

    lat, lon = _pixel_center_latlon(real_ds, 1, 0)  # radiance=1.0
    read_task = asyncio.create_task(lp.get_light_pollution_score(lat, lon))

    # Wait until worker thread is inside dataset.read()
    await asyncio.to_thread(read_started.wait, 2.0)
    assert read_started.is_set()

    # Trigger close on another thread while read holds the lock
    close_task = asyncio.create_task(asyncio.to_thread(lp.close_light_pollution_data))
    await asyncio.sleep(0.02)
    assert proxy.closed is False  # Blocked on _light_pollution_lock

    allow_read_finish.set()
    score = await read_task
    await close_task

    assert events == ["read_finished", "closed"]
    assert score == pytest.approx(float(np.log10(2.0) / 2.3))
    assert lp._light_pollution_dataset is None

    # Subsequent call falls back cleanly without error
    expected_fallback = await lp._get_distance_based_score(round(lat, 2), round(lon, 2))
    assert await lp.get_light_pollution_score(lat, lon) == expected_fallback


@pytest.mark.asyncio
async def test_light_pollution_does_not_block_event_loop(
    synthetic_light_pollution_dataset, monkeypatch
):
    """Verify a slow raster read does not stall a 10 ms asyncio heartbeat probe."""
    monkeypatch.setattr(cache, "redis_client", None)
    real_ds = synthetic_light_pollution_dataset

    class SlowReadProxy:
        def __init__(self, ds):
            self._ds = ds

        @property
        def transform(self):
            return self._ds.transform

        @property
        def height(self):
            return self._ds.height

        @property
        def width(self):
            return self._ds.width

        @property
        def nodata(self):
            return self._ds.nodata

        def read(self, *args, **kwargs):
            time.sleep(0.12)
            return self._ds.read(*args, **kwargs)

    monkeypatch.setattr(lp, "_light_pollution_dataset", SlowReadProxy(real_ds))

    stalls_ms = []
    stop = asyncio.Event()

    async def heartbeat():
        while not stop.is_set():
            t0 = time.perf_counter()
            await asyncio.sleep(0.01)
            stalls_ms.append(max(0.0, (time.perf_counter() - t0 - 0.01) * 1000.0))

    probe = asyncio.create_task(heartbeat())
    await asyncio.sleep(0)

    lat, lon = _pixel_center_latlon(real_ds, 1, 1)  # radiance=10.0
    score = await lp.get_light_pollution_score(lat, lon)
    stop.set()
    await probe

    assert score == pytest.approx(float(np.log10(11.0) / 2.3))
    assert len(stalls_ms) >= 5
    assert max(stalls_ms) < 50.0
