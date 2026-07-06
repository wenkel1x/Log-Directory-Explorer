from datetime import datetime
from sqlalchemy import text
from app.utils.db_selector import get_tenant_engine
from app.utils.utils import get_target_year
from app.services import memory_cache
from app.constants import MIN_LOG_YEAR, MAX_FUTURE_YEAR_OFFSET

import logging

logger = logging.getLogger(__name__)

def safe_year(project_key, year):
    if not year:
        return get_latest_year(project_key)
    if not str(year).isdigit():
        raise ValueError("Invalid year")
    year = int(year)
    if year < MIN_LOG_YEAR:
        raise ValueError("Invalid year")
    if year > datetime.now().year + MAX_FUTURE_YEAR_OFFSET:
        raise ValueError("Invalid year")
    return year

def get_years(project_key):
    if project_key in memory_cache.years_cache:
        logger.debug(f"Years Cache Hit [{project_key}]")
        return memory_cache.years_cache[project_key]
    
    logger.debug(f"Years Cache Miss [{project_key}]")
    engine = get_tenant_engine(project_key)
    with engine.connect() as conn:
        result = conn.execute(
            text("SHOW TABLES LIKE 'log_index_2%'")
        ).fetchall()
    years = []
    for row in result:
        table_name = row[0]
        if table_name == "log_index_template": continue
        parts = table_name.split('_')
        if len(parts) >= 3 and parts[-1].isdigit():
            years.append(parts[-1])
    years = sorted(set(years), reverse=True)
    result_years = years or [get_target_year()]
    memory_cache.years_cache[project_key] = result_years
    return result_years

def get_latest_year(project_key):
    years = get_years(project_key)
    if years:
        return int(years[0])
    return datetime.now().year

def get_servers(project_key):
    if project_key in memory_cache.servers_cache:
        return memory_cache.servers_cache[project_key]
    engine = get_tenant_engine(project_key)
    sql = text("""
        SELECT DISTINCT server_name
        FROM log_tree_data
        ORDER BY server_name
    """)
    with engine.connect() as conn:
        rows = conn.execute(sql).fetchall()
    servers = [r[0] for r in rows if r[0]]
    memory_cache.servers_cache[project_key] = servers
    return servers