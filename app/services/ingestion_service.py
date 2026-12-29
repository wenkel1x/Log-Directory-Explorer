
import logging
import time
from app.constants import PROJECT_MAP,MAX_TASK_RETRIES
from app.services.schema_service import validate_table_name, extract_year, is_table_cached, add_table_to_cache
from app import db
from sqlalchemy import text
import threading

cache_lock = threading.Lock()
logger = logging.getLogger(__name__)
CHUNK_SIZE = 500
retryable_errors = (
    "1213",   # Deadlock
    "1205",   # Lock wait timeout
    "2013",   # Lost connection to MySQL
    "2006",   # MySQL server has gone away
)
def process_batch_insert(data):
    items_list = data.get('items', [])
    scan_id = data.get('scan_id', 0)
    if not items_list:
        logger.debug("Empty items list received")
        return

    project_key = data.get('project_key', 'log_system').strip().lower()
    if project_key not in PROJECT_MAP:
        project_key = 'log_system'

    actual_bind_key = PROJECT_MAP[project_key]
    db_engine = db.engines[actual_bind_key]

    table_groups = {}
    tree_updates = {}

    for item in items_list:
        item.setdefault("fixture_id", None)
        item.setdefault("error_code", None)
        log_time = item.get('log_time', '')
        year = extract_year(log_time)
        if year == "0000":
            logger.warning(f"[{actual_bind_key}] Skip invalid log_time: {log_time}")
            continue

        t_name = f"log_index_{year}"
        cache_key = f"{actual_bind_key}:{t_name}"
        # 使用函数式查询缓存
        if not is_table_cached(cache_key):
            with cache_lock:
                # Double-Check 锁定双重检查
                if not is_table_cached(cache_key):
                    try:
                        validate_table_name(t_name)
                        with db_engine.begin() as conn:
                            conn.execute(text(f"CREATE TABLE IF NOT EXISTS `{t_name}` LIKE `log_index_template`"))
                        # 使用函数添加至缓存
                        add_table_to_cache(cache_key)
                        logger.info(f"[{actual_bind_key}] Created new table: {t_name}")
                    except Exception as e:
                        logger.error(f"[{actual_bind_key}] Failed to create table {t_name}: {e}")
                        continue

        item['last_scan_id'] = scan_id
        table_groups.setdefault(t_name, []).append(item)

        tree_key = (item.get('server_name'), item.get('share_name'), item.get('pn'))
        if all(tree_key):
            try:
                tree_updates[tree_key] = max(tree_updates.get(tree_key, 0), int(year))
            except ValueError:
                logger.warning(f"[{actual_bind_key}] Invalid year in tree_updates: {year}")

    for attempt in range(MAX_TASK_RETRIES):
        try:
            with db_engine.begin() as conn:
                for t_name, group in table_groups.items():
                    logger.debug(f"[{actual_bind_key}] {t_name} records={len(group)}")
                    try:
                        validate_table_name(t_name)
                    except ValueError as e:
                        logger.error(f"[{actual_bind_key}] Invalid table name in insert: {e}")
                        continue

                    sql = text(f"""
                        INSERT INTO `{t_name}`
                        (server_name, file_name, log_time, pn, sn, fixture_id, error_code, status, stage, relative_path, share_name, last_scan_id)
                        VALUES (:server_name, :file_name, :log_time, :pn, :sn, :fixture_id, :error_code, :status, :stage, :relative_path, :share_name, :last_scan_id)
                        ON DUPLICATE KEY UPDATE
                        fixture_id = IFNULL(VALUES(fixture_id), fixture_id), 
                        error_code = IFNULL(VALUES(error_code), error_code),
                        status=VALUES(status), stage=VALUES(stage), last_scan_id=VALUES(last_scan_id)
                    """)
                    #conn.execute(sql, group)
                    for i in range(0,len(group),CHUNK_SIZE):
                        chunk = group[i:i + CHUNK_SIZE]
                        conn.execute(sql,chunk)
                if tree_updates:
                    path_params = [{"sn": k[0], "sh": k[1], "pn": k[2], "yr": v} for k, v in tree_updates.items()]
                    conn.execute(text("""
                        INSERT INTO log_tree_data (server_name, share_name, pn, last_active_year)
                        VALUES (:sn, :sh, :pn, :yr)
                        ON DUPLICATE KEY UPDATE last_active_year = GREATEST(last_active_year, VALUES(last_active_year))
                    """), path_params)

            logger.debug(f"[{time.strftime('%H:%M:%S')}] [{actual_bind_key}] Successfully inserted {len(items_list)} items.")
            return
        except Exception as e:
            error_text = str(e)
            if any(code in error_text for code in retryable_errors)and attempt < MAX_TASK_RETRIES - 1:
                logger.warning(f"[{actual_bind_key}] Retryable DB error (attempt {attempt + 1}/ {MAX_TASK_RETRIES}): {e}")
                time.sleep(0.5 * (attempt + 1))
                continue
            logger.error(f"DB Error on [{actual_bind_key}]: {e}",exc_info=True)
            raise