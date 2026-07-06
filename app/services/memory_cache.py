from cachetools import TTLCache

from app.constants import (
    YEAR_CACHE_TTL,
    SERVER_CACHE_TTL,
    TREE_CACHE_TTL
)

years_cache = TTLCache(
    maxsize=20,
    ttl=YEAR_CACHE_TTL
)

servers_cache = TTLCache(
    maxsize=20,
    ttl=SERVER_CACHE_TTL
)

tree_cache = TTLCache(
    maxsize=20,
    ttl=TREE_CACHE_TTL
)