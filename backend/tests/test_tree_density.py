import asyncio
import json
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest
import rasterio
from fastapi.testclient import TestClient
from rasterio.crs import CRS
from rasterio.transform import from_origin
from rasterio.warp import transform

import cache
import main
import services.tree_density as td


def _pixel_center_latlon(ds: rasterio.DatasetReader, row: int, col: int):
    """Return (lat, lon) in EPSG:4326 for the center of pixel (row, col)."""
    x, y = ds.xy(row, col)
    lons, lats = transform(ds.crs, "EPSG:4326", [x], [y])
    return (lats[0], lons[0])


@pytest.fixture
def synthetic_tree_density_dataset(tmp_path):
    """Create a synthetic 30m EPSG:5070 float32 GeoTIFF with valid, nodata, and NaN pixels."""
    tif_path = tmp_path / "synthetic_alstk_30m.tif"

    # Anchor near Columbia, MO in EPSG:5070
    origin_xs, origin_ys = transform("EPSG:4326", "EPSG:5070", [-92.3293], [38.9634])
    origin_x, origin_y = origin_xs[0], origin_ys[0]

    # 3x3 raster at 30m resolution
    data = np.array(
        [
            [0.0, 75.0, 75.3],
            [150.0, 200.0, -9999.0],
            [np.nan, 30.0, 120.0],
        ],
        dtype=np.float32,
    )

    aff = from_origin(origin_x, origin_y, 30.0, 30.0)
    with rasterio.open(
        tif_path,
        "w",
        driver="GTiff",
        height=data.shape[0],
        width=data.shape[1],
        count=1,
        dtype="float32",
        crs=CRS.from_epsg(5070),
        transform=aff,
        nodata=-9999.0,
    ) as dst:
        dst.write(data, 1)

    with rasterio.open(tif_path) as ds:
        prev_ds = td._tree_density_dataset
        td._tree_density_dataset = ds
        try:
            yield ds
        finally:
            td._tree_density_dataset = prev_ds


class FakePipeline:
    def __init__(self, store: dict, fail_on_execute: bool = False):
        self.store = store
        self.fail_on_execute = fail_on_execute
        self.ops = []
        self.executed = False
        self.entered = False
        self.exited = False

    async def __aenter__(self):
        self.entered = True
        return self

    async def __aexit__(self, exc_type, exc, tb):
        self.exited = True
        return False

    def setex(self, key: str, ttl: int, value: str):
        self.ops.append((key, ttl, value))
        return self

    async def execute(self):
        self.executed = True
        if self.fail_on_execute:
            raise RuntimeError("Redis pipeline error")
        for key, _ttl, value in self.ops:
            self.store[key] = value
        return [True] * len(self.ops)


class FakeRedis:
    def __init__(self, fail_mget: bool = False, fail_pipeline: bool = False):
        self.store = {}
        self.fail_mget = fail_mget
        self.fail_pipeline = fail_pipeline
        self.mget_calls = []
        self.pipelines = []

    async def get(self, key: str):
        return self.store.get(key)

    async def setex(self, key: str, ttl: int, value: str):
        self.store[key] = value
        return True

    async def mget(self, keys):
        self.mget_calls.append(list(keys))
        if self.fail_mget:
            raise RuntimeError("Redis mget error")
        return [self.store.get(k) for k in keys]

    def pipeline(self):
        pipe = FakePipeline(self.store, fail_on_execute=self.fail_pipeline)
        self.pipelines.append(pipe)
        return pipe


@pytest.mark.asyncio
async def test_batch_exact_parity_with_single_point(
    synthetic_tree_density_dataset, monkeypatch
):
    """Verify get_tree_density_scores_batch matches get_tree_density_score on valid, nodata, NaN, and OOB points."""
    monkeypatch.setattr(cache, "redis_client", None)
    ds = synthetic_tree_density_dataset

    points = [
        _pixel_center_latlon(ds, 0, 0),  # 0.0 -> 0.0
        _pixel_center_latlon(ds, 0, 1),  # 75.0 -> 0.5
        _pixel_center_latlon(ds, 0, 2),  # 75.3 -> float32 parity check
        _pixel_center_latlon(ds, 1, 0),  # 150.0 -> 1.0
        _pixel_center_latlon(ds, 1, 1),  # 200.0 -> 1.0 (clamped)
        _pixel_center_latlon(ds, 1, 2),  # -9999.0 (nodata) -> 0.0
        _pixel_center_latlon(ds, 2, 0),  # NaN -> 0.0
        (0.0, 0.0),  # Out of bounds -> 0.0
    ]

    single_scores = [await td.get_tree_density_score(lat, lon) for lat, lon in points]
    batch_scores = await td.get_tree_density_scores_batch(points)

    assert batch_scores == single_scores
    assert batch_scores[0] == 0.0
    assert batch_scores[1] == 0.5
    assert batch_scores[3] == 1.0
    assert batch_scores[4] == 1.0
    assert batch_scores[5] == 0.0
    assert batch_scores[6] == 0.0
    assert batch_scores[7] == 0.0


@pytest.mark.asyncio
async def test_batch_edge_cases(synthetic_tree_density_dataset, monkeypatch):
    """Verify empty points, unloaded dataset, and raster errors return [0.0] * len(points)."""
    monkeypatch.setattr(cache, "redis_client", None)

    assert await td.get_tree_density_scores_batch([]) == []

    monkeypatch.setattr(td, "_tree_density_dataset", None)
    assert await td.get_tree_density_scores_batch([(38.96, -92.33), (38.97, -92.34)]) == [
        0.0,
        0.0,
    ]

    broken_ds = MagicMock()
    broken_ds.crs = CRS.from_epsg(5070)
    broken_ds.dtypes = ("float32",)
    broken_ds.nodata = -9999.0
    broken_ds.sample.side_effect = RuntimeError("raster read failure")
    monkeypatch.setattr(td, "_tree_density_dataset", broken_ds)

    assert await td.get_tree_density_scores_batch([(38.96, -92.33), (38.97, -92.34)]) == [
        0.0,
        0.0,
    ]


@pytest.mark.asyncio
async def test_batch_does_not_call_window_read(
    synthetic_tree_density_dataset, monkeypatch
):
    """Regression test: get_tree_density_scores_batch must use sample() and never read(1, window=...)."""
    monkeypatch.setattr(cache, "redis_client", None)
    real_ds = synthetic_tree_density_dataset

    class NoReadDatasetProxy:
        def __init__(self, ds):
            self._ds = ds
            self.sample_calls = 0

        @property
        def crs(self):
            return self._ds.crs

        @property
        def dtypes(self):
            return self._ds.dtypes

        @property
        def nodata(self):
            return self._ds.nodata

        def read(self, *args, **kwargs):
            raise AssertionError("get_tree_density_scores_batch must not call dataset.read()")

        def sample(self, *args, **kwargs):
            self.sample_calls += 1
            return self._ds.sample(*args, **kwargs)

    proxy = NoReadDatasetProxy(real_ds)
    monkeypatch.setattr(td, "_tree_density_dataset", proxy)

    points = [
        _pixel_center_latlon(real_ds, 0, 1),
        _pixel_center_latlon(real_ds, 2, 2),
    ]
    scores = await td.get_tree_density_scores_batch(points)

    assert proxy.sample_calls == 1
    assert scores == pytest.approx([0.5, 0.8])


@pytest.mark.asyncio
async def test_batch_redis_caching_mget_and_pipeline(
    synthetic_tree_density_dataset, monkeypatch
):
    """Verify batched Redis mget hits, partial-miss sampling, single pipeline write, TTL, and stats."""
    fake_redis = FakeRedis()
    monkeypatch.setattr(cache, "redis_client", fake_redis)
    cache.cache_stats.reset()

    real_ds = synthetic_tree_density_dataset
    sample_coord_counts = []

    class SpyDatasetProxy:
        def __init__(self, ds):
            self._ds = ds

        @property
        def crs(self):
            return self._ds.crs

        @property
        def dtypes(self):
            return self._ds.dtypes

        @property
        def nodata(self):
            return self._ds.nodata

        def sample(self, xy, *args, **kwargs):
            coords = list(xy)
            sample_coord_counts.append(len(coords))
            return self._ds.sample(coords, *args, **kwargs)

    monkeypatch.setattr(td, "_tree_density_dataset", SpyDatasetProxy(real_ds))

    p0 = _pixel_center_latlon(real_ds, 0, 0)  # 0.0 (test falsy cached float)
    p1 = _pixel_center_latlon(real_ds, 0, 1)  # 0.5
    p2 = _pixel_center_latlon(real_ds, 2, 2)  # 0.8

    # Pre-populate cache for p0 via the same key format used by get_tree_density_score
    p0_key = cache.generate_cache_key("tree_density:get_tree_density_score", p0[0], p0[1])
    fake_redis.store[p0_key] = json.dumps(0.0)

    # First batch call: p0 hits, p1 & p2 miss
    scores1 = await td.get_tree_density_scores_batch([p0, p1, p2])
    assert scores1 == pytest.approx([0.0, 0.5, 0.8])
    assert len(fake_redis.mget_calls) == 1
    assert sample_coord_counts == [2]  # Only misses sampled
    assert len(fake_redis.pipelines) == 1
    assert fake_redis.pipelines[0].entered is True
    assert fake_redis.pipelines[0].exited is True
    assert fake_redis.pipelines[0].executed is True
    assert len(fake_redis.pipelines[0].ops) == 2
    for key, ttl, _val in fake_redis.pipelines[0].ops:
        assert key.startswith("tree_density:")
        assert ttl == td.TREE_DENSITY_CACHE_TTL_SECONDS

    stats = cache.cache_stats.get_stats()
    assert stats["hits"] == 1
    assert stats["misses"] == 2
    assert stats["errors"] == 0

    # Second batch call: all 3 points hit cache, no raster sampling
    scores2 = await td.get_tree_density_scores_batch([p0, p1, p2])
    assert scores2 == scores1
    assert sample_coord_counts == [2]  # No additional sampling calls

    stats_after = cache.cache_stats.get_stats()
    assert stats_after["hits"] == 4
    assert stats_after["misses"] == 2
    assert stats_after["errors"] == 0

    # Repeated warm batch call achieves 100% cache hit rate with 0 extra sampling
    cache.cache_stats.reset()
    scores3 = await td.get_tree_density_scores_batch([p0, p1, p2])
    assert scores3 == scores1
    assert sample_coord_counts == [2]
    warm_stats = cache.cache_stats.get_stats()
    assert warm_stats["hits"] == 3
    assert warm_stats["misses"] == 0
    assert warm_stats["errors"] == 0
    assert warm_stats["hit_rate_percent"] == 100.0


@pytest.mark.asyncio
async def test_batch_redis_decode_error_falls_back_to_sampling(
    synthetic_tree_density_dataset, monkeypatch
):
    """Verify corrupted cached values fall back to raster sampling and are rewritten."""
    fake_redis = FakeRedis()
    monkeypatch.setattr(cache, "redis_client", fake_redis)
    cache.cache_stats.reset()

    real_ds = synthetic_tree_density_dataset
    sample_coord_counts = []

    class SpyDatasetProxy:
        def __init__(self, ds):
            self._ds = ds

        @property
        def crs(self):
            return self._ds.crs

        @property
        def dtypes(self):
            return self._ds.dtypes

        @property
        def nodata(self):
            return self._ds.nodata

        def sample(self, xy, *args, **kwargs):
            coords = list(xy)
            sample_coord_counts.append(len(coords))
            return self._ds.sample(coords, *args, **kwargs)

    monkeypatch.setattr(td, "_tree_density_dataset", SpyDatasetProxy(real_ds))

    p0 = _pixel_center_latlon(real_ds, 0, 0)  # 0.0
    p1 = _pixel_center_latlon(real_ds, 0, 1)  # 0.5
    p0_key = cache.generate_cache_key("tree_density:get_tree_density_score", p0[0], p0[1])
    p1_key = cache.generate_cache_key("tree_density:get_tree_density_score", p1[0], p1[1])
    fake_redis.store[p0_key] = "not-valid-json"
    fake_redis.store[p1_key] = json.dumps(0.5)

    scores = await td.get_tree_density_scores_batch([p0, p1])
    assert scores == pytest.approx([0.0, 0.5])
    assert sample_coord_counts == [1]
    assert fake_redis.store[p0_key] == json.dumps(0.0)
    stats = cache.cache_stats.get_stats()
    assert stats["hits"] == 1
    assert stats["misses"] == 1
    assert stats["errors"] == 1


@pytest.mark.asyncio
async def test_batch_redis_event_loop_mismatch_fallback(
    synthetic_tree_density_dataset, monkeypatch
):
    """Verify _get_redis_client guards against mismatched and closed event loops."""
    ds = synthetic_tree_density_dataset
    p0 = _pixel_center_latlon(ds, 0, 0)  # 0.0
    p1 = _pixel_center_latlon(ds, 0, 1)  # 0.5

    other_loop = asyncio.new_event_loop()
    try:
        # Case 1: managed client bound to a different (open) event loop
        fake_redis = FakeRedis()
        cache.cache_stats.reset()
        monkeypatch.setattr(cache, "redis_client", fake_redis)
        monkeypatch.setattr(cache, "_managed_client", fake_redis)
        monkeypatch.setattr(cache, "_redis_client_loop", other_loop)

        scores = await td.get_tree_density_scores_batch([p0, p1])
        assert scores == pytest.approx([0.0, 0.5])
        assert fake_redis.mget_calls == []
        assert fake_redis.pipelines == []
        assert cache.cache_stats.get_stats()["errors"] == 0
    finally:
        other_loop.close()

    # Case 2: managed client bound to a closed event loop resets cleanly
    fake_redis_closed = FakeRedis()
    cache.cache_stats.reset()
    monkeypatch.setattr(cache, "redis_client", fake_redis_closed)
    monkeypatch.setattr(cache, "_managed_client", fake_redis_closed)
    monkeypatch.setattr(cache, "_redis_client_loop", other_loop)

    scores = await td.get_tree_density_scores_batch([p0, p1])
    assert scores == pytest.approx([0.0, 0.5])
    assert fake_redis_closed.mget_calls == []
    assert fake_redis_closed.pipelines == []
    assert cache.redis_client is None
    assert cache.cache_stats.get_stats()["errors"] == 0


@pytest.mark.asyncio
async def test_batch_redis_outage_fallback(synthetic_tree_density_dataset, monkeypatch):
    """Verify Redis mget and pipeline failures fall back safely without failing the request."""
    ds = synthetic_tree_density_dataset
    p1 = _pixel_center_latlon(ds, 0, 1)  # 0.5

    # Case 1: mget raises
    cache.cache_stats.reset()
    monkeypatch.setattr(cache, "redis_client", FakeRedis(fail_mget=True))
    scores = await td.get_tree_density_scores_batch([p1])
    assert scores == pytest.approx([0.5])
    assert cache.cache_stats.get_stats()["errors"] >= 1

    # Case 2: pipeline execute raises
    cache.cache_stats.reset()
    monkeypatch.setattr(cache, "redis_client", FakeRedis(fail_pipeline=True))
    scores = await td.get_tree_density_scores_batch([p1])
    assert scores == pytest.approx([0.5])
    assert cache.cache_stats.get_stats()["errors"] >= 1


def test_post_api_spots_calls_tree_density_batch_once():
    """Regression test: POST /api/spots invokes get_tree_density_scores_batch once for grid + custom spots."""
    center_lat, center_lon = 38.9634, -92.3293
    fake_custom_spots = [
        {"name": "Inside Spot", "lat": center_lat + 0.01, "lon": center_lon + 0.01},
        {"name": "Outside Spot", "lat": 10.0, "lon": 10.0},
    ]

    async def fake_batch(points):
        return [round(0.1 + 0.001 * i, 6) for i in range(len(points))]

    batch_mock = AsyncMock(side_effect=fake_batch)

    with (
        patch.object(main, "get_tree_density_scores_batch", batch_mock),
        patch.object(main, "get_light_pollution_score", new=AsyncMock(return_value=0.3)),
        patch.object(
            main,
            "get_cloud_cover_for_area",
            new=AsyncMock(side_effect=lambda pts, **kwargs: [0.2] * len(pts)),
        ),
        patch.object(main, "get_cloud_cover", new=AsyncMock(return_value=0.2)),
        patch.object(main, "find_best_stargazing_spots", new=AsyncMock(return_value=[])),
        patch.object(main.locations, "all", return_value=fake_custom_spots),
    ):
        client = TestClient(main.app)
        response = client.post(
            "/api/spots",
            json={
                "latitude": center_lat,
                "longitude": center_lon,
                "radius_miles": 15,
            },
        )

    assert response.status_code == 200
    data = response.json()

    # Must invoke get_tree_density_scores_batch exactly once with grid_points + 1 in-polygon custom spot
    assert batch_mock.await_count == 1
    passed_points = batch_mock.await_args.args[0]
    heatmap_len = len(data["heatmap"])
    assert heatmap_len > 0
    assert len(passed_points) == heatmap_len + 1
    assert passed_points[-1] == (center_lat + 0.01, center_lon + 0.01)

    # Verify custom spot got the last sliced score from the single batch call
    custom_recommended = [
        spot for spot in data["recommended_spots"] if spot["place_type"] == "custom_spot"
    ]
    assert len(custom_recommended) == 1
    assert custom_recommended[0]["name"] == "Inside Spot"
    expected_custom_score = round(0.1 + 0.001 * heatmap_len, 6)
    assert custom_recommended[0]["tree_density_score"] == expected_custom_score


@pytest.mark.asyncio
async def test_tree_density_concurrent_gather_and_lock_mutual_exclusion(
    synthetic_tree_density_dataset, monkeypatch
):
    """Verify concurrent single and batch tree density calls run off the event loop and serialize dataset access."""
    monkeypatch.setattr(cache, "redis_client", None)
    real_ds = synthetic_tree_density_dataset
    loop_thread_id = threading.get_ident()

    class ThreadSafeCheckProxy:
        def __init__(self, ds):
            self._ds = ds
            self._in_use = False
            self._check_lock = threading.Lock()
            self.overlap_detected = False
            self.thread_ids = set()

        @property
        def crs(self):
            return self._ds.crs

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
        def dtypes(self):
            return self._ds.dtypes

        @property
        def nodata(self):
            return self._ds.nodata

        def _enter(self):
            with self._check_lock:
                if self._in_use:
                    self.overlap_detected = True
                self._in_use = True
                self.thread_ids.add(threading.get_ident())

        def _exit(self):
            with self._check_lock:
                self._in_use = False

        def read(self, *args, **kwargs):
            self._enter()
            try:
                time.sleep(0.002)
                return self._ds.read(*args, **kwargs)
            finally:
                self._exit()

        def sample(self, *args, **kwargs):
            self._enter()
            try:
                time.sleep(0.002)
                return list(self._ds.sample(*args, **kwargs))
            finally:
                self._exit()

    proxy = ThreadSafeCheckProxy(real_ds)
    monkeypatch.setattr(td, "_tree_density_dataset", proxy)

    p0 = _pixel_center_latlon(real_ds, 0, 1)  # 75.0 -> 0.5
    p1 = _pixel_center_latlon(real_ds, 1, 0)  # 150.0 -> 1.0
    p2 = _pixel_center_latlon(real_ds, 2, 2)  # 120.0 -> 0.8

    single_tasks = [td.get_tree_density_score(lat, lon) for lat, lon in [p0, p1, p2] * 4]
    batch_tasks = [td.get_tree_density_scores_batch([p0, p1, p2]) for _ in range(4)]

    results = await asyncio.gather(*single_tasks, *batch_tasks)
    single_results = results[: len(single_tasks)]
    batch_results = results[len(single_tasks) :]

    assert proxy.overlap_detected is False
    assert loop_thread_id not in proxy.thread_ids
    assert len(proxy.thread_ids) >= 1
    assert single_results[:3] == pytest.approx([0.5, 1.0, 0.8])
    for batch in batch_results:
        assert batch == pytest.approx([0.5, 1.0, 0.8])


@pytest.mark.asyncio
async def test_tree_density_close_waits_for_active_batch_read(
    synthetic_tree_density_dataset, monkeypatch
):
    """Verify close_tree_density_data waits for an in-flight batch sample and subsequent calls return 0.0."""
    monkeypatch.setattr(cache, "redis_client", None)
    real_ds = synthetic_tree_density_dataset
    read_started = threading.Event()
    allow_read_finish = threading.Event()
    events = []

    class BlockingSampleProxy:
        def __init__(self, ds):
            self._ds = ds
            self.closed = False

        @property
        def crs(self):
            return self._ds.crs

        @property
        def dtypes(self):
            return self._ds.dtypes

        @property
        def nodata(self):
            return self._ds.nodata

        def sample(self, *args, **kwargs):
            read_started.set()
            allow_read_finish.wait(timeout=2.0)
            assert not self.closed, "Dataset was closed while batch sample was in progress"
            vals = list(self._ds.sample(*args, **kwargs))
            events.append("sample_finished")
            return vals

        def close(self):
            self.closed = True
            events.append("closed")

    proxy = BlockingSampleProxy(real_ds)
    monkeypatch.setattr(td, "_tree_density_dataset", proxy)

    p0 = _pixel_center_latlon(real_ds, 0, 1)  # 0.5
    p1 = _pixel_center_latlon(real_ds, 2, 2)  # 0.8
    batch_task = asyncio.create_task(td.get_tree_density_scores_batch([p0, p1]))

    await asyncio.to_thread(read_started.wait, 2.0)
    assert read_started.is_set()

    close_task = asyncio.create_task(asyncio.to_thread(td.close_tree_density_data))
    await asyncio.sleep(0.02)
    assert proxy.closed is False  # Blocked on _tree_density_lock

    allow_read_finish.set()
    scores = await batch_task
    await close_task

    assert events == ["sample_finished", "closed"]
    assert scores == pytest.approx([0.5, 0.8])
    assert td._tree_density_dataset is None

    assert await td.get_tree_density_scores_batch([p0, p1]) == [0.0, 0.0]
    assert await td.get_tree_density_score(*p0) == 0.0


@pytest.mark.asyncio
async def test_tree_density_does_not_block_event_loop(
    synthetic_tree_density_dataset, monkeypatch
):
    """Verify slow single and batch tree density reads do not stall a 10 ms asyncio heartbeat probe."""
    monkeypatch.setattr(cache, "redis_client", None)
    real_ds = synthetic_tree_density_dataset

    class SlowDatasetProxy:
        def __init__(self, ds):
            self._ds = ds

        @property
        def crs(self):
            return self._ds.crs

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
        def dtypes(self):
            return self._ds.dtypes

        @property
        def nodata(self):
            return self._ds.nodata

        def read(self, *args, **kwargs):
            time.sleep(0.12)
            return self._ds.read(*args, **kwargs)

        def sample(self, *args, **kwargs):
            time.sleep(0.12)
            return self._ds.sample(*args, **kwargs)

    monkeypatch.setattr(td, "_tree_density_dataset", SlowDatasetProxy(real_ds))

    p0 = _pixel_center_latlon(real_ds, 0, 1)  # 0.5
    p1 = _pixel_center_latlon(real_ds, 2, 2)  # 0.8

    for coro, expected in [
        (td.get_tree_density_score(*p0), 0.5),
        (td.get_tree_density_scores_batch([p0, p1]), [0.5, 0.8]),
    ]:
        stalls_ms = []
        stop = asyncio.Event()

        async def heartbeat():
            while not stop.is_set():
                t0 = time.perf_counter()
                await asyncio.sleep(0.01)
                stalls_ms.append(max(0.0, (time.perf_counter() - t0 - 0.01) * 1000.0))

        probe = asyncio.create_task(heartbeat())
        await asyncio.sleep(0)
        result = await coro
        stop.set()
        await probe

        assert result == pytest.approx(expected)
        assert len(stalls_ms) >= 5
        assert max(stalls_ms) < 50.0

