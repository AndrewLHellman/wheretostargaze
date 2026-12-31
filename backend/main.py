import os
# CRITICAL: Set GDAL cache limit BEFORE any rasterio imports
# This prevents memory leaks from GDAL's internal caching on low-memory servers
os.environ.setdefault('GDAL_CACHEMAX', '64')  # 64 MB max cache

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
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
from cache import get_cache_stats, cache_stats, init_redis, close_redis, _get_redis_client
from services.get_astronomy_details import get_astronomy_details
from collections import deque
import hmac
import math
import time
import logging
import asyncio
from datetime import datetime
from typing import Any
from services.tree_density import load_tree_density_data, close_tree_density_data, get_tree_density_scores_batch
from services.conversion_utils import relative_weight
from tinydb import TinyDB, Query
from config import settings
import os
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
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


def _sanitize_for_json(value: Any) -> Any:
    """Replace non-finite floats (NaN/Inf) with string representations for JSON responses."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {k: _sanitize_for_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_for_json(v) for v in value]
    if isinstance(value, tuple):
        return [_sanitize_for_json(v) for v in value]
    return value


@app.exception_handler(RequestValidationError)
async def request_validation_exception_handler(request: Request, exc: RequestValidationError):
    sanitized_errors = _sanitize_for_json(exc.errors())
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": jsonable_encoder(sanitized_errors)},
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

MAX_REQUEST_BODY_BYTES = 64 * 1024  # 64 KiB
MAX_LOGGED_BODY_CHARS = 1024  # 1 KiB
SENSITIVE_HEADERS = frozenset({
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
    "x-auth-token",
})


def _sanitize_log_value(value: str) -> str:
    """Escape control and non-printable characters to prevent log injection."""
    escaped: list[str] = []
    for ch in value:
        code = ord(ch)
        if ch == "\r":
            escaped.append("\\r")
        elif ch == "\n":
            escaped.append("\\n")
        elif ch == "\t":
            escaped.append("\\t")
        elif code < 0x20 or code == 0x7F or not ch.isprintable():
            if code <= 0xFF:
                escaped.append(f"\\x{code:02x}")
            elif code <= 0xFFFF:
                escaped.append(f"\\u{code:04x}")
            else:
                escaped.append(f"\\U{code:08x}")
        else:
            escaped.append(ch)
    return "".join(escaped)


def _redact_headers(headers) -> dict[str, str]:
    """Redact sensitive header values and sanitize keys/values for safe logging."""
    redacted: dict[str, str] = {}
    for key, value in headers.items():
        safe_key = _sanitize_log_value(str(key))
        if str(key).lower() in SENSITIVE_HEADERS:
            redacted[safe_key] = "[REDACTED]"
        else:
            redacted[safe_key] = _sanitize_log_value(str(value))
    return redacted


def _format_body_preview(
    body: bytes,
    max_chars: int = MAX_LOGGED_BODY_CHARS,
) -> tuple[str, bool]:
    """Decode, single-line format, sanitize, and truncate a request body for logging."""
    decoded = body.decode("utf-8", errors="replace")
    is_json = False
    try:
        parsed = json.loads(decoded)
        rendered = json.dumps(parsed, separators=(",", ":"), ensure_ascii=False)
        is_json = True
    except json.JSONDecodeError:
        rendered = decoded

    truncated_input = len(rendered) > max_chars
    sanitized = _sanitize_log_value(rendered[: max_chars + 1] if truncated_input else rendered)
    if truncated_input or len(sanitized) > max_chars:
        sanitized = f"{sanitized[:max_chars]}... [truncated, {len(body)} bytes total]"
    return sanitized, is_json


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    def __init__(
        self,
        app,
        max_body_bytes: int = MAX_REQUEST_BODY_BYTES,
        max_logged_body_chars: int = MAX_LOGGED_BODY_CHARS,
    ):
        super().__init__(app)
        self.max_body_bytes = max_body_bytes
        self.max_logged_body_chars = max_logged_body_chars

    async def dispatch(self, request: Request, call_next):
        safe_method = _sanitize_log_value(request.method)
        safe_path = _sanitize_log_value(request.url.path)

        # Log request details
        logger.info(f"Request: {safe_method} {safe_path}")

        # Log redacted headers at DEBUG level only
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(f"Headers: {_redact_headers(request.headers)}")

        # Bound and log body for POST/PUT/PATCH requests
        if request.method in {"POST", "PUT", "PATCH"}:
            content_length = request.headers.get("content-length")
            if content_length is not None:
                try:
                    if int(content_length) > self.max_body_bytes:
                        logger.warning(
                            f"Rejected oversized request body: {safe_method} {safe_path} "
                            f"(content-length={_sanitize_log_value(content_length)} > {self.max_body_bytes})"
                        )
                        return JSONResponse(
                            status_code=413,
                            content={"detail": "Request body too large"},
                        )
                except ValueError:
                    pass

            try:
                chunks = bytearray()
                async for chunk in request.stream():
                    if len(chunks) + len(chunk) > self.max_body_bytes:
                        logger.warning(
                            f"Rejected oversized streamed request body: {safe_method} {safe_path} "
                            f"(limit={self.max_body_bytes} bytes)"
                        )
                        return JSONResponse(
                            status_code=413,
                            content={"detail": "Request body too large"},
                        )
                    chunks.extend(chunk)
                body = bytes(chunks)

                if body:
                    preview, is_json = _format_body_preview(body, self.max_logged_body_chars)
                    if is_json:
                        logger.info(f"Request Body: {preview}")
                    else:
                        logger.info(f"Request Body (raw): {preview}")

                # Preserve the full body for downstream handlers
                request._body = body
                body_sent = False

                async def receive():
                    nonlocal body_sent
                    if not body_sent:
                        body_sent = True
                        return {"type": "http.request", "body": body, "more_body": False}
                    return {"type": "http.request", "body": b"", "more_body": False}

                request._receive = receive
            except Exception as e:
                logger.error(f"Error reading request body: {_sanitize_log_value(str(e))}")

        response = await call_next(request)
        return response

app.add_middleware(RequestLoggingMiddleware)

app.add_middleware(CacheStatsMiddleware, log_every_n_requests=10)

CORS_ALLOW_METHODS = ["GET", "POST", "OPTIONS"]
CORS_ALLOW_HEADERS = ["Content-Type", "Accept", "Authorization", "X-Custom-Spot-Token"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_allowed_origins,
    allow_methods=CORS_ALLOW_METHODS,
    allow_headers=CORS_ALLOW_HEADERS,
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
MAX_CUSTOM_SPOTS_PER_SEARCH = 10
MAX_CUSTOM_SPOT_NAME_LENGTH = 100
MAX_RATE_LIMIT_TRACKED_CLIENTS = 1000

_in_memory_rate_limits: dict[str, deque[float]] = {}


def _is_valid_custom_spot_record(spot: Any) -> bool:
    """Validate a persisted custom spot record from spots.json before use."""
    if not isinstance(spot, dict):
        return False

    lat = spot.get("lat")
    lon = spot.get("lon")
    name = spot.get("name")

    if (
        isinstance(lat, bool)
        or isinstance(lon, bool)
        or not isinstance(lat, (int, float))
        or not isinstance(lon, (int, float))
    ):
        return False

    if not (math.isfinite(lat) and math.isfinite(lon)):
        return False

    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return False

    if not isinstance(name, str):
        return False

    stripped_name = name.strip()
    if not (1 <= len(stripped_name) <= MAX_CUSTOM_SPOT_NAME_LENGTH):
        return False

    return True


def _filter_valid_custom_spots_in_polygon(
    custom_spots: list[Any],
    polygon: Any,
    max_spots: int = MAX_CUSTOM_SPOTS_PER_SEARCH,
) -> list[dict]:
    """
    Filter persisted custom spots to valid records within the search polygon,
    capped to at most max_spots entries to bound downstream API/raster fan-out.
    """
    if max_spots <= 0:
        return []

    matched: list[dict] = []
    for spot in custom_spots:
        if not _is_valid_custom_spot_record(spot):
            continue
        if polygon.contains(Point(spot["lon"], spot["lat"])):
            matched.append(
                {
                    "name": spot["name"].strip(),
                    "lat": float(spot["lat"]),
                    "lon": float(spot["lon"]),
                }
            )
            if len(matched) >= max_spots:
                break
    return matched


def _extract_write_token(request: Request) -> str | None:
    """Extract bearer or custom header token from the incoming request."""
    auth_header = request.headers.get("authorization")
    if auth_header:
        parts = auth_header.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            return parts[1].strip() or None

    header_token = request.headers.get("x-custom-spot-token")
    if header_token:
        return header_token.strip() or None

    return None


def require_custom_spot_write_auth(request: Request) -> None:
    """Require a configured server-side write token for custom spot mutations."""
    expected_token = (settings.custom_spot_write_token or "").strip()
    if not expected_token:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Custom spot writes are disabled",
        )

    provided_token = _extract_write_token(request)
    if not provided_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not hmac.compare_digest(provided_token, expected_token):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid authentication credentials",
        )


def _check_in_memory_rate_limit(
    client_id: str,
    max_requests: int,
    window_seconds: int,
) -> bool:
    """Return True if the request is allowed under the in-memory sliding window."""
    now = time.monotonic()
    cutoff = now - window_seconds

    if len(_in_memory_rate_limits) >= MAX_RATE_LIMIT_TRACKED_CLIENTS and client_id not in _in_memory_rate_limits:
        expired_clients = [
            cid
            for cid, timestamps in _in_memory_rate_limits.items()
            if not timestamps or timestamps[-1] <= cutoff
        ]
        for cid in expired_clients:
            del _in_memory_rate_limits[cid]

    bucket = _in_memory_rate_limits.setdefault(client_id, deque())
    while bucket and bucket[0] <= cutoff:
        bucket.popleft()

    if len(bucket) >= max_requests:
        return False

    bucket.append(now)
    return True


async def enforce_custom_spot_rate_limit(request: Request) -> None:
    """Enforce per-client rate limiting using Redis with clean in-memory fallback."""
    max_requests = settings.custom_spot_rate_limit_max_requests
    window_seconds = settings.custom_spot_rate_limit_window_seconds
    client_id = request.client.host if request.client and request.client.host else "unknown"

    client = _get_redis_client()
    if client is not None:
        key = f"rate_limit:custom_spot:{client_id}"
        try:
            count = await client.incr(key)
            if count == 1:
                await client.expire(key, window_seconds)
            if count > max_requests:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Rate limit exceeded. Try again later.",
                )
            return
        except HTTPException:
            raise
        except Exception as e:
            logger.warning(f"Redis rate limit check failed, falling back to in-memory limiter: {e}")

    if not _check_in_memory_rate_limit(client_id, max_requests, window_seconds):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded. Try again later.",
        )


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
        spots_in_polygon = _filter_valid_custom_spots_in_polygon(
            custom_spots,
            polygon,
            max_spots=MAX_CUSTOM_SPOTS_PER_SEARCH,
        )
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
                max_spots=10,
                polygon=polygon,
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
                pollution_weight=relative_pollution_weight,
                cloud_weight=relative_cloud_weight,
                tree_weight=relative_tree_weight,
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
    model_config = ConfigDict(str_strip_whitespace=True)

    lat: float = Field(..., ge=-90, le=90, allow_inf_nan=False)
    lon: float = Field(..., ge=-180, le=180, allow_inf_nan=False)
    name: str = Field(..., min_length=1, max_length=MAX_CUSTOM_SPOT_NAME_LENGTH)


@app.post(
    "/api/spots/custom",
    status_code=status.HTTP_201_CREATED,
    response_model=CustomSpot,
    dependencies=[
        Depends(require_custom_spot_write_auth),
        Depends(enforce_custom_spot_rate_limit),
    ],
)
async def add_custom_spot(body: CustomSpotBody):
    if len(locations) >= settings.custom_spot_max_records:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Maximum number of custom spots reached",
        )

    new_spot = {
        "name": body.name,
        "lat": body.lat,
        "lon": body.lon,
    }
    locations.insert(new_spot)
    return new_spot
