from sqlalchemy import text
import calendar
import logging
from app.utils.db_selector import get_tenant_engine
from app.utils.utils import load_ip_map, CACHE_DIR
from app.utils.smb_pool import smb_pool
from app.services import memory_cache
from datetime import datetime
from app.services.search_service import get_years

logger = logging.getLogger(__name__)

def get_latest_year(project_key):
    years = get_years(project_key)
    if years:
        return int(years[0])
    return datetime.now().year


def _safe_year(project_key, year):
    if not year:
        return get_latest_year(project_key)
    if not str(year).isdigit():
        raise ValueError("Invalid year")
    year = int(year)
    if year < 2015:
        raise ValueError("Invalid year")
    if year > datetime.now().year + 15:
        raise ValueError("Invalid year")
    return year


def get_tree_base(project_key):
    if project_key in memory_cache.tree_cache:
        logger.debug(f"Tree Cache Hit [{project_key}]")
        return memory_cache.tree_cache[project_key]
    logger.debug(f"Tree Cache Miss [{project_key}]")
    engine = get_tenant_engine(project_key)
    sql = text("""
        SELECT DISTINCT
            server_name,
            share_name
        FROM log_tree_data
        ORDER BY server_name,
                 share_name
    """)
    with engine.connect() as conn:
        result = conn.execute(sql).fetchall()
    tree = {}
    for server_name, share_name in result:
        if server_name not in tree:
            tree[server_name] = []
        if share_name:
            tree[server_name].append(share_name)
    memory_cache.tree_cache[project_key] = tree
    logger.debug(f"Tree Cache Store [{project_key}]")
    return tree

def get_pns(project_key, server_name, share_name, year):
    engine = get_tenant_engine(project_key)
    safe_year = _safe_year(project_key,year)
    logger.debug(f"Loading PN [{server_name}] [{share_name}] [{safe_year}]")
    sql = text(f"""
        SELECT
            t.pn,
            (
                SELECT 1
                FROM log_index_{safe_year} l
                WHERE l.pn = t.pn
                AND l.server_name = :server_name
                AND l.share_name = :share_name
                LIMIT 1
            ) AS has_data
        FROM log_tree_data t
        WHERE t.server_name = :server_name
        AND t.share_name = :share_name
        ORDER BY has_data DESC,
                 t.pn ASC
    """)
    with engine.connect() as conn:
        rows = conn.execute(sql,{"server_name": server_name, "share_name": share_name}).fetchall()
    return [
        {
            "name": row[0],
            "has_data": bool(row[1])
        }
        for row in rows
    ]

def get_months(project_key, pn, year):
    safe_year = _safe_year(project_key,year)
    engine = get_tenant_engine(project_key)
    logger.debug(f"Loading Months [{pn}] [{safe_year}]")
    sql = text(f"""
        SELECT DISTINCT
            MONTH(log_time) AS mon
        FROM log_index_{safe_year}
        WHERE pn = :pn
        ORDER BY mon DESC
    """)
    with engine.connect() as conn:
        rows = conn.execute(sql,{"pn": pn}).fetchall()
    return [
        {
            "num": row[0],
            "name": calendar.month_abbr[row[0]]
        }
        for row in rows
    ]

def get_month_logs(project_key,pn,month,year):
    safe_year = _safe_year(project_key,year)
    month = int(month)
    start_dt = f"{safe_year}-{month:02d}-01 00:00:00"
    engine = get_tenant_engine(project_key)
    logger.debug(f"Loading Logs [{pn}] [{safe_year}-{month}]")
    sql = text(f"""
        SELECT
            sn,
            pn,
            server_name,
            relative_path,
            log_time,
            status,
            stage
        FROM log_index_{safe_year}
        WHERE pn = :pn
        AND log_time >= :start_dt
        AND log_time < DATE_ADD(
            :start_dt,
            INTERVAL 1 MONTH
        )
        ORDER BY log_time DESC
        LIMIT 2000
    """)
    with engine.connect() as conn:
        rows = conn.execute(sql,{"pn": pn, "start_dt": start_dt}).fetchall()
    return [
        {
            "sn": row[0],
            "pn": row[1],
            "server": row[2],
            "path": row[3],
            "last_time": (
                row[4].strftime(
                    '%Y-%m-%d %H:%M:%S'
                )
                if row[4]
                else ""
            ),
            "status": row[5],
            "stage": row[6]
        }
        for row in rows
    ]

def preview_log(project_key,server_name,rel_path):
    ip = load_ip_map().get(server_name)
    if not ip:
        raise ValueError(f"IP not found: {server_name}")
    local_file, _ = smb_pool.get_local_cache(server_name, rel_path, ip,CACHE_DIR, project_key=project_key)
    with open(local_file,"r",encoding="utf-8",errors="ignore") as f:
        return f.read()