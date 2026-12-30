import asyncio
import httpx
from typing import Dict, List, Tuple, Optional
import logging
from config import settings
from cache import cache_response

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

async def find_best_stargazing_spots(
    grid_points: List[Tuple[float, float]],
    pollution_scores: List[float],
    cloud_covers: Optional[List[Optional[float]]] = None,
    tree_density_scores: Optional[List[float]] = None,
    max_spots: int = 10,
    pollution_weight: float = 0.5,
    cloud_weight: float = 0.25,
    tree_weight: float = 0.25
) -> List[dict]:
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
    places_by_cell: Dict[Tuple[float, float], List[dict]] = dict(
        zip(unique_cells, cell_results)
    )

    recommended_spots = []
    seen_places = set()

    priority_types = ['campground', 'park', 'point_of_interest']

    def place_priority(place):
        try:
            return priority_types.index(place['place_type'])
        except ValueError:
            return len(priority_types)

    for (lat, lon), pollution, cloud, tree_density, combined_score in top_points:
        cell = (round(lat, 1), round(lon, 1))
        places = places_by_cell.get(cell, [])
        places_sorted = sorted(places, key=place_priority)

        for place in places_sorted:
            place_id = place.get('place_id')

            if not place['name'] or (place_id and place_id in seen_places):
                continue

            if place_id:
                seen_places.add(place_id)

            spot = dict(place)
            spot['pollution_score'] = pollution
            spot['cloud_cover'] = cloud
            spot['tree_density_score'] = tree_density
            spot['stargazing_score'] = combined_score
            recommended_spots.append(spot)

            if len(recommended_spots) >= max_spots:
                return recommended_spots

    return recommended_spots
