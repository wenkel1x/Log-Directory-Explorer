import time
import logging
from sqlalchemy import text,bindparam
from app import db
from app.constants import PROJECT_MAP
from app.services.schema_service import validate_table_name

logger = logging.getLogger(__name__)

def handle_cleanup_task(task_data):
    s_name = task_data.get('server_name')
    sh_name = task_data.get('share_name')
    s_id = task_data.get('scan_id')

    project_key = task_data.get('project_key', 'log_system').strip().lower()
    if project_key not in PROJECT_MAP:
        project_key = 'log_system'
    actual_bind_key = PROJECT_MAP[project_key]

    db_engine = db.engines[actual_bind_key]
    logger.info(f"Starting cleanup for DB Bind: [{actual_bind_key}], Server: [{s_name}], Share: [{sh_name}], ScanID: {s_id}")
    # 参数验证
    if not all([s_name, sh_name, s_id]):
        logger.error(f"Invalid cleanup task parameters: {task_data}")
        return
    try:
        all_tables = []
        with db_engine.begin() as conn:
            result = conn.execute(text("SHOW TABLES LIKE 'log_index_%'")).fetchall()
            for t_row in result:
                if t_row[0] != 'log_index_template':
                    all_tables.append(t_row[0])

        total_deleted = 0
        for table_name in all_tables:
            try:
                validate_table_name(table_name)
            except ValueError as e:
                logger.warning(f"[{actual_bind_key}] Skipping invalid table: {e}")
                continue

            while True:
                with db_engine.begin() as conn:
                    del_sql = text(f"""
                        DELETE FROM `{table_name}`
                        WHERE server_name = :s_name AND share_name = :sh_name AND last_scan_id != :s_id
                        LIMIT 5000
                    """)
                    res = conn.execute(del_sql, {"s_name": s_name, "sh_name": sh_name, "s_id": s_id})
                    count = res.rowcount
                    total_deleted += count
                if count < 5000:
                    break
                time.sleep(0.01)

        logger.info(f"[{actual_bind_key} CLEANUP] Log indices cleaned. Total deleted: {total_deleted}")
        logger.debug(f"[{actual_bind_key}] Extracting alive PNs with their respective years...")
        alive_pn_years = set()

        for table_name in all_tables:
            try:
                table_year = int(table_name.replace('log_index_', ''))
                validate_table_name(table_name)
            except ValueError:
                logger.warning(f"[{actual_bind_key}] Invalid table name: {table_name}")
                continue
            with db_engine.begin() as conn:
                pn_sql = text(f"SELECT DISTINCT pn FROM `{table_name}` WHERE server_name = :s_name AND share_name = :sh_name")
                rows = conn.execute(pn_sql, {"s_name": s_name, "sh_name": sh_name}).fetchall()
                for db_data_row in rows:
                    if db_data_row[0]:
                        alive_pn_years.add((table_year, db_data_row[0]))

        with db_engine.begin() as conn:
            current_tree_sql = text("""
                SELECT id, last_active_year, pn FROM `log_tree_data`
                WHERE server_name = :s_name AND share_name = :sh_name
            """)
            tree_rows = conn.execute(current_tree_sql, {"s_name": s_name, "sh_name": sh_name}).fetchall()

            ids_to_delete = []
            for t_id, t_year, t_pn in tree_rows:
                if (t_year, t_pn) not in alive_pn_years:
                    ids_to_delete.append(t_id)

            tree_deleted_count = 0
            if ids_to_delete:
                delete_stmt = text("DELETE FROM `log_tree_data` WHERE id IN :ids").bindparams(bindparam('ids', expanding=True))
                for i in range(0, len(ids_to_delete), 1000):
                    chunk = ids_to_delete[i:i+1000]
                    #conn.execute(text("DELETE FROM `log_tree_data` WHERE id IN :ids"), {"ids": tuple(chunk)})
                    res = conn.execute(delete_stmt, {"ids": chunk})
                    tree_deleted_count += res.rowcount
        logger.info(f"[{actual_bind_key} TREE CLEANUP] FINISH. Removed {tree_deleted_count} stale PN rows from log_tree_data.")
    except Exception as e:
        logger.error(f"Cleanup Error on [{actual_bind_key}]: {e}", exc_info=True)
