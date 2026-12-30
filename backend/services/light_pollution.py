import asyncio
import logging
import threading
from typing import Optional
from cache import cache_response
from config import settings
import rasterio
from rasterio.session import AWSSession
from rasterio.transform import rowcol
from rasterio.warp import transform_bounds
import numpy as np

logger = logging.getLogger(__name__)

_light_pollution_dataset = None
_dataset_stats = None
_light_pollution_lock = threading.Lock()

def load_light_pollution_data():
    global _light_pollution_dataset, _dataset_stats

    data_path = settings.light_pollution_data_path

    try:
        with _light_pollution_lock:
            if data_path.startswith('http'):
                logger.info(f"Loading data from S3: {data_path}")

                _light_pollution_dataset = rasterio.open(data_path)

                # aws_session = AWSSession(
                #     aws_access_key_id=settings.aws_access_key_id,
                #     aws_secret_access_key=settings.aws_secret_access_key
                # )
                # with rasterio.Env(aws_session):
                #     _light_pollution_dataset = rasterio.open(data_path)
            else:
                _light_pollution_dataset = rasterio.open(data_path)

            _dataset_stats = {
                'path': data_path,
                'size': f"{_light_pollution_dataset.width}x{_light_pollution_dataset.height}",
                'crs': str(_light_pollution_dataset.crs),
                'bounds': _light_pollution_dataset.bounds,
                'nodata': _light_pollution_dataset.nodata,
                'dtype': _light_pollution_dataset.dtypes[0]
            }

            logger.info(f"✓ Light pollution data loaded successfully")
            logger.info(f"  Source: {data_path}")

            return _light_pollution_dataset

    except Exception as e:
        logger.error(f"❌ Error loading light pollution data: {e}")
        import traceback
        traceback.print_exc()
        return None

def close_light_pollution_data():
    """Close the light pollution dataset to free resources"""
    global _light_pollution_dataset
    with _light_pollution_lock:
        if _light_pollution_dataset is not None:
            _light_pollution_dataset.close()
            _light_pollution_dataset = None
            logger.info("Light pollution dataset closed")


def _read_light_pollution_score_sync(lat: float, lon: float) -> Optional[float]:
    """Synchronously read and scale light pollution radiance under the dataset lock."""
    try:
        with _light_pollution_lock:
            dataset = _light_pollution_dataset
            if dataset is None:
                return None

            # Convert lat/lon to raster coordinates
            row, col = rowcol(dataset.transform, lon, lat)

            # Check if coordinates are within bounds
            if not (0 <= row < dataset.height and 0 <= col < dataset.width):
                logger.debug(
                    f"Coordinates ({lat}, {lon}) -> pixel ({row}, {col}) out of bounds "
                    f"(dataset size: {dataset.width}x{dataset.height})"
                )
                return None

            # Read the radiance value
            radiance = dataset.read(1, window=((row, row + 1), (col, col + 1)))[0, 0]
            nodata = dataset.nodata

        # Check for NoData
        if radiance == nodata or np.isnan(radiance):
            logger.debug(f"NoData at ({lat}, {lon}) -> pixel ({row}, {col}), using fallback")
            return None

        # Log raw value occasionally for debugging
        if np.random.random() < 0.01:  # 1% of the time
            logger.debug(f"Sample: ({lat:.4f}, {lon:.4f}) -> radiance={radiance:.4f}")

        # VIIRS data is in nanoWatts/cm²/sr
        # Typical range: 0-100+ for bright cities, 0.1-10 for rural/suburban
        # We'll use a logarithmic scale to compress the range

        if radiance <= 0:
            score = 0.0
        else:
            # Logarithmic scaling:
            # radiance=0.1 -> score≈0.15 (dark rural)
            # radiance=1.0 -> score≈0.4 (suburban)
            # radiance=10 -> score≈0.65 (city)
            # radiance=100 -> score≈0.9 (bright city center)
            score = np.log10(radiance + 1) / 2.3
            score = min(1.0, max(0.0, score))

        return float(score)

    except Exception as e:
        logger.error(f"Error reading raster at ({lat}, {lon}): {e}")
        logger.debug(f"Dataset stats: {_dataset_stats}")
        import traceback
        traceback.print_exc()
        return None


@cache_response(ttl_seconds=31536000, prefix="light_pollution")
async def _get_light_pollution_score_cached(lat: float, lon: float) -> float:
    """
    Get light pollution score (0-1) for a location.

    Returns:
        float: Pollution score from 0 (darkest) to 1 (brightest)
    """
    if _light_pollution_dataset is not None:
        score = await asyncio.to_thread(_read_light_pollution_score_sync, lat, lon)
        if score is not None:
            return score

    # Fallback to distance-based model
    return await _get_distance_based_score(lat, lon)

async def get_light_pollution_score(lat: float, lon: float) -> float:
    lat_rounded = round(lat, 2)
    lon_rounded = round(lon, 2)

    if np.random.random() < 0.01:  # 1% of requests
        logger.debug(
            f"Coordinate rounding: ({lat:.5f}, {lon:.5f}) → "
            f"({lat_rounded:.2f}, {lon_rounded:.2f})"
        )

    return await _get_light_pollution_score_cached(lat_rounded, lon_rounded)

async def _get_distance_based_score(lat: float, lon: float) -> float:
    """
    Fallback: Simple distance-based light pollution estimate.

    This is used when:
    - Raster data is not available
    - Coordinates are outside raster bounds
    - Raster value is NoData
    """
    cities = [
        (38.6270, -90.1994, 1.0),  # St. Louis
        (39.0997, -94.5786, 1.0),  # Kansas City
        (37.0902, -94.5135, 0.8),  # Springfield MO
        (38.9517, -92.3341, 0.7),  # Columbia MO
    ]

    min_pollution = 0.1

    for city_lat, city_lon, city_intensity in cities:
        distance = ((lat - city_lat)**2 + (lon - city_lon)**2)**0.5
        # Distance in degrees, roughly 69 miles per degree
        distance_miles = distance * 69

        if distance_miles < 100:
            pollution_contribution = city_intensity * (1 - (distance_miles / 100))
            min_pollution = max(min_pollution, pollution_contribution)

    return min(max(min_pollution, 0.0), 1.0)

def get_quality_description(score: float) -> str:
    if score <= 0.15:
        return "Excellent dark sky - ideal for stargazing"
    elif score <= 0.30:
        return "Very good - Milky Way clearly visible"
    elif score <= 0.50:
        return "Good - suitable for most astronomy"
    elif score <= 0.70:
        return "Moderate - brighter objects visible"
    else:
        return "Poor - significant light pollution"

def get_dataset_info() -> dict:
    """Get information about the loaded dataset for debugging"""
    with _light_pollution_lock:
        if _light_pollution_dataset is None:
            return {"status": "not_loaded"}

        return {
            "status": "loaded",
            **_dataset_stats
        }
