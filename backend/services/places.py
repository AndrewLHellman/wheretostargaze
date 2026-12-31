import asyncio
import math
import httpx
from typing import Any, Dict, List, Tuple, Optional
import logging
from shapely.geometry import Point
from config import settings
from cache import cache_response
from services.cloud_cover_strategy import interpolate_cloud_cover_for_points
from services.light_pollution import get_light_pollution_score
from services.tree_density import get_tree_density_scores_batch

logger = logging.getLogger(__name__)

_places_http_client: Optional[httpx.AsyncClient] = None
_places_http_client_loop: Optional[asyncio.AbstractEventLoop] = None


def get_places_http_client() -> httpx.AsyncClient:
    """Return a lazily-initialized shared AsyncClient for Google Places requests."""
    global _places_http_client, _places_http_client_loop
    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None

    needs_new_client = (
        _places_http_client is None
        or _places_http_client.is_closed
        or (
            _places_http_client_loop is not None
            and _places_http_client_loop.is_closed()
        )
    )
    if needs_new_client:
        _places_http_client = httpx.AsyncClient(
            timeout=10.0,
            limits=httpx.Limits(
                max_connections=10,
                max_keepalive_connections=5,
            ),
        )
        _places_http_client_loop = current_loop
    return _places_http_client


async def close_places_http_client() -> None:
    """Close and reset the shared Google Places AsyncClient."""
    global _places_http_client, _places_http_client_loop
    client = _places_http_client
    bound_loop = _places_http_client_loop
    _places_http_client = None
    _places_http_client_loop = None
    if client is None or client.is_closed:
        return
    if bound_loop is not None and bound_loop.is_closed():
        return
    await client.aclose()

EXCLUDED_KEYWORDS = [
    'advertising', 'construction', 'storage', 'concrete', 'church',
    'hotel', 'motel', 'gas station', 'store', 'shop', 'restaurant',
    'bar', 'clinic', 'hospital', 'school', 'office'
]

def is_stargazing_friendly(place_name: str, place_type: str) -> bool:
    if place_type in ['campground', 'park']:
        return True

    if place_type == 'point_of_interest':
        name_lower = place_name.lower()

        if any(keyword in name_lower for keyword in EXCLUDED_KEYWORDS):
            return False

        good_keywords = ['farm', 'ranch', 'observatory', 'nature', 'wildlife',
                'conservation', 'preserve', 'overlook', 'viewpoint',
                'recreation', 'trail', 'lake', 'river', 'forest']

        if any(keyword in name_lower for keyword in good_keywords):
            return True

        return False

    return True

def calculate_stargazing_score(
    pollution_score: float,
    cloud_cover: Optional[float],
    tree_density: Optional[float] = None,
    pollution_weight: float = 0.6,
    cloud_weight: float = 0.3,
    tree_weight: float = 0.1
) -> float:

    # Convert pollution to quality (invert: low pollution = high quality)
    pollution_quality = 1.0 - pollution_score

    # Convert cloud cover to quality
    if cloud_cover is not None:
        cloud_quality = 1.0 - (cloud_cover / 100.0)
    else:
        cloud_quality = 0.5  # Neutral if unknown

    # Convert tree density to quality (low density = high quality for stargazing)
    if tree_density is not None:
        tree_quality = 1.0 - tree_density
    else:
        tree_quality = 0.5  # Neutral if unknown (was 0.0)

    # Weighted combination
    combined_score = (
        (pollution_quality * pollution_weight) +
        (cloud_quality * cloud_weight) +
        (tree_quality * tree_weight)
    )

    return combined_score

async def search_nearby_places(lat: float, lon: float, radius_meters: int = 5000) -> List[dict]:
    # Snap to coarse grid - places don't change that much over ~7 miles
    lat_rounded = round(lat, 1)
    lon_rounded = round(lon, 1)

    # Use rounded coords in cache key (already done by @cache_response)
    # and in actual API request
    return await _search_nearby_places_impl(lat_rounded, lon_rounded, radius_meters)

@cache_response(ttl_seconds=31536000, prefix="places")
async def _search_nearby_places_impl(lat: float, lon: float, radius_meters: int = 8000) -> List[dict]:
    if not settings.google_places_api_key or settings.google_places_api_key == "dummy_key_for_testing":
        logger.warning("Google Places API key not configured")
        return []

    url = "https://places.googleapis.com/v1/places:searchNearby"

    field_mask = "places.displayName,places.location,places.types,places.formattedAddress,places.id"

    headers = {
        'Content-Type': 'application/json',
        'X-Goog-Api-Key': settings.google_places_api_key,
        'X-Goog-FieldMask': field_mask  # THIS IS THE KEY TO COST SAVINGS
    }

    body = {
        "includedTypes": ['campground', 'park'],
        "maxResultCount": 20,
        "locationRestriction": {
            "circle": {
                "center": {
                    "latitude": lat,
                    "longitude": lon
                },
                "radius": radius_meters
            }
        }
    }
    places = []

    try:
        client = get_places_http_client()
        response = await client.post(url, json=body, headers=headers, timeout=10.0)
        response.raise_for_status()
        data = response.json()

        if data.get('places'):
            for place in data.get('places', []):
                display_name = place.get('displayName', {}).get('text', '')

                types = place.get('types', [])
                place_type = 'park' if 'park' in types else ('campground' if 'campground' in types else 'point_of_interest')

                if not is_stargazing_friendly(display_name, place_type):
                    continue

                location = place.get('location', {})

                places.append({
                    'name': display_name,
                    'lat': location.get('latitude'),
                    'lon': location.get('longitude'),
                    'place_type': place_type,
                    'rating': None,  # Not requested to save money
                    'address': place.get('formattedAddress'),
                    'place_id': place.get('id')
                })
    except Exception as e:
        logger.error(f"Error searching for places: {e}")
        return []

    return places

def _has_valid_coordinates(lat: Any, lon: Any) -> bool:
    """Return True if lat/lon are finite numbers within valid WGS84 bounds."""
    if (
        isinstance(lat, bool)
        or isinstance(lon, bool)
        or not isinstance(lat, (int, float))
        or not isinstance(lon, (int, float))
    ):
        return False
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return False
    return -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0


def _candidate_dedup_key(place: dict, lat: float, lon: float) -> tuple:
    """Return a deduplication key using place_id when present, else normalized name + rounded coords."""
    place_id = place.get('place_id')
    if isinstance(place_id, str):
        place_id = place_id.strip()
    if place_id:
        return ('place_id', place_id)

    normalized_name = ' '.join(place['name'].strip().lower().split())
    return ('fallback', normalized_name, round(lat, 4), round(lon, 4))


async def find_best_stargazing_spots(
    grid_points: List[Tuple[float, float]],
    pollution_scores: List[float],
    cloud_covers: Optional[List[Optional[float]]] = None,
    tree_density_scores: Optional[List[float]] = None,
    max_spots: int = 10,
    pollution_weight: float = 0.5,
    cloud_weight: float = 0.25,
    tree_weight: float = 0.25,
    polygon: Optional[Any] = None,
) -> List[dict]:
    if max_spots <= 0 or not grid_points:
        return []

    if cloud_covers is None:
        cloud_covers = [None] * len(grid_points)
    if tree_density_scores is None:
        tree_density_scores = [None] * len(grid_points)

    combined_scores = [
        calculate_stargazing_score(
            pollution,
            cloud,
            tree_density,
            pollution_weight,
            cloud_weight,
            tree_weight
        )
        for pollution, cloud, tree_density in zip(pollution_scores, cloud_covers, tree_density_scores)
    ]

    sorted_points = sorted(
        zip(grid_points, pollution_scores, cloud_covers, tree_density_scores, combined_scores),
        key=lambda x: x[4],
        reverse=True
    )

    top_points = sorted_points[:10]
    unique_cells = list(
        dict.fromkeys((round(lat, 1), round(lon, 1)) for (lat, lon), *_ in top_points)
    )

    semaphore = asyncio.Semaphore(5)

    async def fetch_cell_places(cell_lat: float, cell_lon: float) -> List[dict]:
        async with semaphore:
            return await search_nearby_places(cell_lat, cell_lon, radius_meters=8000)

    cell_results = await asyncio.gather(
        *(fetch_cell_places(cell_lat, cell_lon) for cell_lat, cell_lon in unique_cells)
    )

    priority_types = ['campground', 'park', 'point_of_interest']

    def place_priority(place: dict) -> int:
        try:
            return priority_types.index(place.get('place_type'))
        except ValueError:
            return len(priority_types)

    candidates: List[dict] = []
    seen_places = set()

    for places in cell_results:
        for place in sorted(places, key=place_priority):
            name = place.get('name')
            if not isinstance(name, str) or not name.strip():
                continue

            raw_lat = place.get('lat')
            raw_lon = place.get('lon')
            if not _has_valid_coordinates(raw_lat, raw_lon):
                continue

            lat = float(raw_lat)
            lon = float(raw_lon)

            if polygon is not None and not polygon.contains(Point(lon, lat)):
                continue

            dedup_key = _candidate_dedup_key(place, lat, lon)
            if dedup_key in seen_places:
                continue
            seen_places.add(dedup_key)

            spot = dict(place)
            spot['lat'] = lat
            spot['lon'] = lon
            candidates.append(spot)

    if not candidates:
        return []

    candidate_coords = [(spot['lat'], spot['lon']) for spot in candidates]

    candidate_pollution_scores, candidate_tree_scores = await asyncio.gather(
        asyncio.gather(*(get_light_pollution_score(lat, lon) for lat, lon in candidate_coords)),
        get_tree_density_scores_batch(candidate_coords),
    )
    candidate_cloud_covers = interpolate_cloud_cover_for_points(
        candidate_coords,
        grid_points,
        cloud_covers,
    )

    for spot, pollution, cloud, tree_density in zip(
        candidates,
        candidate_pollution_scores,
        candidate_cloud_covers,
        candidate_tree_scores,
    ):
        spot['pollution_score'] = pollution
        spot['cloud_cover'] = cloud
        spot['tree_density_score'] = tree_density
        spot['stargazing_score'] = calculate_stargazing_score(
            pollution,
            cloud,
            tree_density,
            pollution_weight=pollution_weight,
            cloud_weight=cloud_weight,
            tree_weight=tree_weight,
        )

    candidates.sort(key=lambda spot: (-spot['stargazing_score'], place_priority(spot)))
    return candidates[:max_spots]
