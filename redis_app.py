#!/usr/bin/env python3
import json
import time
import logging
from sqlalchemy import text
from app import create_ingestion_app, db
from app.services.schema_service import set_table_cache, get_table_cache_size
from app.services.redis_service import get_redis_client
from app.services.cleanup_service import handle_cleanup_task
from app.services.ingestion_service import process_batch_insert
from app.constants import (
    PROJECT_MAP,
    MAX_TASK_RETRIES,
    PAUSE_TIMEOUT_SECONDS,
    PAUSE_LOCK_SECONDS,
    REDIS_BRPOP_TIMEOUT
)

logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(name)s: %(message)s')
logger = logging.getLogger(__name__)
flask_app = create_ingestion_app()

def preload_table_cache():
    table_cache = set()
    for _, bind_key in PROJECT_MAP.items():
        try:
            engine = db.engines[bind_key]
            with engine.begin() as conn:
                rows = conn.execute(text("SHOW TABLES LIKE 'log_index_%'")).fetchall()
                for row in rows:
                    table_cache.add(f"{bind_key}:{row[0]}")
        except Exception as e:
            logger.warning(f"Cannot cache tables for [{bind_key}]: {e}")
    set_table_cache(table_cache)

def handle_task(redis_client, active_queue, raw_data):
    project_key = raw_data.get("project_key", "log_system").strip().lower()
    pause_key = f"{project_key}_pause"
    retry_count = 0
    while (redis_client.get(pause_key) == b"1" and retry_count < PAUSE_TIMEOUT_SECONDS):
        logger.debug(f"System paused for {project_key}, waiting... ({retry_count}/{PAUSE_TIMEOUT_SECONDS})")
        time.sleep(1)
        retry_count += 1
    if retry_count >= PAUSE_TIMEOUT_SECONDS:
        logger.error(f"Pause timeout for {project_key}")
        return False
    if raw_data.get("type") == "cleanup_task":
        redis_client.setex(pause_key, PAUSE_LOCK_SECONDS, "1")
        try:
            handle_cleanup_task(raw_data)
        finally:
            redis_client.delete(pause_key)
        return True
    try:
        process_batch_insert(raw_data)
        return True
    except Exception as e:
        logger.error(f"Batch insert failed: {e}", exc_info=True)
        retries = (raw_data.get("retries", 0) + 1)
        if retries <= MAX_TASK_RETRIES:
            raw_data["retries"] = retries
            redis_client.lpush(active_queue, json.dumps(raw_data))
            logger.warning(f"Task retried {retries}/{MAX_TASK_RETRIES}")
        else:
            redis_client.lpush(f"{active_queue}:dead_letter", json.dumps(raw_data))
            logger.critical("Task exceeded max retries")
        return False

def start_worker():
    with flask_app.app_context():
        preload_table_cache()
        listen_queues = [f"log_upload_queue:{p}" for p in PROJECT_MAP.keys()]
        redis_client = get_redis_client()
        logger.info("Redis Worker Started")
        logger.info(f"Listening Queues: {listen_queues}")
        logger.info(f"Cached tables: {get_table_cache_size()}")

        while True:
            try:
                res = redis_client.brpop(listen_queues, timeout=REDIS_BRPOP_TIMEOUT)
                if not res:
                    continue
                active_queue = (res[0].decode("utf-8"))
                try:
                    raw_data = json.loads(res[1])
                except json.JSONDecodeError as e:
                    logger.error(f"Invalid task JSON from {active_queue}: {e}")
                    continue
                handle_task(redis_client, active_queue, raw_data)
            except Exception as e:
                logger.error(f"Worker Error: {e}", exc_info=True)
                time.sleep(1)

if __name__ == "__main__":
    try:
        start_worker()
    except KeyboardInterrupt:
        logger.info("Worker interrupted")
    except Exception as e:
        logger.critical(f"Fatal worker error: {e}", exc_info=True)
        raise