import asyncio
from unittest.mock import MagicMock, patch

import pytest
from fastapi import status
from fastapi.testclient import TestClient

import main
from services.cloud_cover_strategy import (
    _interpolate_cloud_cover,
    interpolate_cloud_cover_for_points,
)
from services.isochrone import get_radius_polygon
from services.places import calculate_stargazing_score


class TestInterpolateCloudCoverForPoints:
    def test_nearest_neighbor_matches_interpolate_cloud_cover(self):
        sample_points = [(38.9, -92.3), (39.0, -92.4), (39.1, -92.2)]
        sample_clouds = [10.0, 50.0, 90.0]
        targets = [(38.91, -92.31), (39.02, -92.39), (39.09, -92.21)]

        result = interpolate_cloud_cover_for_points(targets, sample_points, sample_clouds)
        expected = [
            _interpolate_cloud_cover(lat, lon, sample_points, sample_clouds)
            for lat, lon in targets
        ]
        assert result == expected == [10.0, 50.0, 90.0]

    def test_skips_none_samples(self):
        sample_points = [(38.9, -92.3), (39.0, -92.4)]
        sample_clouds = [None, 42.0]
        targets = [(38.9, -92.3), (39.0, -92.4)]

        result = interpolate_cloud_cover_for_points(targets, sample_points, sample_clouds)
        assert result == [42.0, 42.0]

    def test_returns_nones_when_no_valid_samples(self):
        targets = [(38.9, -92.3), (39.0, -92.4)]
        assert interpolate_cloud_cover_for_points(targets, [(38.9, -92.3)], [None]) == [None, None]
        assert interpolate_cloud_cover_for_points(targets, [], []) == [None, None]

    def test_returns_empty_for_empty_targets(self):
        assert interpolate_cloud_cover_for_points([], [(38.9, -92.3)], [20.0]) == []


def test_grid_stages_execute_concurrently():
    """
    Deterministically verifies that light pollution, tree density, and cloud cover
    stages are launched concurrently in a single asyncio.gather call.
    Fails immediately (via timeout) if any stage awaits sequentially after another.
    """
    center_lat, center_lon = 38.9634, -92.3293
    polygon = get_radius_polygon(center_lat, center_lon, 5.0)
    grid_points = [(38.96, -92.33), (38.97, -92.32)]

    started_stages: set[str] = set()
    all_three_started = asyncio.Event()

    async def mark_and_wait(stage_name: str):
        started_stages.add(stage_name)
        if len(started_stages) == 3:
            all_three_started.set()
        await asyncio.wait_for(all_three_started.wait(), timeout=1.0)

    async def mock_pollution(lat, lon):
        await mark_and_wait("pollution")
        return 0.3

    async def mock_tree_batch(points):
        await mark_and_wait("tree")
        return [0.2 for _ in points]

    async def mock_cloud_area(points, sample_strategy="sparse"):
        await mark_and_wait("cloud")
        return [15.0 for _ in points]

    async def mock_best_spots(*args, **kwargs):
        return []

    mock_locations = MagicMock()
    mock_locations.all.return_value = []

    with (
        patch.object(main, "locations", mock_locations),
        patch.object(main, "get_search_area", return_value=polygon),
        patch.object(main, "generate_grid_points", return_value=grid_points),
        patch.object(main, "get_light_pollution_score", side_effect=mock_pollution),
        patch.object(main, "get_tree_density_scores_batch", side_effect=mock_tree_batch),
        patch.object(main, "get_cloud_cover_for_area", side_effect=mock_cloud_area),
        patch.object(main, "find_best_stargazing_spots", side_effect=mock_best_spots),
    ):
        client = TestClient(main.app)
        response = client.post(
            "/api/spots",
            json={"latitude": center_lat, "longitude": center_lon, "radius_miles": 5},
        )

    assert response.status_code == status.HTTP_200_OK
    assert started_stages == {"pollution", "tree", "cloud"}


def test_custom_spots_run_concurrently_and_reuse_interpolated_cloud_cover():
    """
    Verifies that:
    1. All custom-spot light pollution lookups run concurrently (fails if sequential).
    2. Direct get_cloud_cover is NOT called when valid grid cloud covers exist.
    3. Each custom spot gets nearest-neighbor interpolated cloud cover from grid_points.
    4. Exact response ordering, custom spot fields, and calculate_stargazing_score args are preserved.
    """
    center_lat, center_lon = 38.9634, -92.3293
    polygon = get_radius_polygon(center_lat, center_lon, 10.0)
    grid_points = [
        (38.95, -92.35),
        (38.97, -92.31),
        (38.99, -92.33),
    ]
    grid_clouds = [10.0, 40.0, 80.0]

    custom_spots = [
        {"name": "Spot Alpha", "lat": 38.951, "lon": -92.349},   # nearest to grid[0] -> 10.0
        {"name": "Spot Beta", "lat": 38.971, "lon": -92.311},    # nearest to grid[1] -> 40.0
        {"name": "Spot Gamma", "lat": 38.989, "lon": -92.331},   # nearest to grid[2] -> 80.0
        {"name": "Spot Delta", "lat": 38.952, "lon": -92.348},   # nearest to grid[0] -> 10.0
        {"name": "Spot Epsilon", "lat": 38.972, "lon": -92.312}, # nearest to grid[1] -> 40.0
        {"name": "Outside Spot", "lat": 45.0, "lon": -100.0},    # outside polygon
    ]
    in_polygon_coords = [(s["lat"], s["lon"]) for s in custom_spots[:5]]
    pollution_by_coord = {
        (38.95, -92.35): 0.2,
        (38.97, -92.31): 0.4,
        (38.99, -92.33): 0.6,
        (38.951, -92.349): 0.11,
        (38.971, -92.311): 0.22,
        (38.989, -92.331): 0.33,
        (38.952, -92.348): 0.44,
        (38.972, -92.312): 0.55,
    }

    custom_started = 0
    all_custom_started = asyncio.Event()

    async def mock_pollution(lat, lon):
        nonlocal custom_started
        if (lat, lon) in in_polygon_coords:
            custom_started += 1
            if custom_started == len(in_polygon_coords):
                all_custom_started.set()
            await asyncio.wait_for(all_custom_started.wait(), timeout=1.0)
        return pollution_by_coord[(lat, lon)]

    async def mock_tree_batch(points):
        return [round(0.1 * (idx + 1), 2) for idx in range(len(points))]

    async def mock_cloud_area(points, sample_strategy="sparse"):
        return list(grid_clouds)

    direct_cloud_cover_mock = MagicMock(
        side_effect=AssertionError("get_cloud_cover should not be called when grid samples exist")
    )

    best_spot_fixture = [
        {
            "name": "Recommended Park",
            "lat": 38.95,
            "lon": -92.35,
            "pollution_score": 0.2,
            "cloud_cover": 10.0,
            "tree_density_score": 0.1,
            "stargazing_score": 0.85,
            "place_type": "park",
            "rating": 4.7,
            "address": "123 Star Rd",
            "place_id": "place-1",
        }
    ]

    async def mock_best_spots(*args, **kwargs):
        return best_spot_fixture

    mock_locations = MagicMock()
    mock_locations.all.return_value = custom_spots

    with (
        patch.object(main, "locations", mock_locations),
        patch.object(main, "get_search_area", return_value=polygon),
        patch.object(main, "generate_grid_points", return_value=grid_points),
        patch.object(main, "get_light_pollution_score", side_effect=mock_pollution),
        patch.object(main, "get_tree_density_scores_batch", side_effect=mock_tree_batch),
        patch.object(main, "get_cloud_cover_for_area", side_effect=mock_cloud_area),
        patch.object(main, "get_cloud_cover", direct_cloud_cover_mock),
        patch.object(main, "find_best_stargazing_spots", side_effect=mock_best_spots),
    ):
        client = TestClient(main.app)
        response = client.post(
            "/api/spots",
            json={"latitude": center_lat, "longitude": center_lon, "radius_miles": 10},
        )

    assert response.status_code == status.HTTP_200_OK
    assert direct_cloud_cover_mock.call_count == 0
    assert custom_started == 5

    data = response.json()
    # Heatmap preserves exact grid_points order
    assert [(p["lat"], p["lon"]) for p in data["heatmap"]] == grid_points

    # Recommended spots: best_spots first, then custom spots in exact order
    recommended = data["recommended_spots"]
    assert [s["name"] for s in recommended] == [
        "Recommended Park",
        "Spot Alpha",
        "Spot Beta",
        "Spot Gamma",
        "Spot Delta",
        "Spot Epsilon",
    ]

    expected_clouds = [10.0, 40.0, 80.0, 10.0, 40.0]
    for idx, spot in enumerate(recommended[1:]):
        expected_pollution = pollution_by_coord[in_polygon_coords[idx]]
        expected_tree = round(0.1 * (len(grid_points) + idx + 1), 2)
        expected_cloud = expected_clouds[idx]
        expected_score = calculate_stargazing_score(
            expected_pollution,
            expected_cloud,
            expected_tree,
            pollution_weight=0.5,
            cloud_weight=0.25,
            tree_weight=0.25,
        )
        assert spot["pollution_score"] == expected_pollution
        assert spot["cloud_cover"] == expected_cloud
        assert spot["tree_density_score"] == expected_tree
        assert spot["stargazing_score"] == pytest.approx(expected_score)
        assert spot["place_type"] == "custom_spot"
        assert spot["rating"] is None
        assert spot["address"] == "N/A"
        assert spot["google_place_id"] == "N/A"


def test_custom_spots_fallback_bounded_concurrent_cloud_cover_when_grid_has_no_valid_samples():
    """
    When all grid cloud-cover samples are None, custom spots fall back to bounded
    concurrent get_cloud_cover calls without exceeding MAX_CUSTOM_SPOT_CLOUD_CONCURRENCY.
    """
    center_lat, center_lon = 38.9634, -92.3293
    polygon = get_radius_polygon(center_lat, center_lon, 10.0)
    grid_points = [(38.95, -92.35), (38.97, -92.31)]

    num_custom_spots = main.MAX_CUSTOM_SPOT_CLOUD_CONCURRENCY + 4
    custom_spots = [
        {
            "name": f"Fallback Spot {i}",
            "lat": center_lat + (i - 4) * 0.005,
            "lon": center_lon + (i - 4) * 0.005,
        }
        for i in range(num_custom_spots)
    ]

    active_calls = 0
    max_active_calls = 0
    total_calls = 0

    async def mock_get_cloud_cover(lat, lon):
        nonlocal active_calls, max_active_calls, total_calls
        total_calls += 1
        active_calls += 1
        max_active_calls = max(max_active_calls, active_calls)
        await asyncio.sleep(0.03)
        active_calls -= 1
        return round((lat - center_lat) * 1000 + 50.0, 2)

    async def mock_pollution(lat, lon):
        return 0.3

    async def mock_tree_batch(points):
        return [0.2 for _ in points]

    async def mock_cloud_area(points, sample_strategy="sparse"):
        return [None for _ in points]

    async def mock_best_spots(*args, **kwargs):
        return []

    mock_locations = MagicMock()
    mock_locations.all.return_value = custom_spots

    with (
        patch.object(main, "locations", mock_locations),
        patch.object(main, "get_search_area", return_value=polygon),
        patch.object(main, "generate_grid_points", return_value=grid_points),
        patch.object(main, "get_light_pollution_score", side_effect=mock_pollution),
        patch.object(main, "get_tree_density_scores_batch", side_effect=mock_tree_batch),
        patch.object(main, "get_cloud_cover_for_area", side_effect=mock_cloud_area),
        patch.object(main, "get_cloud_cover", side_effect=mock_get_cloud_cover),
        patch.object(main, "find_best_stargazing_spots", side_effect=mock_best_spots),
    ):
        client = TestClient(main.app)
        response = client.post(
            "/api/spots",
            json={"latitude": center_lat, "longitude": center_lon, "radius_miles": 10},
        )

    assert response.status_code == status.HTTP_200_OK
    assert total_calls == num_custom_spots
    assert max_active_calls > 1
    assert max_active_calls <= main.MAX_CUSTOM_SPOT_CLOUD_CONCURRENCY

    data = response.json()
    assert len(data["recommended_spots"]) == num_custom_spots
    for i, spot in enumerate(data["recommended_spots"]):
        expected_cloud = round((custom_spots[i]["lat"] - center_lat) * 1000 + 50.0, 2)
        assert spot["name"] == f"Fallback Spot {i}"
        assert spot["cloud_cover"] == expected_cloud


def test_stage_error_returns_http_500():
    """Preserves HTTP 500 fallback behavior when any concurrent stage fails."""
    center_lat, center_lon = 38.9634, -92.3293
    polygon = get_radius_polygon(center_lat, center_lon, 5.0)
    grid_points = [(38.96, -92.33)]

    async def mock_pollution(lat, lon):
        return 0.3

    async def mock_tree_batch(points):
        raise RuntimeError("tree raster failed")

    async def mock_cloud_area(points, sample_strategy="sparse"):
        return [10.0 for _ in points]

    mock_locations = MagicMock()
    mock_locations.all.return_value = []

    with (
        patch.object(main, "locations", mock_locations),
        patch.object(main, "get_search_area", return_value=polygon),
        patch.object(main, "generate_grid_points", return_value=grid_points),
        patch.object(main, "get_light_pollution_score", side_effect=mock_pollution),
        patch.object(main, "get_tree_density_scores_batch", side_effect=mock_tree_batch),
        patch.object(main, "get_cloud_cover_for_area", side_effect=mock_cloud_area),
    ):
        client = TestClient(main.app)
        response = client.post(
            "/api/spots",
            json={"latitude": center_lat, "longitude": center_lon, "radius_miles": 5},
        )

    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert response.json()["detail"] == "Internal server error"
    assert "tree raster failed" not in response.text
