import asyncio
import hashlib
import inspect
import json
import logging
import re
import threading
from datetime import datetime
from functools import wraps
from typing import Any, Callable, Optional
from urllib.parse import unquote, urlsplit

import redis.asyncio as aioredis
from redis.exceptions import AuthenticationError, RedisError

from config import settings

logger = logging.getLogger(__name__)

_REDIS_URL_CREDENTIALS_RE = re.compile(r"(rediss?://[^:@/\s]*:)[^@/\s]+(@)")


def _redact_redis_credentials(message: str) -> str:
    """Redact Redis URL credentials and configured Redis password from error messages."""
    redacted = _REDIS_URL_CREDENTIALS_RE.sub(r"\1***\2", message)
    try:
        parsed_password = urlsplit(settings.redis_url).password
    except ValueError:
        parsed_password = None
    if parsed_password:
        for candidate in {parsed_password, unquote(parsed_password)}:
            if candidate:
                redacted = redacted.replace(candidate, "***")
    return redacted

# Cache statistics tracking
class CacheStats:
    def __init__(self):
        self.hits = 0
        self.misses = 0
        self.errors = 0
        self.start_time = datetime.now()
        self.by_function = {}
        self._lock = threading.Lock()

    def record_hit(self, func_name: str):
        with self._lock:
            self.hits += 1
            # Initialize function stats if not present (prevents unbounded growth)
            if func_name not in self.by_function:
                self.by_function[func_name] = {"hits": 0, "misses": 0}
            self.by_function[func_name]["hits"] += 1

    def record_miss(self, func_name: str):
        with self._lock:
            self.misses += 1
            # Initialize function stats if not present (prevents unbounded growth)
            if func_name not in self.by_function:
                self.by_function[func_name] = {"hits": 0, "misses": 0}
            self.by_function[func_name]["misses"] += 1

    def record_error(self):
        with self._lock:
            self.errors += 1

    def get_stats(self) -> dict:
        with self._lock:
            total_requests = self.hits + self.misses
            hit_rate = (self.hits / total_requests * 100) if total_requests > 0 else 0
            uptime = (datetime.now() - self.start_time).total_seconds()

            return {
                "total_requests": total_requests,
                "hits": self.hits,
                "misses": self.misses,
                "errors": self.errors,
                "hit_rate_percent": round(hit_rate, 2),
                "uptime_seconds": round(uptime, 2),
                "by_function": dict(self.by_function)
            }

    def reset(self):
        with self._lock:
            self.hits = 0
            self.misses = 0
            self.errors = 0
            self.start_time = datetime.now()
            self.by_function.clear()

cache_stats = CacheStats()

# Async Redis client managed by FastAPI lifecycle hooks (init_redis / close_redis).
# Remains None until initialized so importing this module never blocks on network I/O
# and tests without lifespan hooks cleanly fall back to uncached execution.
redis_client: Optional[aioredis.Redis] = None
_managed_client: Optional[aioredis.Redis] = None
_redis_client_loop: Optional[asyncio.AbstractEventLoop] = None


def _get_redis_client() -> Optional[aioredis.Redis]:
    """
    Return the active async Redis client if it is safe to use on the current event loop.

    If a lifecycle-managed client was bound to an event loop that has since closed
    (e.g. across multi-loop pytest runs), reset it to None to avoid RuntimeError.
    Directly injected test mocks (where redis_client is not _managed_client) are
    returned as-is.
    """
    global redis_client, _managed_client, _redis_client_loop

    client = redis_client
    if client is None:
        return None

    if client is _managed_client and _redis_client_loop is not None:
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            return None

        if _redis_client_loop is not current_loop:
            if _redis_client_loop.is_closed():
                logger.warning("Redis client was bound to a closed event loop; resetting client")
                redis_client = None
                _managed_client = None
                _redis_client_loop = None
                return None
            logger.warning("Redis client is bound to a different event loop; skipping cache")
            return None

    return client


async def init_redis() -> Optional[aioredis.Redis]:
    """
    Initialize and verify the async Redis client during application startup.
    Falls back cleanly to uncached operation if Redis is unavailable.
    """
    global redis_client, _managed_client, _redis_client_loop

    current_loop = asyncio.get_running_loop()

    # Clean up any previously managed client before creating a new one
    if redis_client is not None:
        await close_redis()

    client: Optional[aioredis.Redis] = None
    try:
        client = aioredis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_connect_timeout=5,
        )
        await client.ping()
        redis_client = client
        _managed_client = client
        _redis_client_loop = current_loop
        print("✓ Redis connected successfully")
        logger.info("Redis connected successfully")
        return redis_client
    except AuthenticationError:
        if client is not None:
            try:
                await client.aclose()
            except Exception:
                pass
        auth_msg = "⚠ Redis authentication failed: check REDIS_URL credentials"
        print(auth_msg)  # Keep print for startup visibility
        print("  Running without cache")
        logger.error(auth_msg)
        logger.warning("  Running without cache")
        redis_client = None
        _managed_client = None
        _redis_client_loop = None
        return None
    except (RedisError, OSError, asyncio.TimeoutError) as e:
        if client is not None:
            try:
                await client.aclose()
            except Exception:
                pass
        safe_error = _redact_redis_credentials(str(e))
        print(f"⚠ Redis connection failed: {safe_error}")  # Keep print for startup visibility
        print("  Running without cache")
        logger.warning(f"⚠ Redis connection failed: {safe_error}")
        logger.warning("  Running without cache")
        redis_client = None
        _managed_client = None
        _redis_client_loop = None
        return None


async def close_redis() -> None:
    """
    Close the async Redis client and release its connection pool during shutdown.
    """
    global redis_client, _managed_client, _redis_client_loop

    client = redis_client
    bound_loop = _redis_client_loop if client is _managed_client else None

    redis_client = None
    _managed_client = None
    _redis_client_loop = None

    if client is None:
        return

    if bound_loop is not None and bound_loop.is_closed():
        return

    try:
        if hasattr(client, "aclose"):
            await client.aclose()
        elif hasattr(client, "close"):
            result = client.close()
            if inspect.isawaitable(result):
                await result
        logger.info("Redis connection closed")
    except Exception as e:
        logger.warning(f"Error closing Redis client: {e}")


def generate_cache_key(prefix: str, *args, **kwargs) -> str:
    """
    Generate a unique cache key from function arguments.
    """
    # Create a string representation of all arguments
    key_data = f"{prefix}:{str(args)}:{str(sorted(kwargs.items()))}"
    # Hash it to keep keys short
    key_hash = hashlib.md5(key_data.encode()).hexdigest()
    return f"{prefix}:{key_hash}"


def cache_response(ttl_seconds: int = 3600, prefix: str = "cache"):
    """
    Decorator to cache function responses in Redis.

    Args:
        ttl_seconds: Time to live in seconds (default 1 hour)
        prefix: Cache key prefix for organization
    """
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        async def async_wrapper(*args, **kwargs) -> Any:
            client = _get_redis_client()
            # If Redis is not available, just call the function
            if client is None:
                return await func(*args, **kwargs)

            # Generate cache key
            cache_key = generate_cache_key(f"{prefix}:{func.__name__}", *args, **kwargs)

            try:
                # Try to get from cache
                cached = await client.get(cache_key)
                if cached:
                    logger.debug(f"✓ Cache hit: {cache_key}")
                    cache_stats.record_hit(func.__name__)
                    return json.loads(cached)
            except Exception as e:
                logger.error(f"Cache error: {_redact_redis_credentials(str(e))}")
                cache_stats.record_error()
                # If cache read fails, still return the result
                return await func(*args, **kwargs)

            # Cache miss - call function
            logger.debug(f"✗ Cache miss: {cache_key}")
            cache_stats.record_miss(func.__name__)
            result = await func(*args, **kwargs)

            # Store in cache (fail-open if cache write fails)
            try:
                await client.setex(
                    cache_key,
                    ttl_seconds,
                    json.dumps(result, default=str)  # default=str handles non-serializable types
                )
            except Exception as e:
                logger.error(f"Cache error: {_redact_redis_credentials(str(e))}")
                cache_stats.record_error()

            return result

        @wraps(func)
        def sync_wrapper(*args, **kwargs) -> Any:
            raise RuntimeError(
                f"@cache_response does not support synchronous function '{func.__name__}' "
                "with the redis.asyncio client. Convert the function to async or configure "
                "a dedicated synchronous Redis client."
            )

        # Return appropriate wrapper based on whether function is async
        if inspect.iscoroutinefunction(func):
            return async_wrapper
        else:
            return sync_wrapper

    return decorator


async def invalidate_cache(pattern: str) -> int:
    """
    Invalidate all cache keys matching a pattern.

    Args:
        pattern: Redis key pattern (e.g., "light_pollution:*")

    Returns:
        Number of keys deleted
    """
    client = _get_redis_client()
    if client is None:
        return 0

    try:
        keys = [key async for key in client.scan_iter(match=pattern)]
        if keys:
            deleted = await client.delete(*keys)
            logger.info(f"Invalidated {deleted} cache keys matching '{pattern}'")
            return deleted
        return 0
    except Exception as e:
        logger.error(f"Cache invalidation error: {e}")
        return 0


async def get_cache_stats() -> dict:
    """
    Get Redis cache statistics and aggregate hit/miss metrics.
    """
    stats = {
        "cache_performance": cache_stats.get_stats()
    }

    client = _get_redis_client()
    if client is None:
        stats["redis"] = {"status": "disconnected"}
        return stats

    try:
        info = await client.info()
        total_keys = await client.dbsize()
        stats["redis"] = {
            "status": "connected",
            "used_memory": info.get("used_memory_human"),
            "connected_clients": info.get("connected_clients"),
            "total_keys": total_keys,
        }
    except Exception as e:
        logger.error("Error retrieving Redis cache stats: %s", _redact_redis_credentials(str(e)))
        stats["redis"] = {"status": "error", "message": "Unable to retrieve cache stats"}

    return stats
