from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from tinydb import TinyDB
from tinydb.storages import MemoryStorage

import main
from services.conversion_utils import relative_weight
from services.isochrone import get_radius_polygon
from services.places import calculate_stargazing_score


@pytest.fixture
def isolated_custom_spots_env(monkeypatch):
    """Isolate TinyDB storage, rate limit state, and settings for each test."""
    mem_db = TinyDB(storage=MemoryStorage)
    mem_locations = mem_db.table("locations")
    monkeypatch.setattr(main, "locations", mem_locations)
    monkeypatch.setattr(main.settings, "custom_spot_write_token", "test-secret-token")
    monkeypatch.setattr(main.settings, "custom_spot_max_records", 100)
    monkeypatch.setattr(main.settings, "custom_spot_rate_limit_max_requests", 10)
    monkeypatch.setattr(main.settings, "custom_spot_rate_limit_window_seconds", 60)
    main._in_memory_rate_limits.clear()
    yield mem_locations
    main._in_memory_rate_limits.clear()
    mem_db.close()


class TestCustomSpotWriteAuthAndDeleteRemoval:
    def test_unauthenticated_post_rejected_when_token_configured(self, isolated_custom_spots_env):
        client = TestClient(main.app)
        response = client.post(
            "/api/spots/custom",
            json={"lat": 38.95, "lon": -92.33, "name": "inert-audit-marker-0"},
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED
        assert isolated_custom_spots_env.all() == []

    def test_unauthenticated_post_fails_closed_when_token_unset(
        self, isolated_custom_spots_env, monkeypatch
    ):
        monkeypatch.setattr(main.settings, "custom_spot_write_token", None)
        client = TestClient(main.app)
        response = client.post(
            "/api/spots/custom",
            json={"lat": 38.95, "lon": -92.33, "name": "inert-audit-marker-0"},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert isolated_custom_spots_env.all() == []

    def test_invalid_bearer_token_rejected(self, isolated_custom_spots_env):
        client = TestClient(main.app)
        response = client.post(
            "/api/spots/custom",
            headers={"Authorization": "Bearer wrong-token"},
            json={"lat": 38.95, "lon": -92.33, "name": "Dark Sky Meadow"},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert isolated_custom_spots_env.all() == []

    def test_valid_bearer_token_creates_single_record_with_201(self, isolated_custom_spots_env):
        isolated_custom_spots_env.insert({"name": "Existing Spot", "lat": 39.0, "lon": -92.0})
        client = TestClient(main.app)

        response = client.post(
            "/api/spots/custom",
            headers={"Authorization": "Bearer test-secret-token"},
            json={"lat": 38.95, "lon": -92.33, "name": "  Dark Sky Ridge  "},
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert response.json() == {
            "name": "Dark Sky Ridge",
            "lat": 38.95,
            "lon": -92.33,
        }
        # Confirm it did not dump all existing records
        assert isinstance(response.json(), dict)
        assert len(isolated_custom_spots_env.all()) == 2

    def test_valid_custom_header_token_accepted(self, isolated_custom_spots_env):
        client = TestClient(main.app)
        response = client.post(
            "/api/spots/custom",
            headers={"X-Custom-Spot-Token": "test-secret-token"},
            json={"lat": 38.95, "lon": -92.33, "name": "Starlight Hill"},
        )
        assert response.status_code == status.HTTP_201_CREATED
        assert response.json()["name"] == "Starlight Hill"

    def test_debug_delete_endpoint_removed(self, isolated_custom_spots_env):
        isolated_custom_spots_env.insert({"name": "Keep Me", "lat": 38.95, "lon": -92.33})
        client = TestClient(main.app)
        response = client.delete("/api/spots/custom")
        assert response.status_code in (
            status.HTTP_404_NOT_FOUND,
            status.HTTP_405_METHOD_NOT_ALLOWED,
        )
        assert len(isolated_custom_spots_env.all()) == 1


class TestCustomSpotSchemaValidation:
    @pytest.mark.parametrize(
        "payload",
        [
            {"lat": 999.0, "lon": -999.0, "name": "inert-oversized-" + "A" * 5000},
            {"lat": 90.01, "lon": 0.0, "name": "North of pole"},
            {"lat": -90.01, "lon": 0.0, "name": "South of pole"},
            {"lat": 0.0, "lon": 180.01, "name": "Past antimeridian"},
            {"lat": 0.0, "lon": -180.01, "name": "Before antimeridian"},
            {"lat": 38.95, "lon": -92.33, "name": ""},
            {"lat": 38.95, "lon": -92.33, "name": "     "},
            {"lat": 38.95, "lon": -92.33, "name": "A" * 101},
        ],
    )
    def test_invalid_inputs_rejected_with_422(self, isolated_custom_spots_env, payload):
        client = TestClient(main.app)
        response = client.post(
            "/api/spots/custom",
            headers={"Authorization": "Bearer test-secret-token"},
            json=payload,
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        assert isolated_custom_spots_env.all() == []

    @pytest.mark.parametrize(
        "raw_body",
        [
            '{"lat": NaN, "lon": -92.33, "name": "NaN Lat"}',
            '{"lat": 38.95, "lon": Infinity, "name": "Inf Lon"}',
            '{"lat": -Infinity, "lon": -92.33, "name": "NegInf Lat"}',
        ],
    )
    def test_nan_and_inf_coordinates_rejected_with_422(self, isolated_custom_spots_env, raw_body):
        client = TestClient(main.app)
        response = client.post(
            "/api/spots/custom",
            headers={
                "Authorization": "Bearer test-secret-token",
                "Content-Type": "application/json",
            },
            content=raw_body,
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        assert isolated_custom_spots_env.all() == []


class TestCustomSpotStorageCapAndRateLimiting:
    def test_storage_cap_rejects_excess_records(self, isolated_custom_spots_env, monkeypatch):
        monkeypatch.setattr(main.settings, "custom_spot_max_records", 2)
        client = TestClient(main.app)
        headers = {"Authorization": "Bearer test-secret-token"}

        for i in range(2):
            resp = client.post(
                "/api/spots/custom",
                headers=headers,
                json={"lat": 38.95, "lon": -92.33, "name": f"Spot {i}"},
            )
            assert resp.status_code == status.HTTP_201_CREATED

        blocked = client.post(
            "/api/spots/custom",
            headers=headers,
            json={"lat": 38.95, "lon": -92.33, "name": "Spot 2"},
        )
        assert blocked.status_code == status.HTTP_409_CONFLICT
        assert len(isolated_custom_spots_env.all()) == 2

    def test_in_memory_rate_limit_enforced_when_redis_unavailable(
        self, isolated_custom_spots_env, monkeypatch
    ):
        monkeypatch.setattr(main.settings, "custom_spot_rate_limit_max_requests", 2)
        monkeypatch.setattr(main.settings, "custom_spot_rate_limit_window_seconds", 60)
        client = TestClient(main.app)
        headers = {"Authorization": "Bearer test-secret-token"}

        with patch.object(main, "_get_redis_client", return_value=None):
            r1 = client.post(
                "/api/spots/custom",
                headers=headers,
                json={"lat": 38.95, "lon": -92.33, "name": "Spot 1"},
            )
            r2 = client.post(
                "/api/spots/custom",
                headers=headers,
                json={"lat": 38.95, "lon": -92.33, "name": "Spot 2"},
            )
            r3 = client.post(
                "/api/spots/custom",
                headers=headers,
                json={"lat": 38.95, "lon": -92.33, "name": "Spot 3"},
            )

        assert r1.status_code == status.HTTP_201_CREATED
        assert r2.status_code == status.HTTP_201_CREATED
        assert r3.status_code == status.HTTP_429_TOO_MANY_REQUESTS
        assert len(isolated_custom_spots_env.all()) == 2

    def test_rate_limit_falls_back_cleanly_on_redis_error(
        self, isolated_custom_spots_env, monkeypatch
    ):
        monkeypatch.setattr(main.settings, "custom_spot_rate_limit_max_requests", 1)
        failing_redis = MagicMock()
        failing_redis.incr = AsyncMock(side_effect=RuntimeError("redis down"))
        client = TestClient(main.app)
        headers = {"Authorization": "Bearer test-secret-token"}

        with patch.object(main, "_get_redis_client", return_value=failing_redis):
            r1 = client.post(
                "/api/spots/custom",
                headers=headers,
                json={"lat": 38.95, "lon": -92.33, "name": "Spot 1"},
            )
            r2 = client.post(
                "/api/spots/custom",
                headers=headers,
                json={"lat": 38.95, "lon": -92.33, "name": "Spot 2"},
            )

        assert r1.status_code == status.HTTP_201_CREATED
        assert r2.status_code == status.HTTP_429_TOO_MANY_REQUESTS


class TestPostSpotsCustomFanoutAndScoring:
    def test_caps_custom_spot_fanout_and_skips_malformed_legacy_records(
        self, isolated_custom_spots_env
    ):
        center_lat, center_lon = 38.95, -92.33
        polygon = get_radius_polygon(center_lat, center_lon, 5.0)
        grid_points = [(38.95, -92.33), (38.96, -92.32)]

        # Seed malformed / oversized legacy records plus 15 valid custom spots inside polygon
        legacy_and_valid_spots = [
            {"lat": 999.0, "lon": -999.0, "name": "Out of bounds"},
            {"lat": float("nan"), "lon": -92.33, "name": "NaN lat"},
            {"lat": 38.95, "lon": -92.33, "name": "A" * 5000},
            {"lat": 38.95, "lon": -92.33, "name": "   "},
            {"lat": "38.95", "lon": -92.33, "name": "String lat"},
            {"lat": True, "lon": -92.33, "name": "Bool lat"},
            {"name": "Missing coords"},
            *[
                {
                    "lat": center_lat + (i * 0.001),
                    "lon": center_lon + (i * 0.001),
                    "name": f"inert-audit-marker-{i}",
                }
                for i in range(15)
            ],
        ]
        for rec in legacy_and_valid_spots:
            isolated_custom_spots_env.insert(rec)

        pollution_calls: list[tuple[float, float]] = []
        tree_batch_sizes: list[int] = []
        cloud_cover_calls: list[tuple[float, float]] = []

        async def mock_pollution(lat, lon):
            pollution_calls.append((lat, lon))
            return 0.25

        async def mock_tree_batch(points):
            tree_batch_sizes.append(len(points))
            return [0.2 for _ in points]

        # Return None for grid cloud covers to exercise fallback get_cloud_cover path
        async def mock_cloud_area(points, sample_strategy="sparse"):
            return [None for _ in points]

        async def mock_cloud_cover(lat, lon):
            cloud_cover_calls.append((lat, lon))
            return 10.0

        async def mock_best_spots(*args, **kwargs):
            return []

        with (
            patch.object(main, "get_search_area", return_value=polygon),
            patch.object(main, "generate_grid_points", return_value=grid_points),
            patch.object(main, "get_light_pollution_score", side_effect=mock_pollution),
            patch.object(main, "get_tree_density_scores_batch", side_effect=mock_tree_batch),
            patch.object(main, "get_cloud_cover_for_area", side_effect=mock_cloud_area),
            patch.object(main, "get_cloud_cover", side_effect=mock_cloud_cover),
            patch.object(main, "find_best_stargazing_spots", side_effect=mock_best_spots),
        ):
            client = TestClient(main.app)
            response = client.post(
                "/api/spots",
                json={
                    "latitude": center_lat,
                    "longitude": center_lon,
                    "radius_miles": 5,
                    "pollution_weight": 60,
                    "cloud_weight": 30,
                    "tree_weight": 10,
                },
            )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()

        cap = main.MAX_CUSTOM_SPOTS_PER_SEARCH
        assert cap == 10
        assert len(data["recommended_spots"]) == cap
        assert len(cloud_cover_calls) == cap
        assert len(pollution_calls) == len(grid_points) + cap
        assert tree_batch_sizes == [len(grid_points) + cap]

        expected_score = calculate_stargazing_score(
            0.25,
            10.0,
            0.2,
            pollution_weight=relative_weight(60, 30, 10),
            cloud_weight=relative_weight(30, 60, 10),
            tree_weight=relative_weight(10, 60, 30),
        )
        for idx, spot in enumerate(data["recommended_spots"]):
            assert spot["name"] == f"inert-audit-marker-{idx}"
            assert spot["stargazing_score"] == pytest.approx(expected_score)
