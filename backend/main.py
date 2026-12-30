import os
# CRITICAL: Set GDAL cache limit BEFORE any rasterio imports
# This prevents memory leaks from GDAL's internal caching on low-memory servers
os.environ.setdefault('GDAL_CACHEMAX', '64')  # 64 MB max cache

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from shapely.geometry import Point
from models.schemas import CustomSpot, HeatmapPoint, SpotRequest, SpotResponse, RecommendedSpot
from services.isochrone import (
    compute_adaptive_grid_spacing,
    get_search_area,
    generate_grid_points,
    polygon_to_geojson,
)
from services.light_pollution import (
    get_light_pollution_score,
    get_quality_description,
    load_light_pollution_data,
    close_light_pollution_data,
    get_dataset_info
)
from services.places import (
    calculate_stargazing_score,
    find_best_stargazing_spots,
    close_places_http_client,
)
from services.cloud_cover import get_cloud_cover, get_cloud_quality_score
from services.cloud_cover_strategy import (
    get_cloud_cover_for_area,
    estimate_api_calls,
    interpolate_cloud_cover_for_points,
)
from cache import get_cache_stats, cache_stats, init_redis, close_redis
from services.get_astronomy_details import get_astronomy_details
import logging
import asyncio
from datetime import datetime
from services.tree_density import load_tree_density_data, close_tree_density_data, get_tree_density_scores_batch
from services.conversion_utils import relative_weight
from tinydb import TinyDB, Query
from config import settings
import os
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
import json

# Create (or open) a database file
db = TinyDB('spots.json')
locations = db.table('locations')

# Configure logging based on environment
log_level = getattr(logging, settings.log_level.upper(), logging.INFO)
logging.basicConfig(
    level=log_level,
    format='%(levelname)s:     %(name)s - %(message)s'
)

logger = logging.getLogger(__name__)
logger.info(f"Logging configured at level: {settings.log_level.upper()}")

app = FastAPI(
    title="WhereToStargaze API",
    description="Find the best stargazing spots near you",
    version="1.0.0",
)

# Middleware to log cache stats periodically
class CacheStatsMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, log_every_n_requests: int = 10):
        super().__init__(app)
        self.log_every_n_requests = log_every_n_requests
        self.request_count = 0

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)

        # Only log for API requests (not health checks or static files)
        if request.url.path.startswith("/api/"):
            self.request_count += 1

            # Log aggregate stats every N requests
            if self.request_count % self.log_every_n_requests == 0:
                stats = cache_stats.get_stats()
                logger.info(
                    f"Cache Stats - Requests: {stats['total_requests']}, "
                    f"Hit Rate: {stats['hit_rate_percent']}%, "
                    f"Hits: {stats['hits']}, Misses: {stats['misses']}, "
                    f"Errors: {stats['errors']}"
                )

        return response

class RequestLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        # Log request details
        logger.info(f"Request: {request.method} {request.url.path}")

        # Log headers (optional)
        logger.debug(f"Headers: {dict(request.headers)}")

        # Log body for POST/PUT/PATCH requests
        if request.method in ["POST", "PUT", "PATCH"]:
            try:
                body = await request.body()
                # Decode and log the body
                if body:
                    try:
                        body_json = json.loads(body.decode())
                        logger.info(f"Request Body: {json.dumps(body_json, indent=2)}")
                    except json.JSONDecodeError:
                        logger.info(f"Request Body (raw): {body.decode()}")
                    finally:
                        # Help garbage collector by clearing references
                        body_json = None

                # IMPORTANT: Create a new request with the body for downstream processing
                async def receive():
                    return {"type": "http.request", "body": body}

                request._receive = receive
            except Exception as e:
                logger.error(f"Error reading request body: {e}")

        response = await call_next(request)
        return response

app.add_middleware(RequestLoggingMiddleware)

app.add_middleware(CacheStatsMiddleware, log_every_n_requests=10)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.on_event("startup")
async def startup_event():
    logger.info("Initializing Redis cache...")
    await init_redis()
    logger.info("Loading light pollution data...")
    load_light_pollution_data()
    logger.info("Loading tree density data...")
    load_tree_density_data()

@app.on_event("shutdown")
async def shutdown_event():
    logger.info("Shutting down and cleaning up resources...")
    await close_places_http_client()
    await close_redis()
    close_light_pollution_data()
    close_tree_density_data()
    db.close()
    logger.info("All resources closed successfully")

MAX_CUSTOM_SPOT_CLOUD_CONCURRENCY = 5


async def _get_custom_spot_cloud_covers(
    custom_spot_points: list[tuple[float, float]],
    grid_points: list[tuple[float, float]],
    grid_cloud_covers: list[float | None],
) -> list[float | None]:
    """
    Reuse nearest-neighbor cloud cover interpolated from the area grid stage.
    Fall back to bounded concurrent get_cloud_cover calls only when no valid
    grid cloud-cover samples exist.
    """
    if not custom_spot_points:
        return []

    has_valid_grid_samples = any(
        cloud is not None
        for _, cloud in zip(grid_points, grid_cloud_covers)
    )
    if has_valid_grid_samples:
        return interpolate_cloud_cover_for_points(
            custom_spot_points,
            grid_points,
            grid_cloud_covers,
        )

    semaphore = asyncio.Semaphore(MAX_CUSTOM_SPOT_CLOUD_CONCURRENCY)

    async def _fetch_bounded(lat: float, lon: float) -> float | None:
        async with semaphore:
            return await get_cloud_cover(lat, lon)

    return list(
        await asyncio.gather(
            *(_fetch_bounded(lat, lon) for lat, lon in custom_spot_points)
        )
    )


@app.post("/api/spots", response_model=SpotResponse)
async def get_stargazing_spots(request: SpotRequest):
    try:
        logger.info(
            f"Full request details - "
            f"latitude={request.latitude}, "
            f"longitude={request.longitude}, "
            f"drive_time_minutes={request.drive_time_minutes}, "
            f"radius_miles={request.radius_miles}, "
            f"pollution_weight={request.pollution_weight}, "
            f"cloud_weight={request.cloud_weight}, "
            f"tree_weight={request.tree_weight}"
        )

        polygon = await get_search_area(
            request.latitude,
            request.longitude,
            request.drive_time_minutes,
            request.radius_miles
        )

        grid_spacing_degrees = compute_adaptive_grid_spacing(polygon)
        grid_points = generate_grid_points(polygon, grid_spacing_degrees=grid_spacing_degrees)

        custom_spots = locations.all() # type: ignore
        spots_in_polygon = [
            spot for spot in custom_spots
            if polygon.contains(Point(spot['lon'], spot['lat']))
        ]
        custom_spot_points = [(spot['lat'], spot['lon']) for spot in spots_in_polygon]

        pollution_tasks = [
            get_light_pollution_score(lat, lon)
            for lat, lon in grid_points
        ]
        custom_pollution_tasks = [
            get_light_pollution_score(lat, lon)
            for lat, lon in custom_spot_points
        ]
        (
            pollution_scores,
            custom_pollution_scores,
            all_tree_scores,
            cloud_covers,
        ) = await asyncio.gather(
            asyncio.gather(*pollution_tasks),
            asyncio.gather(*custom_pollution_tasks),
            get_tree_density_scores_batch(grid_points + custom_spot_points),
            get_cloud_cover_for_area(
                grid_points,
                sample_strategy="sparse"
            ),
        )
        tree_scores = all_tree_scores[:len(grid_points)]
        custom_tree_scores = all_tree_scores[len(grid_points):]

        api_calls = estimate_api_calls(len(grid_points), "sparse")
        logger.info(f"Cloud cover: {api_calls} API calls for {len(grid_points)} points")

        relative_pollution_weight = relative_weight(request.pollution_weight, request.cloud_weight, request.tree_weight)
        relative_cloud_weight = relative_weight(request.cloud_weight, request.pollution_weight, request.tree_weight)
        relative_tree_weight = relative_weight(request.tree_weight, request.pollution_weight, request.cloud_weight)

        heatmap = [
            HeatmapPoint(lat=lat,
                         lon=lon,
                         pollution_score=score,
                         cloud_cover=cloud,
                         tree_density=tree,
                         stargazing_score=calculate_stargazing_score(
                            score,
                            cloud,
                            tree,
                            pollution_weight=relative_pollution_weight,
                            cloud_weight=relative_cloud_weight,
                            tree_weight=relative_tree_weight,
                        ))
            for (lat, lon), score, cloud, tree in zip(grid_points, pollution_scores, cloud_covers, tree_scores)
        ]

        best_spots, custom_cloud_covers = await asyncio.gather(
            find_best_stargazing_spots(
                grid_points,
                pollution_scores,
                cloud_covers,
                tree_scores,
                pollution_weight=relative_pollution_weight,
                cloud_weight=relative_cloud_weight,
                tree_weight=relative_tree_weight,
                max_spots=10
            ),
            _get_custom_spot_cloud_covers(
                custom_spot_points,
                grid_points,
                cloud_covers,
            ),
        )

        recommended_spots = [
            RecommendedSpot(
                name=spot['name'],
                lat=spot['lat'],
                lon=spot['lon'],
                pollution_score=spot['pollution_score'],
                cloud_cover=spot.get('cloud_cover'),
                tree_density_score=spot.get('tree_density_score'),
                stargazing_score=spot.get('stargazing_score'),
                place_type=spot['place_type'],
                rating=spot.get('rating'),
                address=spot.get('address') or get_quality_description(spot['pollution_score']),
                google_place_id=spot.get('place_id')
            )
            for spot in best_spots
        ]

        for spot, pollution, cloud_cover, tree_density in zip(
            spots_in_polygon,
            custom_pollution_scores,
            custom_cloud_covers,
            custom_tree_scores,
        ):
            lat, lon = spot['lat'], spot['lon']
            stargazing_score = calculate_stargazing_score(
                pollution,
                cloud_cover,
                tree_density,
                pollution,
            )
            recommended_spots.append(RecommendedSpot(
                name=spot['name'],
                lat=lat,
                lon=lon,
                pollution_score=pollution,
                cloud_cover=cloud_cover,
                tree_density_score=tree_density,
                stargazing_score=stargazing_score,
                place_type='custom_spot',
                rating=None,
                address='N/A',
                google_place_id='N/A'
            ))

        return SpotResponse(
            heatmap=heatmap,
            recommended_spots=recommended_spots,
            search_area=polygon_to_geojson(polygon),
            grid_spacing_degrees=grid_spacing_degrees,
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception("Error getting stargazing spots")
        raise HTTPException(status_code=500, detail="Internal server error")

def _require_debug_endpoints():
    if not settings.enable_debug_endpoints:
        raise HTTPException(status_code=404, detail="Not Found")

@app.get("/")
async def root():
    return {"message": "WhereToStargaze API is running", "docs": "/docs"}

@app.get("/health")
async def health():
    return {"status": "healthy"}

@app.get(
    "/cache/stats",
    dependencies=[Depends(_require_debug_endpoints)],
    include_in_schema=settings.enable_debug_endpoints,
)
async def get_cache_stats_endpoint():
    return await get_cache_stats()

@app.get("/api/astronomy")
async def get_astronomy(latitude: float, longitude: float, date: str = None, time: str = "20:00:00"):

    if date is None:
        date = datetime.now().strftime("%Y-%m-%d")

    try:
        celestial_bodies = await get_astronomy_details(latitude, longitude, date, time)
        return {"celestial_bodies": celestial_bodies}
    except HTTPException:
        raise
    except Exception:
        logger.exception("Error fetching astronomy details")
        raise HTTPException(status_code=500, detail="Internal server error")

@app.get(
    "/debug/dataset",
    dependencies=[Depends(_require_debug_endpoints)],
    include_in_schema=settings.enable_debug_endpoints,
)
async def debug_dataset():
    """Get information about the light pollution dataset"""
    return get_dataset_info()

@app.get(
    "/debug/tree-density",
    dependencies=[Depends(_require_debug_endpoints)],
    include_in_schema=settings.enable_debug_endpoints,
)
async def debug_tree_density(lat: float = 38.9634, lon: float = -92.3293):
    """Test tree density lookup for a specific location"""
    try:
        from services.tree_density import get_tree_density_score, _tree_dataset_stats

        score = await get_tree_density_score(lat, lon)

        return {
            "location": {"lat": lat, "lon": lon},
            "tree_density_score": score,
            "interpretation": {
                "score": score,
                "description": "0=no trees, 0.3=open, 0.6=moderate, 1.0=dense forest"
            },
            "dataset_info": _tree_dataset_stats if _tree_dataset_stats else {"status": "not_loaded"}
        }
    except HTTPException:
        raise
    except Exception:
        logger.exception("Error testing tree density")
        raise HTTPException(status_code=500, detail="Internal server error")

@app.get(
    "/debug/test-location",
    dependencies=[Depends(_require_debug_endpoints)],
    include_in_schema=settings.enable_debug_endpoints,
)
async def debug_test_location(lat: float = 38.9634, lon: float = -92.3293):
    """Test light pollution lookup for a specific location"""
    try:
        score = await get_light_pollution_score(lat, lon)
        description = get_quality_description(score)

        return {
            "location": {"lat": lat, "lon": lon},
            "pollution_score": score,
            "description": description,
            "dataset_info": get_dataset_info()
        }
    except HTTPException:
        raise
    except Exception:
        logger.exception("Error testing location")
        raise HTTPException(status_code=500, detail="Internal server error")

class CustomSpotBody(BaseModel):
    lat: float
    lon: float
    name: str

@app.post("/api/spots/custom")
async def add_custom_spot(body: CustomSpotBody):
    locations.insert({
        'name': body.name,
        'lat': body.lat,
        'lon': body.lon
    })
    return locations.all()

# debug delete
@app.delete("/api/spots/custom")
async def delete_custom_spots():
    return locations.remove()
