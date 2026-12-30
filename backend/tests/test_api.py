from unittest.mock import AsyncMock, patch
import pytest
from fastapi import status
from config import settings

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

@pytest.mark.parametrize(
    "path",
    [
        "/cache/stats",
        "/debug/dataset",
        "/debug/tree-density",
        "/debug/test-location",
    ],
)
def test_debug_and_cache_stats_endpoints_disabled_by_default(client, path):
    """Debug and cache stats endpoints must return 404 by default without tracebacks"""
    assert settings.enable_debug_endpoints is False
    response = client.get(path)
    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert "Traceback (most recent call last):" not in response.text


def test_debug_and_cache_stats_endpoints_when_enabled(client, monkeypatch):
    """Debug and cache stats endpoints work when explicitly enabled and never return tracebacks"""
    monkeypatch.setattr(settings, "enable_debug_endpoints", True)

    cache_resp = client.get("/cache/stats")
    assert cache_resp.status_code == status.HTTP_200_OK
    cache_data = cache_resp.json()
    assert "cache_performance" in cache_data
    assert "redis" in cache_data

    dataset_resp = client.get("/debug/dataset")
    assert dataset_resp.status_code == status.HTTP_200_OK
    assert "status" in dataset_resp.json()

    tree_resp = client.get("/debug/tree-density")
    assert tree_resp.status_code == status.HTTP_200_OK
    assert "tree_density_score" in tree_resp.json()
    assert "Traceback (most recent call last):" not in tree_resp.text

    loc_resp = client.get("/debug/test-location")
    assert loc_resp.status_code == status.HTTP_200_OK
    loc_data = loc_resp.json()
    assert "pollution_score" in loc_data
    assert "description" in loc_data
    assert "Traceback (most recent call last):" not in loc_resp.text


def test_spots_500_does_not_leak_exception_text(client, sample_request):
    """POST /api/spots must return a generic 500 error without leaking internal exception details"""
    secret_error = "secret-upstream-token-xyz"
    with patch("main.get_search_area", new=AsyncMock(side_effect=RuntimeError(secret_error))):
        response = client.post("/api/spots", json=sample_request)

    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert response.json() == {"detail": "Internal server error"}
    assert secret_error not in response.text
    assert "Traceback (most recent call last):" not in response.text


def test_astronomy_500_does_not_leak_exception_text(client):
    """GET /api/astronomy must return a generic 500 error without leaking internal exception details"""
    secret_error = "secret-astronomy-credentials-xyz"
    with patch("main.get_astronomy_details", new=AsyncMock(side_effect=RuntimeError(secret_error))):
        response = client.get("/api/astronomy", params={"latitude": 38.9634, "longitude": -92.3293})

    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert response.json() == {"detail": "Internal server error"}
    assert secret_error not in response.text
    assert "Traceback (most recent call last):" not in response.text


def test_debug_endpoints_500_do_not_leak_tracebacks_or_exception_text(client, monkeypatch):
    """Even when enabled, debug endpoints must not leak raw exceptions or tracebacks on error"""
    monkeypatch.setattr(settings, "enable_debug_endpoints", True)
    secret_error = "secret-raster-path-/srv/private.tif"

    with patch("main.get_light_pollution_score", new=AsyncMock(side_effect=RuntimeError(secret_error))):
        loc_resp = client.get("/debug/test-location")
    assert loc_resp.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert loc_resp.json() == {"detail": "Internal server error"}
    assert secret_error not in loc_resp.text
    assert "Traceback (most recent call last):" not in loc_resp.text

    with patch("services.tree_density.get_tree_density_score", new=AsyncMock(side_effect=RuntimeError(secret_error))):
        tree_resp = client.get("/debug/tree-density")
    assert tree_resp.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert tree_resp.json() == {"detail": "Internal server error"}
    assert secret_error not in tree_resp.text
    assert "Traceback (most recent call last):" not in tree_resp.text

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

        # Pollution score should be between 0 and 1
        assert 0.0 <= point["pollution_score"] <= 1.0

def test_pollution_scores_vary(client, sample_request):
    """Test that pollution scores vary across grid points"""
    response = client.post("/api/spots", json=sample_request)
    data = response.json()

    if len(data["heatmap"]) > 1:
        scores = [p["pollution_score"] for p in data["heatmap"]]
        # Should have some variation in scores
        assert len(set(scores)) > 1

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
        assert "address" in spot

        # Pollution score should be valid
        assert 0.0 <= spot["pollution_score"] <= 1.0

def test_recommended_spots_sorted_by_darkness(client, sample_request):
    """Test that recommended spots are sorted by pollution (darkest first)"""
    response = client.post("/api/spots", json=sample_request)
    data = response.json()

    if len(data["recommended_spots"]) > 1:
        scores = [s["pollution_score"] for s in data["recommended_spots"]]
        # Scores should be in ascending order (darkest first)
        assert scores == sorted(scores)

def test_search_area_geojson_structure(client, sample_request):
    """Test that search_area is valid GeoJSON"""
    response = client.post("/api/spots", json=sample_request)
    data = response.json()

    if data["search_area"]:
        assert "type" in data["search_area"]
        assert "coordinates" in data["search_area"]
        assert data["search_area"]["type"] == "Polygon"

def test_heatmap_coordinates_within_search_area(client, sample_request):
    """Test that heatmap points are within the search area bounds"""
    response = client.post("/api/spots", json=sample_request)
    data = response.json()

    if len(data["heatmap"]) > 0 and data["search_area"]:
        # Get bounds from polygon
        coords = data["search_area"]["coordinates"][0]
        lons = [c[0] for c in coords]
        lats = [c[1] for c in coords]

        min_lon, max_lon = min(lons), max(lons)
        min_lat, max_lat = min(lats), max(lats)

        # Check that heatmap points are within bounds
        for point in data["heatmap"]:
            assert min_lat <= point["lat"] <= max_lat
            assert min_lon <= point["lon"] <= max_lon

def test_response_performance(client, sample_request):
    """Test that response is reasonably fast"""
    import time

    start = time.time()
    response = client.post("/api/spots", json=sample_request)
    elapsed = time.time() - start

    assert response.status_code == status.HTTP_200_OK
    # Should respond in under 2 seconds (generous for testing)
    assert elapsed < 2.0
