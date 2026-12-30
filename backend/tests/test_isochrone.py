import pytest
from fastapi import status

def test_root_endpoint(client):
    """Test the root endpoint"""
    response = client.get("/")
    assert response.status_code == status.HTTP_200_OK
    assert "message" in response.json()

def test_health_endpoint(client):
    """Test health check endpoint"""
    response = client.get("/health")
    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {"status": "healthy"}

def test_get_spots_with_drive_time(client, sample_request):
    """Test getting spots with drive time"""
    response = client.post("/api/spots", json=sample_request)
    assert response.status_code == status.HTTP_200_OK

    data = response.json()
    assert "heatmap" in data
    assert "recommended_spots" in data
    assert "search_area" in data
    assert isinstance(data["heatmap"], list)
    assert isinstance(data["recommended_spots"], list)

def test_get_spots_with_radius(client, sample_radius_request):
    """Test getting spots with radius"""
    response = client.post("/api/spots", json=sample_radius_request)
    assert response.status_code == status.HTTP_200_OK

    data = response.json()
    assert "heatmap" in data
    assert len(data["heatmap"]) > 0

def test_invalid_latitude(client):
    """Test with invalid latitude"""
    invalid_request = {
        "latitude": 95.0,  # Invalid: > 90
        "longitude": -92.3293,
        "radius_miles": 10
    }
    response = client.post("/api/spots", json=invalid_request)
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

def test_invalid_longitude(client):
    """Test with invalid longitude"""
    invalid_request = {
        "latitude": 38.9634,
        "longitude": 200.0,  # Invalid: > 180
        "radius_miles": 10
    }
    response = client.post("/api/spots", json=invalid_request)
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

def test_missing_required_fields(client):
    """Test with missing required fields"""
    invalid_request = {
        "latitude": 38.9634
        # Missing longitude
    }
    response = client.post("/api/spots", json=invalid_request)
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

def test_no_search_params_uses_default(client):
    """Test that default radius is used when no search params provided"""
    request = {
        "latitude": 38.9634,
        "longitude": -92.3293
        # No drive_time_minutes or radius_miles
    }
    response = client.post("/api/spots", json=request)
    assert response.status_code == status.HTTP_200_OK

    data = response.json()
    assert len(data["heatmap"]) > 0

def test_heatmap_points_structure(client, sample_request):
    """Test that heatmap points have correct structure"""
    response = client.post("/api/spots", json=sample_request)
    data = response.json()

    if len(data["heatmap"]) > 0:
        point = data["heatmap"][0]
        assert "lat" in point
        assert "lon" in point
        assert "pollution_score" in point
        assert isinstance(point["pollution_score"], (int, float))

def test_recommended_spots_structure(client, sample_request):
    """Test that recommended spots have correct structure"""
    response = client.post("/api/spots", json=sample_request)
    data = response.json()

    if len(data["recommended_spots"]) > 0:
        spot = data["recommended_spots"][0]
        assert "name" in spot
        assert "lat" in spot
        assert "lon" in spot
        assert "pollution_score" in spot
        assert "place_type" in spot

def test_search_area_geojson_structure(client, sample_request):
    """Test that search_area is valid GeoJSON"""
    response = client.post("/api/spots", json=sample_request)
    data = response.json()

    if data["search_area"]:
        assert "type" in data["search_area"]
        assert "coordinates" in data["search_area"]
        assert data["search_area"]["type"] == "Polygon"


# --- Vectorized generate_grid_points parity & performance tests ---

import math
import statistics
import time
from shapely.geometry import Point, Polygon
from services.isochrone import (
    GLOBAL_GRID_SPACING_DEGREES,
    generate_coarse_grid,
    generate_grid_points,
    get_radius_polygon,
    snap_to_global_grid,
)

BENCHMARK_LAT = 38.9517
BENCHMARK_LON = -92.3341


def _legacy_generate_grid_points(
    polygon: Polygon,
    grid_spacing_degrees: float = GLOBAL_GRID_SPACING_DEGREES,
):
    """Reference legacy Python-loop implementation for exact parity verification."""
    minlon, minlat, maxlon, maxlat = polygon.bounds
    points = []
    lat = math.floor(minlat / grid_spacing_degrees) * grid_spacing_degrees
    while lat <= maxlat + grid_spacing_degrees:
        lon = math.floor(minlon / grid_spacing_degrees) * grid_spacing_degrees
        while lon <= maxlon + grid_spacing_degrees:
            snapped_lat, snapped_lon = snap_to_global_grid(lat, lon, grid_spacing_degrees)
            point = Point(snapped_lon, snapped_lat)
            if polygon.contains(point) or polygon.boundary.distance(point) < grid_spacing_degrees * 0.1:
                points.append((snapped_lat, snapped_lon))
            lon += grid_spacing_degrees
        lat += grid_spacing_degrees

    if len(points) == 0:
        center = polygon.centroid
        points.append(snap_to_global_grid(center.y, center.x, grid_spacing_degrees))

    return points


def _make_irregular_polygon(
    lat: float,
    lon: float,
    radius_miles: float,
    num_vertices: int = 250,
) -> Polygon:
    """Create a deterministic irregular polygon mimicking an ORS isochrone."""
    radius_degrees = radius_miles / 69.0
    cos_lat = math.cos(math.radians(lat))
    coords = []
    for i in range(num_vertices):
        angle = (2 * math.pi * i) / num_vertices
        radius = radius_degrees * (0.85 + 0.15 * math.sin(5 * angle) + 0.08 * math.cos(11 * angle))
        dlat = radius * math.cos(angle)
        dlon = radius * math.sin(angle) / cos_lat
        coords.append((lon + dlon, lat + dlat))
    return Polygon(coords)


class TestVectorizedGridGenerationParity:
    @pytest.mark.parametrize("radius_miles", [15.0, 30.0, 60.0, 120.0])
    def test_parity_with_legacy_32_vertex_circle(self, radius_miles):
        polygon = get_radius_polygon(BENCHMARK_LAT, BENCHMARK_LON, radius_miles)
        expected = _legacy_generate_grid_points(polygon, GLOBAL_GRID_SPACING_DEGREES)
        actual = generate_grid_points(
            polygon,
            grid_spacing_degrees=GLOBAL_GRID_SPACING_DEGREES,
            max_points=100_000,
        )

        assert set(actual) == set(expected)
        assert len(actual) == len(set(actual)), "Grid points must not contain duplicates"
        for lat, lon in actual:
            assert type(lat) is float and type(lon) is float
            assert lat == round(lat, 6)
            assert lon == round(lon, 6)

    @pytest.mark.parametrize("radius_miles", [15.0, 30.0, 60.0, 120.0])
    def test_parity_with_legacy_250_vertex_irregular_polygon(self, radius_miles):
        polygon = _make_irregular_polygon(BENCHMARK_LAT, BENCHMARK_LON, radius_miles, num_vertices=250)
        expected = _legacy_generate_grid_points(polygon, GLOBAL_GRID_SPACING_DEGREES)
        actual = generate_grid_points(
            polygon,
            grid_spacing_degrees=GLOBAL_GRID_SPACING_DEGREES,
            max_points=100_000,
        )

        assert set(actual) == set(expected)
        assert len(actual) == len(set(actual)), "Grid points must not contain duplicates"
        for lat, lon in actual:
            assert type(lat) is float and type(lon) is float
            assert lat == round(lat, 6)
            assert lon == round(lon, 6)

    @pytest.mark.parametrize("poly_type", ["circle32", "irregular250"])
    def test_parity_with_legacy_coarse_grid(self, poly_type):
        if poly_type == "circle32":
            polygon = get_radius_polygon(BENCHMARK_LAT, BENCHMARK_LON, 60.0)
        else:
            polygon = _make_irregular_polygon(BENCHMARK_LAT, BENCHMARK_LON, 60.0, num_vertices=250)

        expected = _legacy_generate_grid_points(polygon, grid_spacing_degrees=0.1)
        actual = generate_coarse_grid(polygon)

        assert set(actual) == set(expected)
        assert len(actual) == len(set(actual))

    def test_tiny_00001_degree_fallback_polygon_returns_snapped_centroid(self):
        # Matches get_isochrone_polygon's 0.0001-degree fallback square,
        # placed strictly between 0.02-degree grid lines so 0 grid points intersect.
        lat, lon, offset = 38.95, -92.33, 0.0001
        tiny_polygon = Polygon(
            [
                (lon - offset, lat - offset),
                (lon + offset, lat - offset),
                (lon + offset, lat + offset),
                (lon - offset, lat + offset),
                (lon - offset, lat - offset),
            ]
        )

        expected = _legacy_generate_grid_points(tiny_polygon, GLOBAL_GRID_SPACING_DEGREES)
        actual = generate_grid_points(tiny_polygon, grid_spacing_degrees=GLOBAL_GRID_SPACING_DEGREES)

        assert actual == expected
        assert len(actual) == 1
        assert actual[0] == snap_to_global_grid(tiny_polygon.centroid.y, tiny_polygon.centroid.x)

    def test_120_mile_250_vertex_polygon_performance_regression(self):
        """Regression test: 120-mile 250-vertex polygon must stay well below 734.98 ms baseline."""
        polygon = _make_irregular_polygon(BENCHMARK_LAT, BENCHMARK_LON, 120.0, num_vertices=250)

        # Warm up once
        pts = generate_grid_points(
            polygon,
            grid_spacing_degrees=GLOBAL_GRID_SPACING_DEGREES,
            max_points=100_000,
        )
        assert len(pts) > 20_000

        timings_ms = []
        for _ in range(5):
            t0 = time.perf_counter()
            generate_grid_points(
                polygon,
                grid_spacing_degrees=GLOBAL_GRID_SPACING_DEGREES,
                max_points=100_000,
            )
            timings_ms.append((time.perf_counter() - t0) * 1000.0)

        median_ms = statistics.median(timings_ms)
        # Legacy baseline is 734.98 ms; buffered vectorized implementation is ~14 ms
        assert median_ms < 150.0, f"Expected < 150 ms (baseline 734.98 ms), got {median_ms:.2f} ms"
