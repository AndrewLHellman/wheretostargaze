import httpx
from typing import List, Tuple, Optional
from shapely.geometry import Point, Polygon
from shapely.ops import transform
import math
from config import settings
from cache import cache_response
import logging

logger = logging.getLogger(__name__)

GLOBAL_GRID_SPACING_DEGREES = 0.02
MIN_COS_LAT = 0.01
MAX_GRID_POINTS = 5000

ORS_ISOCHRONE_URL = "https://api.heigit.org/openrouteservice/v2/isochrones/driving-car"

# Raises on failure so that only successful isochrones are cached.
@cache_response(ttl_seconds=2592000, prefix="isochrone")
async def fetch_isochrone_polygon(lat: float, lon: float, drive_time_minutes: int) -> dict:
    headers = {
        "Authorization": settings.openroute_api_key,
        "Content-Type": "application/json"
    }

    body = {
        "locations": [[lon, lat]],
        "range": [drive_time_minutes * 60],
        "range_type": "time"
    }
    async with httpx.AsyncClient() as client:
        response = await client.post(ORS_ISOCHRONE_URL, json=body, headers=headers, timeout=30.0)
        response.raise_for_status()
        data = response.json()

    coords = data["features"][0]["geometry"]["coordinates"][0]

    return {"coordinates": coords}

async def get_isochrone_polygon(lat: float, lon: float, drive_time_minutes: int) -> dict:
    try:
        return await fetch_isochrone_polygon(lat, lon, drive_time_minutes)
    except Exception as e:
        logger.error(f"Error getting isochrone, falling back to point polygon: {e}")
        import traceback
        traceback.print_exc()

        offset = 0.0001  # ~11 meters
        return {
            "coordinates": [
                [lon - offset, lat - offset],
                [lon + offset, lat - offset],
                [lon + offset, lat + offset],
                [lon - offset, lat + offset],
                [lon - offset, lat - offset]  # Close the polygon
            ]
        }

def get_radius_polygon(lat: float, lon: float, radius_miles: float) -> Polygon:
    radius_degrees = radius_miles / 69.0
    cos_lat = max(math.cos(math.radians(lat)), MIN_COS_LAT)

    points = []
    for i in range(32):
        angle = (2*math.pi*i) / 32
        dlat = radius_degrees * math.cos(angle)
        dlon = radius_degrees * math.sin(angle) / cos_lat
        dlon = max(-180.0, min(180.0, dlon))
        point_lat = max(-90.0, min(90.0, lat + dlat))
        point_lon = max(-180.0, min(180.0, lon + dlon))
        points.append((point_lon, point_lat))

    return Polygon(points)

async def get_search_area(
    lat: float,
    lon: float,
    drive_time_minutes: Optional[int] = None,
    radius_miles: Optional[float] = None
) -> Polygon:
    if drive_time_minutes:
        polygon_dict = await get_isochrone_polygon(lat, lon, drive_time_minutes)
        coords = polygon_dict["coordinates"]
        return Polygon(coords)
    elif radius_miles:
        return get_radius_polygon(lat, lon, radius_miles)
    else:
        return get_radius_polygon(lat, lon, 10.0)

def snap_to_global_grid(lat: float, lon: float, grid_spacing: float = GLOBAL_GRID_SPACING_DEGREES) -> Tuple[float, float]:
    snapped_lat = round(lat / grid_spacing) * grid_spacing
    snapped_lon = round(lon / grid_spacing) * grid_spacing

    snapped_lat = round(snapped_lat, 6)
    snapped_lon = round(snapped_lon, 6)

    return (snapped_lat, snapped_lon)

def generate_grid_points(
    polygon: Polygon,
    grid_spacing_degrees: float = GLOBAL_GRID_SPACING_DEGREES,
    max_points: int = MAX_GRID_POINTS,
) -> List[Tuple[float, float]]:
    if not math.isfinite(grid_spacing_degrees) or grid_spacing_degrees <= 0:
        raise ValueError("grid_spacing_degrees must be a positive finite number")
    if max_points < 1:
        raise ValueError("max_points must be at least 1")
    if polygon.is_empty:
        return []

    minlon, minlat, maxlon, maxlat = polygon.bounds
    minlat = max(-90.0, min(90.0, minlat))
    maxlat = max(-90.0, min(90.0, maxlat))
    minlon = max(-180.0, min(180.0, minlon))
    maxlon = max(-180.0, min(180.0, maxlon))

    effective_spacing = grid_spacing_degrees
    while True:
        lat_start_idx = math.floor(minlat / effective_spacing)
        lat_end_idx = math.ceil(maxlat / effective_spacing)
        lon_start_idx = math.floor(minlon / effective_spacing)
        lon_end_idx = math.ceil(maxlon / effective_spacing)

        num_lat_steps = lat_end_idx - lat_start_idx + 1
        num_lon_steps = lon_end_idx - lon_start_idx + 1
        estimated_candidates = num_lat_steps * num_lon_steps

        if estimated_candidates <= max_points:
            break

        if num_lat_steps > 2 and num_lon_steps > 2:
            scale = math.sqrt(estimated_candidates / max_points) * 1.02
        else:
            scale = (estimated_candidates / max_points) * 1.02
        effective_spacing *= max(scale, 1.02)

    points_set = set()

    for lat_idx in range(lat_start_idx, lat_end_idx + 1):
        lat = lat_idx * effective_spacing
        for lon_idx in range(lon_start_idx, lon_end_idx + 1):
            lon = lon_idx * effective_spacing
            snapped_lat, snapped_lon = snap_to_global_grid(lat, lon, effective_spacing)
            if not (-90.0 <= snapped_lat <= 90.0 and -180.0 <= snapped_lon <= 180.0):
                continue

            point = Point(snapped_lon, snapped_lat)
            if polygon.contains(point) or polygon.boundary.distance(point) < effective_spacing * 0.1:
                points_set.add((snapped_lat, snapped_lon))
                if len(points_set) >= max_points:
                    break
        if len(points_set) >= max_points:
            break

    points = list(points_set)

    if len(points) == 0:
        center = polygon.centroid
        center_lat = max(-90.0, min(90.0, center.y))
        center_lon = max(-180.0, min(180.0, center.x))
        snapped_lat, snapped_lon = snap_to_global_grid(center_lat, center_lon, effective_spacing)
        snapped_lat = max(-90.0, min(90.0, snapped_lat))
        snapped_lon = max(-180.0, min(180.0, snapped_lon))
        points.append((snapped_lat, snapped_lon))

    return points

def generate_coarse_grid(polygon: Polygon) -> List[Tuple[float, float]]:
    return generate_grid_points(polygon, grid_spacing_degrees=0.1)

def miles_to_degrees(miles: float, latitude: float = 38.0) -> float:
    """
    Convert miles to degrees of latitude/longitude.

    Args:
        miles: Distance in miles
        latitude: Reference latitude (for longitude calculation)

    Returns:
        Approximate degrees
    """
    # 1 degree latitude ≈ 69 miles everywhere
    lat_degrees = miles / 69.0

    # 1 degree longitude varies by latitude; clamp cosine near poles to avoid division by zero
    cos_lat = max(math.cos(math.radians(latitude)), MIN_COS_LAT)
    lon_degrees = miles / (69.0 * cos_lat)

    return (lat_degrees + lon_degrees) / 2

def degrees_to_miles(degrees: float, latitude: float = 38.0) -> float:
    """
    Convert degrees to miles.

    Args:
        degrees: Angular distance in degrees
        latitude: Reference latitude

    Returns:
        Approximate distance in miles
    """
    return degrees * 69.0

def polygon_to_geojson(polygon: Polygon) -> dict:
    coords = list(polygon.exterior.coords)

    return {
        "type": "Polygon",
        "coordinates": [coords]
    }

def get_grid_spacing_for_miles(target_miles: float) -> float:
    """
    Get the best global grid spacing for a target distance in miles.

    Args:
        target_miles: Desired spacing in miles

    Returns:
        Grid spacing in degrees that's close to target

    Examples:
        get_grid_spacing_for_miles(1.0) → 0.015 (≈1.04 miles)
        get_grid_spacing_for_miles(2.0) → 0.02  (≈1.38 miles)
        get_grid_spacing_for_miles(5.0) → 0.05  (≈3.45 miles)
    """
    # 1 degree ≈ 69 miles at equator
    degrees = target_miles / 69.0

    # Round to nice values for better cache alignment
    if degrees < 0.01:
        return 0.01
    elif degrees < 0.02:
        return 0.015
    elif degrees < 0.03:
        return 0.02
    elif degrees < 0.05:
        return 0.05
    elif degrees < 0.1:
        return 0.1
    else:
        return round(degrees, 2)
