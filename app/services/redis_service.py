# app/services/redis_service.py
import redis
import logging
logger = logging.getLogger(__name__)
_redis_client = None
def get_redis_client():
    global _redis_client
    if _redis_client is None:
        _redis_client = redis.Redis(
            host='127.0.0.1',
            port=6379,
            db=0,
            socket_connect_timeout=5,
            socket_keepalive=True,
            decode_responses=False,
            max_connections=10
        )
        _redis_client.ping()
        logger.info(
            "Redis connection established successfully"
        )
    return _redis_client