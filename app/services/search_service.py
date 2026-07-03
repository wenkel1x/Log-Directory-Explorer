from sqlalchemy import text
from app.utils.db_selector import get_tenant_engine
from app.utils.utils import get_target_year
from app.services import memory_cache
import logging

logger = logging.getLogger(__name__)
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

def search_logs(form):
    project_key = form.get('project_key')
    start = form.get('start', type=int, default=0)
    length = form.get('length', type=int, default=25)
    draw = form.get('draw', type=int, default=1)

    s_pn = form.get('s_pn')
    s_sn_raw = form.get('s_sn')
    s_machine = form.get('s_machine')
    s_status = form.get('s_status')
    s_stage = form.get('s_stage')
    s_year = form.get('s_year')

    sn_list = [sn.strip() for sn in s_sn_raw.split(',') if sn.strip()][:500] if s_sn_raw else []
    is_batch = len(sn_list) > 0

    engine = get_tenant_engine(project_key)
    with engine.connect() as conn:
        tables = conn.execute(text("SHOW TABLES LIKE 'log_index_2%'")).fetchall()
        db_years = [int(r[0].split('_')[-1]) for r in tables if r[0] != 'log_index_template']
        db_years.sort(reverse=True)

        if s_year and s_year.isdigit():
            db_years = [int(s_year)]

        if is_batch:
            sub_sql_list = []
            all_params = {"start": start, "length": length}
            param_index = 0

            for y in db_years:
                where = ["1=1"]
                local_params = {}
                if len(sn_list) == 1:
                    key = f"sn_{param_index}"
                    where.append(f"sn LIKE :{key}")
                    local_params[key] = sn_list[0] + "%"
                    param_index += 1
                else:
                    keys = [f":sn_{param_index+i}" for i, _ in enumerate(sn_list)]
                    for i, sn in enumerate(sn_list): local_params[f"sn_{param_index+i}"] = sn
                    param_index += len(sn_list)
                    where.append(f"sn IN ({','.join(keys)})")

                if s_pn: key = f"pn_{param_index}"; where.append(f"pn = :{key}"); local_params[key] = s_pn; param_index += 1
                if s_machine: key = f"mac_{param_index}"; where.append(f"server_name = :{key}"); local_params[key] = s_machine; param_index += 1
                if s_status: key = f"st_{param_index}"; where.append(f"status = :{key}"); local_params[key] = s_status; param_index += 1
                if s_stage: key = f"sg_{param_index}"; where.append(f"stage = :{key}"); local_params[key] = s_stage; param_index += 1

                sub_sql_list.append(f"SELECT log_time, server_name, sn, pn, status, stage, relative_path FROM log_index_{y} WHERE {' AND '.join(where)}")
                all_params.update(local_params)

            if not sub_sql_list:
                return {"draw": draw, "mode": "batch", "data": [], "recordsTotal": 0, "recordsFiltered": 0, "missing_sns": sn_list}

            union_sql = " UNION ALL ".join(sub_sql_list)
            count_sql = text(f"SELECT COUNT(*) FROM ({union_sql}) t")
            total_records = conn.execute(count_sql, all_params).scalar()

            final_sql = text(f"SELECT * FROM ({union_sql}) t ORDER BY log_time DESC LIMIT :start, :length")
            logs = conn.execute(final_sql, all_params).fetchall()

            data = [{
                "log_time": r[0].strftime('%Y-%m-%d %H:%M:%S') if r[0] else "",
                "server": r[1], "sn": r[2], "pn": r[3], "status": r[4], "stage": r[5], "path": r[6]
            } for r in logs]

            missing_sns = []
            if len(sn_list) == 1:
                if not data: missing_sns = sn_list
            else:
                check_sub_queries = []
                check_params = {}
                chk_idx = 0
                for y in db_years:
                    placeholders = [f":chk_{y}_{chk_idx+i}" for i, _ in enumerate(sn_list)]
                    for i, sn in enumerate(sn_list): check_params[f"chk_{y}_{chk_idx+i}"] = sn
                    chk_idx += len(sn_list)
                    check_sub_queries.append(f"SELECT sn FROM log_index_{y} WHERE sn IN ({','.join(placeholders)})")
                check_sql = text(f"SELECT DISTINCT sn FROM ({' UNION ALL '.join(check_sub_queries)}) t")
                rows = conn.execute(check_sql, check_params).fetchall()
                found_all = {r[0] for r in rows}
                missing_sns = list(set(sn_list) - found_all)

            return {"draw": draw, "mode": "batch", "data": data, "recordsTotal": total_records, "recordsFiltered": total_records, "missing_sns": missing_sns}

        else:
            data = []
            needed_length = length
            current_offset = start
            base_where = ["1=1"]
            base_params = {}
            p_idx = 0
            if s_pn: base_where.append(f"pn = :p_{p_idx}"); base_params[f"p_{p_idx}"] = s_pn; p_idx += 1
            if s_machine: base_where.append(f"server_name = :p_{p_idx}"); base_params[f"p_{p_idx}"] = s_machine; p_idx += 1
            if s_status: base_where.append(f"status = :p_{p_idx}"); base_params[f"p_{p_idx}"] = s_status; p_idx += 1
            if s_stage: base_where.append(f"stage = :p_{p_idx}"); base_params[f"p_{p_idx}"] = s_stage; p_idx += 1

            for y in db_years:
                if needed_length <= 0: break
                local_params = dict(base_params)
                local_offset = current_offset
                query_sql = text(f"""
                    SELECT log_time, server_name, sn, pn, status, stage, relative_path
                    FROM log_index_{y}
                    WHERE {' AND '.join(base_where)}
                    ORDER BY log_time DESC
                    LIMIT :local_offset, :local_limit
                """)
                local_params["local_offset"] = local_offset
                local_params["local_limit"] = needed_length
                rows = conn.execute(query_sql, local_params).fetchall()
                
                if not rows and current_offset > 0:
                    count_sql = text(f"SELECT COUNT(*) FROM log_index_{y} WHERE {' AND '.join(base_where)}")
                    total_in_table = conn.execute(count_sql, base_params).scalar() or 0
                    if total_in_table <= current_offset:
                        current_offset -= total_in_table
                        continue
                    else:
                        local_params["local_offset"] = current_offset
                        local_params["local_limit"] = needed_length
                        rows = conn.execute(query_sql, local_params).fetchall()
                        current_offset = 0
                else:
                    current_offset = 0

                for r in rows:
                    data.append({
                        "log_time": r[0].strftime('%Y-%m-%d %H:%M:%S') if r[0] else "",
                        "server": r[1], "sn": r[2], "pn": r[3], "status": r[4], "stage": r[5], "path": r[6]
                    })
                needed_length -= len(rows)

            total_records = start + length + (length * 2) if len(data) == length else start + len(data)

            return {
                "draw": draw, "mode": "cursor", "data": data,
                "recordsTotal": total_records, "recordsFiltered": total_records, "missing_sns": []
            }