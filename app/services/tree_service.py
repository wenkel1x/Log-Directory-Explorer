# app/services/tree_service.py
from sqlalchemy import text
import calendar
from app.utils.db_selector import get_tenant_engine
from app.utils.utils import get_target_year, load_ip_map, CACHE_DIR
from app.utils.smb_pool import smb_pool

def get_tree_base(project_key):
    engine = get_tenant_engine(project_key)
    sql = text("SELECT DISTINCT server_name, share_name FROM log_tree_data")

    with engine.connect() as conn:
        results = conn.execute(sql).fetchall()
    tree = {}
    for srv, shr in results:
        if srv not in tree: 
            tree[srv] = []
        if shr: 
            tree[srv].append(shr)
    return tree

def get_pns(project_key, srv, shr):
    year = get_target_year()
    engine = get_tenant_engine(project_key)

    # 动态表名防注入/报错：强制过滤
    safe_year = str(year) if str(year).isdigit() else "2026"

    sql = text(f"""
        SELECT t.pn,
        (
            SELECT 1 FROM log_index_{safe_year} l
            WHERE l.pn = t.pn
              AND l.server_name = :s
              AND l.share_name = :sh
            LIMIT 1
        ) as has_data
        FROM log_tree_data t
        WHERE t.server_name = :s
          AND t.share_name = :sh
        ORDER BY has_data DESC, t.pn ASC
    """)
    with engine.connect() as conn:
        results = conn.execute(sql, {"s": srv, "sh": shr}).fetchall()
    return [{"name": row[0], "has_data": bool(row[1])} for row in results]

def get_months(project_key, pn, year):
    if not year or not str(year).isdigit():
        year = get_target_year()
    safe_year = int(year)
    engine = get_tenant_engine(project_key)
    sql = text(f"SELECT DISTINCT MONTH(log_time) as mon FROM log_index_{safe_year} WHERE pn=:p ORDER BY mon DESC")
    with engine.connect() as conn:
        res = conn.execute(sql, {"p": pn}).fetchall()
    return [{"num": row[0], "name": calendar.month_abbr[row[0]]} for row in res]

def get_month_logs(project_key, pn, mon, year):
    if not year or not str(year).isdigit():
        year = get_target_year()
    if not mon or not str(mon).isdigit():
        mon = 1

    safe_year = int(year)
    start_dt = f"{safe_year}-{int(mon):02d}-01 00:00:00"

    engine = get_tenant_engine(project_key)
    sql = text(f"""
        SELECT sn, pn, server_name, relative_path, log_time, status, stage 
        FROM log_index_{safe_year} 
        WHERE pn=:p AND log_time >= :start 
          AND log_time < DATE_ADD(:start, INTERVAL 1 MONTH) 
        ORDER BY log_time DESC LIMIT 2000
    """)
    with engine.connect() as conn:
        res = conn.execute(sql, {"p": pn, "start": start_dt}).fetchall()
    # 只组装数据，不调用 url_for
    return [{
        "sn": r[0], "pn": r[1], "server": r[2], "path": r[3],
        "last_time": r[4].strftime('%Y-%m-%d %H:%M:%S') if r[4] else "", 
        "status": r[5], "stage": r[6]
    } for r in res]

def preview_log(project_key, server_name, rel_path):
    get_tenant_engine(project_key)
    ip = load_ip_map().get(server_name)
    if not ip: 
        raise ValueError("IP not found")
    local_file, _ = smb_pool.get_local_cache(server_name, rel_path, ip, CACHE_DIR, project_key=project_key)
    with open(local_file, 'r', encoding='utf-8', errors='ignore') as f:
        content = f.read()
    return content