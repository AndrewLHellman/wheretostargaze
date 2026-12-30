import math
import time
import pytest
from fastapi import status
from pydantic import ValidationError
from shapely.geometry import Polygon

from models.schemas import SpotRequest
from services.isochrone import (
    GLOBAL_GRID_SPACING_DEGREES,
    MAX_GRID_POINTS,
    MIN_COS_LAT,
    generate_coarse_grid,
    generate_grid_points,
    get_radius_polygon,
    miles_to_degrees,
)


class TestPolarPolygonAndMathGuards:
    @pytest.mark.parametrize("lat", [89.99, 90.0, -90.0, -89.99])
    @pytest.mark.parametrize("radius_miles", [3.0, 120.0])
    def test_get_radius_polygon_polar_bounds(self, lat, radius_miles):
        polygon = get_radius_polygon(lat, 0.0, radius_miles)
        assert not polygon.is_empty

        for lon, pt_lat in polygon.exterior.coords:
            assert math.isfinite(lon) and math.isfinite(pt_lat)
            assert -180.0 <= lon <= 180.0
            assert -90.0 <= pt_lat <= 90.0

    def test_get_radius_polygon_mid_latitude_unchanged(self):
        lat, lon, radius_miles = 38.95, 0.0, 3.0
        polygon = get_radius_polygon(lat, lon, radius_miles)
        coords = list(polygon.exterior.coords)[:-1]

        radius_degrees = radius_miles / 69.0
        expected = [
            (
                lon + radius_degrees * math.sin(2 * math.pi * i / 32) / math.cos(math.radians(lat)),
                lat + radius_degrees * math.cos(2 * math.pi * i / 32),
            )
            for i in range(32)
        ]

        assert len(coords) == len(expected)
        for (actual_lon, actual_lat), (exp_lon, exp_lat) in zip(coords, expected):
            assert math.isclose(actual_lon, exp_lon, rel_tol=1e-12, abs_tol=1e-12)
            assert math.isclose(actual_lat, exp_lat, rel_tol=1e-12, abs_tol=1e-12)

    @pytest.mark.parametrize("latitude", [89.99, 90.0, -90.0])
    def test_miles_to_degrees_polar_no_zero_division(self, latitude):
        deg = miles_to_degrees(10.0, latitude=latitude)
        assert math.isfinite(deg)
        expected_max = (10.0 / 69.0 + 10.0 / (69.0 * MIN_COS_LAT)) / 2
        assert deg <= expected_max + 1e-9

    def test_miles_to_degrees_mid_latitude_unchanged(self):
        deg = miles_to_degrees(10.0, latitude=38.0)
        expected = (10.0 / 69.0 + 10.0 / (69.0 * math.cos(math.radians(38.0)))) / 2
        assert math.isclose(deg, expected, rel_tol=1e-12)


class TestGridPointBoundsAndCap:
    def test_baseline_mid_latitude_density_preserved(self):
        polygon = get_radius_polygon(38.95, 0.0, 3.0)
        points = generate_grid_points(polygon)
        assert len(points) == 20
        for pt_lat, pt_lon in points:
            assert -90.0 <= pt_lat <= 90.0
            assert -180.0 <= pt_lon <= 180.0

    @pytest.mark.parametrize("lat", [89.99, 90.0, -90.0])
    @pytest.mark.parametrize("radius_miles", [3.0, 120.0])
    def test_generate_grid_points_polar_bounded_and_fast(self, lat, radius_miles):
        start = time.monotonic()
        polygon = get_radius_polygon(lat, 0.0, radius_miles)
        points = generate_grid_points(polygon)
        elapsed = time.monotonic() - start

        assert elapsed < 2.0
        assert 1 <= len(points) <= MAX_GRID_POINTS
        for pt_lat, pt_lon in points:
            assert -90.0 <= pt_lat <= 90.0
            assert -180.0 <= pt_lon <= 180.0

    def test_generate_grid_points_large_radius_capped(self):
        start = time.monotonic()
        polygon = get_radius_polygon(38.95, 0.0, 120.0)
        points = generate_grid_points(polygon)
        elapsed = time.monotonic() - start

        assert elapsed < 2.0
        assert 1 <= len(points) <= MAX_GRID_POINTS
        for pt_lat, pt_lon in points:
            assert -90.0 <= pt_lat <= 90.0
            assert -180.0 <= pt_lon <= 180.0

    def test_generate_grid_points_clamps_unbounded_polygon(self):
        huge_polygon = Polygon([(-500, -120), (500, -120), (500, 120), (-500, 120)])
        start = time.monotonic()
        points = generate_grid_points(huge_polygon)
        elapsed = time.monotonic() - start

        assert elapsed < 2.0
        assert 1 <= len(points) <= MAX_GRID_POINTS
        for pt_lat, pt_lon in points:
            assert -90.0 <= pt_lat <= 90.0
            assert -180.0 <= pt_lon <= 180.0

    def test_generate_coarse_grid_respects_cap(self):
        world_polygon = Polygon([(-180, -90), (180, -90), (180, 90), (-180, 90)])
        points = generate_coarse_grid(world_polygon)
        assert 1 <= len(points) <= MAX_GRID_POINTS
        for pt_lat, pt_lon in points:
            assert -90.0 <= pt_lat <= 90.0
            assert -180.0 <= pt_lon <= 180.0

    @pytest.mark.parametrize("bad_spacing", [0.0, -0.02, float("nan"), float("inf")])
    def test_generate_grid_points_invalid_spacing_raises(self, bad_spacing):
        polygon = get_radius_polygon(38.95, 0.0, 3.0)
        with pytest.raises(ValueError):
            generate_grid_points(polygon, grid_spacing_degrees=bad_spacing)

    def test_generate_grid_points_empty_candidate_fallback_to_centroid(self):
        # Tiny polygon strictly between 0.02 grid lines so no grid point falls inside
        tiny_polygon = Polygon(
            [
                (0.005, 0.005),
                (0.006, 0.005),
                (0.006, 0.006),
                (0.005, 0.006),
            ]
        )
        points = generate_grid_points(tiny_polygon, grid_spacing_degrees=GLOBAL_GRID_SPACING_DEGREES)
        assert len(points) == 1
        pt_lat, pt_lon = points[0]
        assert -90.0 <= pt_lat <= 90.0
        assert -180.0 <= pt_lon <= 180.0

    def test_generate_grid_points_empty_polygon(self):
        assert generate_grid_points(Polygon()) == []


class TestSpotRequestValidationAndApi:
    @pytest.mark.parametrize("lat", [89.99, 90.0, -90.0, 85.01, -85.01])
    def test_api_rejects_polar_latitudes(self, client, lat):
        response = client.post(
            "/api/spots",
            json={"latitude": lat, "longitude": 0.0, "radius_miles": 3},
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"latitude": float("nan"), "longitude": 0.0, "radius_miles": 3},
            {"latitude": float("inf"), "longitude": 0.0, "radius_miles": 3},
            {"latitude": 38.95, "longitude": float("-inf"), "radius_miles": 3},
            {"latitude": 38.95, "longitude": 0.0, "radius_miles": float("nan")},
        ],
    )
    def test_schema_rejects_non_finite_floats(self, kwargs):
        with pytest.raises(ValidationError):
            SpotRequest(**kwargs)

    def test_api_baseline_and_large_radius_bounded(self, client):
        base_resp = client.post(
            "/api/spots",
            json={"latitude": 38.95, "longitude": 0.0, "radius_miles": 3},
        )
        assert base_resp.status_code == status.HTTP_200_OK
        base_data = base_resp.json()
        assert len(base_data["heatmap"]) == 20

        start = time.monotonic()
        large_resp = client.post(
            "/api/spots",
            json={"latitude": 85.0, "longitude": 0.0, "radius_miles": 120},
        )
        elapsed = time.monotonic() - start
        assert large_resp.status_code == status.HTTP_200_OK
        large_data = large_resp.json()
        assert 1 <= len(large_data["heatmap"]) <= MAX_GRID_POINTS
        assert elapsed < 10.0
        for pt in large_data["heatmap"]:
            assert -90.0 <= pt["lat"] <= 90.0
            assert -180.0 <= pt["lon"] <= 180.0
