import math
import pytest
from fastapi import status
from shapely.geometry import Polygon

from models.schemas import SpotResponse
from services.isochrone import (
    GLOBAL_GRID_SPACING_DEGREES,
    MAX_GRID_POINTS,
    compute_adaptive_grid_spacing,
    degrees_to_miles,
    generate_grid_points,
    get_grid_spacing_for_miles,
    get_radius_polygon,
)

BENCHMARK_LAT = 38.9517
BENCHMARK_LON = -92.3341


class TestAdaptiveGridSpacing:
    def test_floor_preserved_for_small_and_medium_radii(self):
        poly_15 = get_radius_polygon(BENCHMARK_LAT, BENCHMARK_LON, 15.0)
        poly_30 = get_radius_polygon(BENCHMARK_LAT, BENCHMARK_LON, 30.0)

        assert compute_adaptive_grid_spacing(poly_15) == GLOBAL_GRID_SPACING_DEGREES
        assert compute_adaptive_grid_spacing(poly_30) == GLOBAL_GRID_SPACING_DEGREES

    def test_scales_to_discrete_increments_for_large_radii(self):
        poly_60 = get_radius_polygon(BENCHMARK_LAT, BENCHMARK_LON, 60.0)
        poly_120 = get_radius_polygon(BENCHMARK_LAT, BENCHMARK_LON, 120.0)

        spacing_60 = compute_adaptive_grid_spacing(poly_60)
        spacing_120 = compute_adaptive_grid_spacing(poly_120)

        assert spacing_60 == 0.05
        assert spacing_120 == 0.10
        assert spacing_60 > GLOBAL_GRID_SPACING_DEGREES
        assert spacing_120 > spacing_60

    def test_snapped_spacing_never_rounds_down_below_raw_requirement(self):
        # Construct polygons whose raw spacing sqrt(area / 2000) falls in ranges
        # where get_grid_spacing_for_miles rounds down:
        # 1) raw = 0.025 -> get_grid_spacing_for_miles returns 0.02, must bump to 0.05
        side_small = math.sqrt(2000 * (0.025 ** 2))
        poly_small = Polygon([(0, 0), (side_small, 0), (side_small, side_small), (0, side_small)])
        assert get_grid_spacing_for_miles(degrees_to_miles(0.025)) == 0.02
        snapped_small = compute_adaptive_grid_spacing(poly_small, max_points=2000)
        assert snapped_small >= 0.025
        assert snapped_small == 0.05

        # 2) raw = 0.104 -> get_grid_spacing_for_miles returns 0.10, must bump to 0.11
        side_large = math.sqrt(2000 * (0.104 ** 2))
        poly_large = Polygon([(0, 0), (side_large, 0), (side_large, side_large), (0, side_large)])
        assert get_grid_spacing_for_miles(degrees_to_miles(0.104)) == 0.10
        snapped_large = compute_adaptive_grid_spacing(poly_large, max_points=2000)
        assert snapped_large >= 0.104
        assert snapped_large == 0.11

    def test_empty_and_zero_area_polygons_return_floor(self):
        assert compute_adaptive_grid_spacing(Polygon()) == GLOBAL_GRID_SPACING_DEGREES
        degenerate = Polygon([(0, 0), (1, 0), (0, 0)])
        assert compute_adaptive_grid_spacing(degenerate) == GLOBAL_GRID_SPACING_DEGREES

    @pytest.mark.parametrize("bad_min_spacing", [0.0, -0.02, float("nan"), float("inf")])
    def test_invalid_min_spacing_raises(self, bad_min_spacing):
        poly = get_radius_polygon(BENCHMARK_LAT, BENCHMARK_LON, 15.0)
        with pytest.raises(ValueError):
            compute_adaptive_grid_spacing(poly, min_spacing=bad_min_spacing)

    def test_invalid_max_points_raises(self):
        poly = get_radius_polygon(BENCHMARK_LAT, BENCHMARK_LON, 15.0)
        with pytest.raises(ValueError):
            compute_adaptive_grid_spacing(poly, max_points=0)


class TestAdaptiveGenerateGridPoints:
    def test_15_mile_polygon_keeps_483_points(self):
        poly = get_radius_polygon(BENCHMARK_LAT, BENCHMARK_LON, 15.0)
        points = generate_grid_points(poly)
        assert len(points) == 483

    def test_30_mile_polygon_keeps_002_spacing_and_1918_points(self):
        poly = get_radius_polygon(BENCHMARK_LAT, BENCHMARK_LON, 30.0)
        spacing = compute_adaptive_grid_spacing(poly)
        assert spacing == GLOBAL_GRID_SPACING_DEGREES

        points = generate_grid_points(poly)
        assert len(points) == 1918
        assert len(points) <= MAX_GRID_POINTS

    def test_60_mile_polygon_capped_at_2000_or_fewer(self):
        poly = get_radius_polygon(BENCHMARK_LAT, BENCHMARK_LON, 60.0)
        points = generate_grid_points(poly)
        assert 1 <= len(points) <= 2000

    def test_120_mile_polygon_capped_at_2000_or_fewer_regression(self):
        """Regression test: fails if generate_grid_points reverts to fixed 0.02 spacing on 120-mile polygon."""
        poly = get_radius_polygon(BENCHMARK_LAT, BENCHMARK_LON, 120.0)
        spacing = compute_adaptive_grid_spacing(poly)
        assert spacing > GLOBAL_GRID_SPACING_DEGREES

        points = generate_grid_points(poly)
        assert 1 <= len(points) <= 2000
        # Fixed 0.02-degree spacing on a 120-mile polygon produces >30,000 points.
        # Verify minimum neighbor spacing matches adaptive spacing (> 0.02).
        unique_lats = sorted({lat for lat, _ in points})
        assert len(unique_lats) > 2
        lat_diffs = [
            round(unique_lats[i + 1] - unique_lats[i], 6)
            for i in range(len(unique_lats) - 1)
        ]
        assert min(lat_diffs) >= spacing - 1e-6

    def test_tiny_polygon_still_falls_back_to_snapped_centroid(self):
        tiny = Polygon([(0.005, 0.005), (0.006, 0.005), (0.006, 0.006), (0.005, 0.006)])
        points = generate_grid_points(tiny)
        assert len(points) == 1


class TestSpotApiAdaptiveGridSpacing:
    @pytest.mark.parametrize(
        "radius_miles,expected_spacing,expected_exact_count",
        [
            (15, 0.02, 483),
            (30, 0.02, 1918),
            (60, 0.05, None),
            (120, 0.10, None),
        ],
    )
    def test_api_returns_grid_spacing_and_caps_points(
        self, client, radius_miles, expected_spacing, expected_exact_count
    ):
        response = client.post(
            "/api/spots",
            json={
                "latitude": BENCHMARK_LAT,
                "longitude": BENCHMARK_LON,
                "radius_miles": radius_miles,
            },
        )
        assert response.status_code == status.HTTP_200_OK
        data = response.json()

        assert data["grid_spacing_degrees"] == expected_spacing
        assert 1 <= len(data["heatmap"]) <= 2000
        if expected_exact_count is not None:
            assert len(data["heatmap"]) == expected_exact_count

        # Verify payload size stays under 300 KB
        assert len(response.content) / 1024.0 < 300.0

        # Verify HeatmapPoint preserves all 6 fields
        pt = data["heatmap"][0]
        for field in ("lat", "lon", "pollution_score", "cloud_cover", "tree_density", "stargazing_score"):
            assert field in pt

    def test_spot_response_grid_spacing_degrees_is_optional(self):
        resp = SpotResponse(heatmap=[], recommended_spots=[])
        assert resp.grid_spacing_degrees is None
