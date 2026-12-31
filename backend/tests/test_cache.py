import asyncio
import inspect
import logging
import shlex
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit

import pytest
import redis.asyncio as aioredis
import yaml
from fastapi.testclient import TestClient

import cache
from config import settings
from main import app
from services.cloud_cover import _get_cloud_cover_cached
from services.isochrone import fetch_isochrone_polygon
from services.light_pollution import _get_light_pollution_score_cached
from services.places import _search_nearby_places_impl
from services.tree_density import get_tree_density_score


class FakeAsyncRedis:
    """In-memory async Redis mock supporting optional network RTT delay."""

    def __init__(self, delay_seconds: float = 0.0):
        self.delay_seconds = delay_seconds
        self.store: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.get_calls = 0
        self.setex_calls = 0
        self.ping_calls = 0
        self.closed = False

    async def ping(self):
        self.ping_calls += 1
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        return True

    async def get(self, key: str):
        self.get_calls += 1
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        return self.store.get(key)

    async def setex(self, key: str, ttl: int, value: str):
        self.setex_calls += 1
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        self.store[key] = value
        self.ttls[key] = ttl
        return True

    async def scan_iter(self, match: str = "*"):
        import fnmatch

        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        for key in list(self.store.keys()):
            if fnmatch.fnmatch(key, match):
                yield key

    async def delete(self, *keys: str) -> int:
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        deleted = 0
        for key in keys:
            if key in self.store:
                del self.store[key]
                deleted += 1
        return deleted

    async def info(self) -> dict:
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        return {
            "used_memory_human": "1.25M",
            "connected_clients": 3,
        }

    async def dbsize(self) -> int:
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        return len(self.store)

    async def aclose(self):
        self.closed = True


@pytest.fixture(autouse=True)
def reset_cache_state():
    """Ensure each test starts and ends with clean module-level cache state."""
    original_client = cache.redis_client
    original_managed = cache._managed_client
    original_loop = cache._redis_client_loop

    cache.redis_client = None
    cache._managed_client = None
    cache._redis_client_loop = None
    cache.cache_stats.reset()

    yield

    cache.redis_client = original_client
    cache._managed_client = original_managed
    cache._redis_client_loop = original_loop
    cache.cache_stats.reset()


@pytest.mark.asyncio
async def test_async_cache_hit_miss_ttl_and_serialization():
    fake_redis = FakeAsyncRedis()
    cache.redis_client = fake_redis

    call_count = 0
    ts = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)

    @cache.cache_response(ttl_seconds=120, prefix="unit")
    async def sample_lookup(lat: float, lon: float):
        nonlocal call_count
        call_count += 1
        return {"lat": lat, "lon": lon, "ts": ts}

    first = await sample_lookup(38.9, -92.3)
    second = await sample_lookup(38.9, -92.3)

    assert call_count == 1
    assert first["lat"] == 38.9
    # Second call comes from JSON cache where datetime was serialized with default=str
    assert second == {"lat": 38.9, "lon": -92.3, "ts": str(ts)}

    expected_key = cache.generate_cache_key("unit:sample_lookup", 38.9, -92.3)
    assert expected_key in fake_redis.store
    assert fake_redis.ttls[expected_key] == 120

    stats = cache.cache_stats.get_stats()
    assert stats["hits"] == 1
    assert stats["misses"] == 1
    assert stats["errors"] == 0
    assert stats["by_function"]["sample_lookup"] == {"hits": 1, "misses": 1}


@pytest.mark.asyncio
async def test_async_cache_fail_open_on_get_and_setex_errors():
    failing_get = AsyncMock()
    failing_get.get.side_effect = aioredis.ConnectionError("redis down")
    cache.redis_client = failing_get

    calls = 0

    @cache.cache_response(ttl_seconds=60, prefix="fail_open")
    async def compute(x: int) -> int:
        nonlocal calls
        calls += 1
        return x * 2

    assert await compute(5) == 10
    assert calls == 1
    assert cache.cache_stats.get_stats()["errors"] == 1

    failing_set = AsyncMock()
    failing_set.get.return_value = None
    failing_set.setex.side_effect = aioredis.TimeoutError("write timeout")
    cache.redis_client = failing_set

    assert await compute(7) == 14
    assert calls == 2
    assert cache.cache_stats.get_stats()["errors"] == 2
    assert cache.cache_stats.get_stats()["misses"] == 1


@pytest.mark.asyncio
async def test_async_cache_propagates_function_exception_without_caching():
    fake_redis = FakeAsyncRedis()
    cache.redis_client = fake_redis

    calls = 0

    @cache.cache_response(ttl_seconds=60, prefix="err_prop")
    async def flaky():
        nonlocal calls
        calls += 1
        raise ValueError("upstream failed")

    with pytest.raises(ValueError, match="upstream failed"):
        await flaky()

    assert calls == 1
    assert fake_redis.store == {}
    assert cache.cache_stats.get_stats()["errors"] == 0


def test_disconnected_fallback_without_lifespan(monkeypatch):
    """TestClient(app) without lifespan leaves redis_client=None and serves uncached responses."""
    monkeypatch.setattr(settings, "enable_debug_endpoints", True)
    client = TestClient(app)

    health_resp = client.get("/health")
    assert health_resp.status_code == 200
    assert health_resp.json() == {"status": "healthy"}

    stats_resp = client.get("/cache/stats")
    assert stats_resp.status_code == 200
    data = stats_resp.json()
    assert "cache_performance" in data
    assert data["redis"] == {"status": "disconnected"}


def test_fastapi_lifespan_initializes_and_closes_redis(monkeypatch):
    monkeypatch.setattr(settings, "enable_debug_endpoints", True)
    fake_redis = FakeAsyncRedis()

    with (
        patch("cache.aioredis.from_url", return_value=fake_redis),
        patch("main.db.close"),
    ):
        with TestClient(app) as client:
            assert fake_redis.ping_calls == 1
            assert cache.redis_client is fake_redis

            stats_resp = client.get("/cache/stats")
            assert stats_resp.status_code == 200
            data = stats_resp.json()
            assert data["redis"] == {
                "status": "connected",
                "used_memory": "1.25M",
                "connected_clients": 3,
                "total_keys": 0,
            }

    assert fake_redis.closed is True
    assert cache.redis_client is None


@pytest.mark.asyncio
async def test_init_redis_connection_failure_falls_back_cleanly():
    failing_client = AsyncMock()
    failing_client.ping.side_effect = aioredis.ConnectionError("connection refused")
    failing_client.aclose = AsyncMock()

    with patch("cache.aioredis.from_url", return_value=failing_client):
        result = await cache.init_redis()

    assert result is None
    assert cache.redis_client is None
    failing_client.aclose.assert_awaited_once()


def test_multi_event_loop_safety():
    """A managed client from a closed event loop must not raise RuntimeError in a later loop."""
    fake_redis = FakeAsyncRedis()

    with patch("cache.aioredis.from_url", return_value=fake_redis):
        # Loop 1 initializes Redis and exits without calling close_redis()
        asyncio.run(cache.init_redis())
        assert cache.redis_client is fake_redis

    # Loop 2 must detect the closed loop, reset the client, and fall back cleanly
    @cache.cache_response(ttl_seconds=60, prefix="loop_test")
    async def get_value() -> str:
        return "ok"

    async def run_in_new_loop():
        val = await get_value()
        stats = await cache.get_cache_stats()
        return val, stats

    value, stats = asyncio.run(run_in_new_loop())
    assert value == "ok"
    assert stats["redis"] == {"status": "disconnected"}
    assert cache.redis_client is None


@pytest.mark.asyncio
async def test_get_cache_stats_connected_disconnected_and_error():
    disconnected = await cache.get_cache_stats()
    assert set(disconnected.keys()) == {"cache_performance", "redis"}
    assert disconnected["redis"] == {"status": "disconnected"}

    fake_redis = FakeAsyncRedis()
    fake_redis.store["k1"] = "1"
    fake_redis.store["k2"] = "2"
    cache.redis_client = fake_redis

    connected = await cache.get_cache_stats()
    assert connected["redis"] == {
        "status": "connected",
        "used_memory": "1.25M",
        "connected_clients": 3,
        "total_keys": 2,
    }

    error_client = AsyncMock()
    error_client.info.side_effect = aioredis.ConnectionError("boom")
    cache.redis_client = error_client

    errored = await cache.get_cache_stats()
    assert errored["redis"]["status"] == "error"
    assert errored["redis"]["message"] == "Unable to retrieve cache stats"
    assert "boom" not in errored["redis"]["message"]


@pytest.mark.asyncio
async def test_invalidate_cache_async():
    # Disconnected returns 0
    assert await cache.invalidate_cache("light_pollution:*") == 0

    fake_redis = FakeAsyncRedis()
    fake_redis.store["light_pollution:a"] = "0.1"
    fake_redis.store["light_pollution:b"] = "0.2"
    fake_redis.store["places:c"] = "[]"
    cache.redis_client = fake_redis

    deleted = await cache.invalidate_cache("light_pollution:*")
    assert deleted == 2
    assert list(fake_redis.store.keys()) == ["places:c"]

    # No matching keys returns 0
    assert await cache.invalidate_cache("nonexistent:*") == 0


def test_sync_wrapper_raises_clear_error():
    @cache.cache_response(ttl_seconds=60, prefix="sync_test")
    def sync_func(x: int) -> int:
        return x + 1

    with pytest.raises(RuntimeError, match="redis.asyncio"):
        sync_func(1)


@pytest.mark.asyncio
async def test_all_five_decorated_services_are_async_and_use_non_blocking_cache():
    decorated_services = [
        _get_light_pollution_score_cached,
        get_tree_density_score,
        _search_nearby_places_impl,
        fetch_isochrone_polygon,
        _get_cloud_cover_cached,
    ]
    for fn in decorated_services:
        assert inspect.iscoroutinefunction(fn), f"{fn.__name__} must be an async coroutine"

    fake_redis = FakeAsyncRedis()
    cache.redis_client = fake_redis

    lp1 = await _get_light_pollution_score_cached(38.96, -92.33)
    lp2 = await _get_light_pollution_score_cached(38.96, -92.33)
    assert lp1 == lp2
    assert fake_redis.get_calls == 2
    assert fake_redis.setex_calls == 1

    td1 = await get_tree_density_score(38.96, -92.33)
    td2 = await get_tree_density_score(38.96, -92.33)
    assert td1 == td2
    assert fake_redis.get_calls == 4
    assert fake_redis.setex_calls == 2


async def _measure_heartbeat_stall(work_factory, interval: float = 0.01) -> tuple[float, int]:
    """Run a periodic asyncio heartbeat concurrently with work_factory() and return (max_stall_ms, ticks)."""
    max_stall_ms = 0.0
    ticks = 0
    stop = False

    async def heartbeat():
        nonlocal max_stall_ms, ticks
        last = time.perf_counter()
        while not stop:
            await asyncio.sleep(interval)
            now = time.perf_counter()
            stall_ms = max(0.0, (now - last - interval) * 1000.0)
            if stall_ms > max_stall_ms:
                max_stall_ms = stall_ms
            ticks += 1
            last = now

    hb_task = asyncio.create_task(heartbeat())
    await asyncio.sleep(interval * 1.5)
    await work_factory()
    stop = True
    await hb_task
    return max_stall_ms, ticks


@pytest.mark.asyncio
async def test_concurrent_heartbeat_no_event_loop_stall_regression():
    """
    Regression test: 100 concurrent cached calls backed by a 1 ms delayed async Redis mock
    must not stall a 10 ms asyncio heartbeat task, whereas a blocking Redis call stalls it.
    """
    async_redis = FakeAsyncRedis(delay_seconds=0.001)
    cache.redis_client = async_redis

    @cache.cache_response(ttl_seconds=60, prefix="concurrency")
    async def cached_point(idx: int) -> int:
        return idx

    async_stall_ms, async_ticks = await _measure_heartbeat_stall(
        lambda: asyncio.gather(*(cached_point(i) for i in range(100))),
        interval=0.01,
    )

    assert async_redis.get_calls == 100
    assert async_redis.setex_calls == 100
    assert async_ticks >= 1
    assert async_stall_ms < 20.0, f"Event loop stalled for {async_stall_ms:.2f} ms with async Redis"

    # Prove that a blocking mock (like synchronous redis.Redis with 1 ms RTT) fails this threshold
    class BlockingRedisMock:
        async def get(self, key: str):
            time.sleep(0.001)
            return None

        async def setex(self, key: str, ttl: int, value: str):
            time.sleep(0.001)
            return True

    cache.redis_client = BlockingRedisMock()
    blocking_stall_ms, _ = await _measure_heartbeat_stall(
        lambda: asyncio.gather(*(cached_point(i + 1000) for i in range(100))),
        interval=0.01,
    )

    assert blocking_stall_ms > 100.0, (
        f"Expected blocking mock to stall event loop > 100 ms, got {blocking_stall_ms:.2f} ms"
    )


def test_docker_compose_redis_binds_loopback_and_requires_auth():
    """Verify docker-compose.yml binds Redis exclusively to 127.0.0.1 and enables --requirepass."""
    compose_path = Path(__file__).resolve().parents[2] / "docker-compose.yml"
    compose_data = yaml.safe_load(compose_path.read_text(encoding="utf-8"))

    redis_service = compose_data["services"]["redis"]

    ports = redis_service.get("ports", [])
    assert ports, "Redis service must declare explicit port bindings"
    for port in ports:
        if isinstance(port, str):
            assert port.startswith("127.0.0.1:"), (
                f"Redis port mapping {port!r} must bind exclusively to 127.0.0.1"
            )
        elif isinstance(port, dict):
            assert port.get("host_ip") == "127.0.0.1", (
                f"Redis port mapping {port!r} must set host_ip to 127.0.0.1"
            )
        else:
            pytest.fail(f"Unexpected port mapping format: {port!r}")

    command = redis_service.get("command")
    assert command, "Redis service must specify a command with authentication enabled"
    tokens = shlex.split(command) if isinstance(command, str) else list(command)
    assert "--requirepass" in tokens, "Redis command must include --requirepass"
    requirepass_idx = tokens.index("--requirepass")
    assert requirepass_idx + 1 < len(tokens), "--requirepass must be followed by a password value"
    password_arg = tokens[requirepass_idx + 1]
    assert "REDIS_PASSWORD" in password_arg and ":?" in password_arg, (
        f"--requirepass argument {password_arg!r} must require REDIS_PASSWORD to be set"
    )


def test_env_example_documents_authenticated_redis_url():
    """Verify backend/.env.example documents an authenticated REDIS_URL."""
    env_example_path = Path(__file__).resolve().parents[1] / ".env.example"
    redis_url_value = None
    for line in env_example_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("REDIS_URL="):
            redis_url_value = stripped.split("=", 1)[1].strip()
            break

    assert redis_url_value is not None, "REDIS_URL must be documented in backend/.env.example"
    parsed = urlsplit(redis_url_value)
    assert parsed.scheme in {"redis", "rediss"}
    assert parsed.password, "REDIS_URL in backend/.env.example must include password credentials"


@pytest.mark.asyncio
async def test_init_redis_authentication_error_falls_back_without_leaking_password(
    caplog, capsys
):
    secret_password = "super_secret_redis_pw_123"
    failing_client = AsyncMock()
    failing_client.ping.side_effect = aioredis.AuthenticationError(
        f"NOAUTH Authentication required ({secret_password})"
    )
    failing_client.aclose = AsyncMock()

    with (
        caplog.at_level(logging.WARNING, logger="cache"),
        patch.object(cache.settings, "redis_url", f"redis://:{secret_password}@localhost:6379/0"),
        patch("cache.aioredis.from_url", return_value=failing_client),
    ):
        result = await cache.init_redis()

    assert result is None
    assert cache.redis_client is None
    failing_client.aclose.assert_awaited_once()

    stdout = capsys.readouterr().out
    assert "authentication failed" in caplog.text.lower()
    assert "authentication failed" in stdout.lower()
    assert secret_password not in caplog.text
    assert secret_password not in stdout


@pytest.mark.asyncio
async def test_init_redis_redacts_credentials_from_error_logs(caplog, capsys):
    secret_password = "my_secret_conn_pw_456"
    failing_client = AsyncMock()
    failing_client.ping.side_effect = aioredis.ConnectionError(
        f"Error connecting to redis://:{secret_password}@localhost:6379/0"
    )
    failing_client.aclose = AsyncMock()

    with (
        caplog.at_level(logging.WARNING, logger="cache"),
        patch.object(cache.settings, "redis_url", f"redis://:{secret_password}@localhost:6379/0"),
        patch("cache.aioredis.from_url", return_value=failing_client),
    ):
        result = await cache.init_redis()

    assert result is None
    assert cache.redis_client is None
    failing_client.aclose.assert_awaited_once()

    stdout = capsys.readouterr().out
    assert secret_password not in caplog.text
    assert secret_password not in stdout
    assert "***" in caplog.text
    assert "***" in stdout
