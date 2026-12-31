import asyncio
import json
import logging
import threading
from typing import Optional, List, Tuple
import cache
from cache import cache_response, cache_stats, generate_cache_key
from config import settings
import rasterio
from rasterio.transform import rowcol
from rasterio.warp import transform
import numpy as np

logger = logging.getLogger(__name__)

TREE_DENSITY_CACHE_PREFIX = "tree_density"
TREE_DENSITY_CACHE_TTL_SECONDS = 31536000
_SAMPLE_CHUNK_SIZE = 4096

_tree_density_dataset = None
_tree_dataset_stats = None
_tree_density_lock = threading.Lock()

def load_tree_density_data():
    """Load TreeMap2022 ALSTK (Above-ground Live STocK) raster data"""
    global _tree_density_dataset, _tree_dataset_stats

    data_path = settings.tree_density_data_path

    try:
        with _tree_density_lock:
            if data_path.startswith('http'):
                logger.info(f"Loading data from S3: {data_path}")

                _tree_density_dataset = rasterio.open(data_path)

                # aws_session = AWSSession(
                #     aws_access_key_id=settings.aws_access_key_id,
                #     aws_secret_access_key=settings.aws_secret_access_key
                # )
                # with rasterio.Env(aws_session):
                #     _tree_density_dataset = rasterio.open(data_path)
            else:
                import os
                if not os.path.exists(data_path):
                    logger.warning(f"⚠️  Tree density data not found at {data_path}")
                    logger.info("Tree density features will be disabled. The app will still work normally.")
                    logger.info("To enable tree density: Download TreeMap2022_CONUS_ALSTK.tif and place it in data/tree_density/")
                    return None

                _tree_density_dataset = rasterio.open(data_path)

                _tree_dataset_stats = {
                    'path': data_path,
                    'size': f"{_tree_density_dataset.width}x{_tree_density_dataset.height}",
                    'crs': str(_tree_density_dataset.crs),
                    'bounds': _tree_density_dataset.bounds,
                    'nodata': _tree_density_dataset.nodata,
                    'dtype': _tree_density_dataset.dtypes[0]
                }

            logger.info(f"✓ Tree density data loaded successfully")
            logger.info(f"  Path: {data_path}")
            # logger.info(f"  Size: {_tree_dataset_stats['size']}")

            return _tree_density_dataset

    except Exception as e:
        logger.error(f"❌ Error loading tree density data: {e}")
        logger.info("Tree density features will be disabled. The app will still work normally.")
        return None

def close_tree_density_data():
    """Close the tree density dataset to free resources"""
    global _tree_density_dataset
    with _tree_density_lock:
        if _tree_density_dataset is not None:
            _tree_density_dataset.close()
            _tree_density_dataset = None
            logger.info("Tree density dataset closed")


def _read_tree_density_score_sync(lat: float, lon: float) -> float:
    """Synchronously transform coordinates and read a single tree density pixel under the dataset lock."""
    try:
        with _tree_density_lock:
            dataset = _tree_density_dataset
            if dataset is None:
                logger.warning("Tree density dataset not loaded, returning default 0.0")
                return 0.0  # If dataset not loaded, assume open sky

            # Transform lat/lon (EPSG:4326) to dataset CRS (EPSG:5070)
            xs, ys = transform('EPSG:4326', dataset.crs, [lon], [lat])
            x, y = xs[0], ys[0]

            logger.debug(f"Transformed ({lat}, {lon}) -> ({x:.2f}, {y:.2f}) in {dataset.crs}")

            # Convert projected coordinates to raster row/col
            row, col = rowcol(dataset.transform, x, y)

            logger.debug(f"Pixel coordinates: row={row}, col={col} (bounds: 0-{dataset.height}, 0-{dataset.width})")

            if not (0 <= row < dataset.height and 0 <= col < dataset.width):
                logger.debug(f"Coordinates ({lat}, {lon}) -> pixel ({row}, {col}) OUT OF BOUNDS")
                return 0.0  # Out of bounds = not in CONUS forest areas = assume open

            alstk_value = dataset.read(1, window=((row, row + 1), (col, col + 1)))[0, 0]
            nodata = dataset.nodata

        logger.debug(f"Raw ALSTK value: {alstk_value}, NoData value: {nodata}")

        if alstk_value == nodata or np.isnan(alstk_value):
            logger.debug(f"NoData at ({lat}, {lon}), assuming no forest cover (urban/water), returning 0.0")
            return 0.0  # NoData = no forest coverage = open sky = good for stargazing

        # ALSTK values typically range from 0-200+ tons/acre
        # Normalize to 0-1 scale
        # Higher values = denser forest (worse for stargazing due to blocked sky)
        normalized = min(alstk_value / 150.0, 1.0)

        logger.debug(f"SUCCESS: Tree density at ({lat}, {lon}) = {normalized:.3f} (raw ALSTK={alstk_value:.2f})")

        return float(normalized)

    except Exception as e:
        logger.error(f"Error reading tree density at ({lat}, {lon}): {e}")
        import traceback
        traceback.print_exc()
        return 0.0  # Error = assume open sky


@cache_response(ttl_seconds=31536000, prefix="tree_density")
async def get_tree_density_score(lat: float, lon: float) -> float:
    """
    Get tree density score (0-1) for a location.
    ALSTK = Above-ground Live Stock (tons per acre)

    Returns:
        float: Tree density from 0 (no trees) to 1 (dense forest)
    """
    if _tree_density_dataset is None:
        logger.warning("Tree density dataset not loaded, returning default 0.0")
        return 0.0  # If dataset not loaded, assume open sky

    return await asyncio.to_thread(_read_tree_density_score_sync, lat, lon)


def _sample_tree_density_points_sync(
    points: List[Tuple[float, float]],
    miss_indices: Optional[List[int]],
) -> Optional[List[Tuple[int, float]]]:
    """Synchronously transform and sample missed coordinates under the dataset lock."""
    with _tree_density_lock:
        dataset = _tree_density_dataset
        if dataset is None:
            return None

        # Sample only the requested coordinates in O(N) memory (chunked to keep peak RAM low)
        dtypes = getattr(dataset, 'dtypes', None)
        sample_dtype = np.dtype(dtypes[0]) if dtypes else np.float32
        nodata = dataset.nodata
        check_nodata = False
        if nodata is not None:
            try:
                check_nodata = not np.isnan(nodata)
            except TypeError:
                check_nodata = True

        sampled_results: List[Tuple[int, float]] = []
        total_misses = len(points) if miss_indices is None else len(miss_indices)
        for chunk_start in range(0, total_misses, _SAMPLE_CHUNK_SIZE):
            chunk_end = min(chunk_start + _SAMPLE_CHUNK_SIZE, total_misses)
            chunk_len = chunk_end - chunk_start

            if miss_indices is None:
                chunk_indices = range(chunk_start, chunk_end)
            else:
                chunk_indices = miss_indices[chunk_start:chunk_end]

            lats = [points[idx][0] for idx in chunk_indices]
            lons = [points[idx][1] for idx in chunk_indices]
            xs, ys = transform('EPSG:4326', dataset.crs, lons, lats)

            values = np.empty(chunk_len, dtype=sample_dtype)
            mask = np.zeros(chunk_len, dtype=bool)

            for pos, sample_val in enumerate(
                dataset.sample(zip(xs, ys), indexes=1, masked=True)
            ):
                if np.ma.isMaskedArray(sample_val):
                    mask[pos] = bool(np.ma.getmaskarray(sample_val).reshape(-1)[0])
                    values[pos] = sample_val.data.reshape(-1)[0]
                else:
                    values[pos] = np.asarray(sample_val).reshape(-1)[0]

            invalid = mask | np.isnan(values)
            if check_nodata:
                invalid |= (values == nodata)

            with np.errstate(invalid='ignore', divide='ignore'):
                normalized = np.minimum(values / 150.0, 1.0)
            normalized = np.where(invalid, 0.0, normalized)

            for idx, val in zip(chunk_indices, normalized):
                sampled_results.append((idx, float(val)))

        return sampled_results


# Batch processing for performance
async def get_tree_density_scores_batch(points: List[Tuple[float, float]]) -> List[float]:
    """Get tree density for multiple points efficiently using point sampling and batched Redis caching."""
    if _tree_density_dataset is None or len(points) == 0:
        return [0.0] * len(points)  # No dataset = assume open sky

    try:
        scores = [0.0] * len(points)
        miss_indices: Optional[List[int]] = None
        redis_client = cache._get_redis_client()
        cache_keys = None

        if redis_client is not None:
            cache_keys = [
                generate_cache_key(
                    f"{TREE_DENSITY_CACHE_PREFIX}:get_tree_density_score",
                    lat,
                    lon,
                )
                for lat, lon in points
            ]
            try:
                cached_values = await redis_client.mget(cache_keys)
                miss_indices = []
                for idx, cached_val in enumerate(cached_values):
                    if cached_val is not None:
                        try:
                            scores[idx] = float(json.loads(cached_val))
                            cache_stats.record_hit("get_tree_density_scores_batch")
                            continue
                        except (ValueError, TypeError) as e:
                            logger.error(f"Cache decode error for key {cache_keys[idx]}: {e}")
                            cache_stats.record_error()
                    cache_stats.record_miss("get_tree_density_scores_batch")
                    miss_indices.append(idx)
            except Exception as e:
                logger.error(f"Cache error in batch tree density lookup: {e}")
                cache_stats.record_error()
                miss_indices = None

        if miss_indices is not None and not miss_indices:
            return scores

        sampled_results = await asyncio.to_thread(
            _sample_tree_density_points_sync, points, miss_indices
        )
        if sampled_results is None:
            return scores

        for idx, val in sampled_results:
            scores[idx] = val

        if redis_client is not None and cache_keys is not None:
            write_indices = range(len(points)) if miss_indices is None else miss_indices
            try:
                async with redis_client.pipeline() as pipe:
                    for idx in write_indices:
                        pipe.setex(
                            cache_keys[idx],
                            TREE_DENSITY_CACHE_TTL_SECONDS,
                            json.dumps(scores[idx]),
                        )
                    await pipe.execute()
            except Exception as e:
                logger.error(f"Cache write error in batch tree density lookup: {e}")
                cache_stats.record_error()

        return scores

    except Exception as e:
        logger.error(f"Error in batch processing: {e}")
        import traceback
        traceback.print_exc()
        return [0.0] * len(points)  # Error = assume open
