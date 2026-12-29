import re
import logging
import threading

logger = logging.getLogger(__name__)
TABLE_NAME_PATTERN = re.compile(r"^log_index_\d{4}$")
_LOCAL_TABLE_CACHE = set()
_cache_lock = threading.Lock()

def validate_table_name(table_name):
    if not TABLE_NAME_PATTERN.match(table_name):
        raise ValueError(f"Invalid table name format: {table_name}")
    return table_name

def extract_year(log_time):
    try:
        if isinstance(log_time, str) and len(log_time) >= 4:
            year_str = log_time[:4]
            if year_str.isdigit():
                year = int(year_str)
                if 1900 <= year <= 2100:
                    return year_str
        logger.warning(f"Invalid year format: {log_time}")
    except Exception as e:
        logger.warning(f"Extract year failed: {e}")
    return "0000"
def is_table_cached(cache_key: str) -> bool:
    with _cache_lock:
        return cache_key in _LOCAL_TABLE_CACHE

def add_table_to_cache(cache_key: str):
    with _cache_lock:
        _LOCAL_TABLE_CACHE.add(cache_key)

def set_table_cache(new_cache_set: set):
    with _cache_lock:
        global _LOCAL_TABLE_CACHE
        _LOCAL_TABLE_CACHE = set(new_cache_set)

def get_table_cache_size() -> int:
    with _cache_lock:
        return len(_LOCAL_TABLE_CACHE)