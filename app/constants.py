from cachetools import TTLCache

# Cache
YEAR_CACHE_TTL = 3600       # 1 hour
SERVER_CACHE_TTL = 600      # 10 minutes
TREE_CACHE_TTL = 300        # 5 minutes

# Search
MAX_BATCH_SN = 500

# Tree
MAX_MONTH_LOGS = 2000

# SMB Cache
MAX_CACHE_GB = 1.5
MAX_CACHE_BYTES = MAX_CACHE_GB * 1024 * 1024 * 1024


# Year Validation
MIN_LOG_YEAR = 2015
MAX_FUTURE_YEAR_OFFSET = 15

#redis
PROJECT_MAP = {
    'log_system': 'log_system',
    'ict_log_system': 'ict_log_system',
}

MAX_TASK_RETRIES = 3
PAUSE_TIMEOUT_SECONDS = 30
PAUSE_LOCK_SECONDS = 3600
REDIS_BRPOP_TIMEOUT = 5