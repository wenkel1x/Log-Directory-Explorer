
import logging
import time
from app.constants import PROJECT_MAP,MAX_TASK_RETRIES
from app.services.schema_service import validate_table_name, extract_year, is_table_cached, add_table_to_cache
from app import db
from sqlalchemy import text
import threading

cache_lock = threading.Lock()
logger = logging.getLogger(__name__)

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
                    try:
                        validate_table_name(t_name)
                    except ValueError as e:
                        logger.error(f"[{actual_bind_key}] Invalid table name in insert: {e}")
                        continue

                    sql = text(f"""
                        INSERT INTO `{t_name}`
                        (server_name, file_name, log_time, pn, sn, status, stage, relative_path, share_name, last_scan_id)
                        VALUES (:server_name, :file_name, :log_time, :pn, :sn, :status, :stage, :relative_path, :share_name, :last_scan_id)
                        ON DUPLICATE KEY UPDATE
                        status=VALUES(status), stage=VALUES(stage), log_time=VALUES(log_time), last_scan_id=VALUES(last_scan_id)
                    """)
                    conn.execute(sql, group)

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
            if ("1213" in str(e) or "1205" in str(e)) and attempt < 2:
                logger.warning(f"[*] [{actual_bind_key}] Deadlock detected, retrying (attempt {attempt + 1}/3)...")
                time.sleep(0.5 * (attempt + 1))
                continue
            logger.error(f"DB Error on [{actual_bind_key}]: {e}", exc_info=True)
            raise e
