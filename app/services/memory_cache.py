from cachetools import TTLCache

years_cache = TTLCache(
    maxsize=20,
    ttl=600
)

servers_cache = TTLCache(
    maxsize=20,
    ttl=300
)

tree_cache = TTLCache(
    maxsize=20,
    ttl=300
)