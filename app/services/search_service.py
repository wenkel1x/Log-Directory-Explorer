from sqlalchemy import text
from app.utils.db_selector import get_tenant_engine
from app.services.metadata_service import get_years
import logging
logger = logging.getLogger(__name__)

def format_rows(rows):
    return [
        {
            "log_time": (
                r[0].strftime("%Y-%m-%d %H:%M:%S")
                if r[0]
                else ""
            ),
            "server": r[1],
            "sn": r[2],
            "pn": r[3],
            "fixture_id": r[4],  # 对应 SQL 查询结果中的第 5 列
            "stage": r[5],       # 对应 SQL 查询结果中的第 6 列
            "status": r[6],      # 对应 SQL 查询结果中的第 7 列
            "path": r[7]         # 对应 SQL 查询结果中的第 8 列
        }
        for r in rows
    ]

def build_base_filters(s_pn, s_machine, s_status, s_stage, s_fixture_id):
    where = ["1=1"]
    params = {}
    idx = 0
    if s_pn:
        where.append(f"pn = :p_{idx}")
        params[f"p_{idx}"] = s_pn
        idx += 1
    if s_machine:
        where.append(f"server_name = :p_{idx}")
        params[f"p_{idx}"] = s_machine
        idx += 1
    if s_status:
        where.append(f"status = :p_{idx}")
        params[f"p_{idx}"] = s_status
        idx += 1
    if s_stage:
        where.append(f"stage = :p_{idx}")
        params[f"p_{idx}"] = s_stage
        idx += 1
    if s_fixture_id:
        where.append(f"fixture_id = :p_{idx}")
        params[f"p_{idx}"] = s_fixture_id
        idx += 1
    return where, params

def search_batch(conn, db_years, sn_list, s_pn, s_machine, s_status, s_stage, s_fixture_id, start, length, draw):
    sub_sql_list = []
    all_params = {
        "start": start,
        "length": length
    }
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
            for i, sn in enumerate(sn_list):
                local_params[f"sn_{param_index+i}"] = sn
            param_index += len(sn_list)
            where.append(f"sn IN ({','.join(keys)})")
            
        if s_pn:
            key = f"pn_{param_index}"
            where.append(f"pn = :{key}")
            local_params[key] = s_pn
            param_index += 1
        if s_machine:
            key = f"mac_{param_index}"
            where.append(f"server_name = :{key}")
            local_params[key] = s_machine
            param_index += 1
        if s_status:
            key = f"st_{param_index}"
            where.append(f"status = :{key}")
            local_params[key] = s_status
            param_index += 1
        if s_stage:
            key = f"sg_{param_index}"
            where.append(f"stage = :{key}")
            local_params[key] = s_stage
            param_index += 1
        if s_fixture_id:
            key = f"fix_{param_index}"
            where.append(f"fixture_id = :{key}")
            local_params[key] = s_fixture_id
            param_index += 1

        # 注意这里的 SELECT 字段顺序调整为了：log_time, server_name, sn, pn, fixture_id, stage, status, relative_path
        sub_sql_list.append(f"""
            SELECT
                log_time,
                server_name,
                sn,
                pn,
                fixture_id,
                stage,
                status,
                relative_path
            FROM log_index_{y}
            WHERE {' AND '.join(where)}
        """)
        all_params.update(local_params)

    if not sub_sql_list:
        return {
            "draw": draw,
            "mode": "batch",
            "data": [],
            "recordsTotal": 0,
            "recordsFiltered": 0,
            "missing_sns": sn_list
        }

    union_sql = " UNION ALL ".join(sub_sql_list)
    count_sql = text(f"SELECT COUNT(*) FROM ({union_sql}) t")
    total_records = conn.execute(count_sql, all_params).scalar()
    
    final_sql = text(f"""
        SELECT *
        FROM ({union_sql}) t
        ORDER BY log_time DESC
        LIMIT :start, :length
    """)
    logs = conn.execute(final_sql, all_params).fetchall()
    data = format_rows(logs)
    
    missing_sns = []
    if len(sn_list) == 1:
        if not data:
            missing_sns = sn_list
    else:
        check_sub_queries = []
        check_params = {}
        chk_idx = 0
        for y in db_years:
            placeholders = [f":chk_{y}_{chk_idx+i}" for i, _ in enumerate(sn_list)]
            for i, sn in enumerate(sn_list):
                check_params[f"chk_{y}_{chk_idx+i}"] = sn
            chk_idx += len(sn_list)
            check_sub_queries.append(f"""
                SELECT sn
                FROM log_index_{y}
                WHERE sn IN ({','.join(placeholders)})
            """)
        check_sql = text(f"""
            SELECT DISTINCT sn
            FROM (
                {' UNION ALL '.join(check_sub_queries)}
            ) t
        """)
        rows = conn.execute(check_sql, check_params).fetchall()
        found_all = {r[0] for r in rows}
        missing_sns = list(set(sn_list) - found_all)
        
    return {
        "draw": draw,
        "mode": "batch",
        "data": data,
        "recordsTotal": total_records,
        "recordsFiltered": total_records,
        "missing_sns": missing_sns
    }

def search_normal(conn, db_years, where_clause, base_params, start, length, draw):
    data = []
    needed_length = length
    current_offset = start
    for y in db_years:
        if needed_length <= 0:
            break
        local_params = dict(base_params)
        
        # 注意这里的 SELECT 字段顺序同样调整为了：log_time, server_name, sn, pn, fixture_id, stage, status, relative_path
        query_sql = text(f"""
            SELECT
                log_time,
                server_name,
                sn,
                pn,
                fixture_id,
                stage,
                status,
                relative_path
            FROM log_index_{y}
            WHERE {' AND '.join(where_clause)}
            ORDER BY log_time DESC
            LIMIT :local_offset, :local_limit
        """)
        local_params["local_offset"] = current_offset
        local_params["local_limit"] = needed_length
        rows = conn.execute(query_sql, local_params).fetchall()
        if not rows and current_offset > 0:
            count_sql = text(f"""
                SELECT COUNT(*)
                FROM log_index_{y}
                WHERE {' AND '.join(where_clause)}
            """)
            total_in_table = conn.execute(count_sql, base_params).scalar() or 0
            if total_in_table <= current_offset:
                current_offset -= total_in_table
                continue
        current_offset = 0
        data.extend(format_rows(rows))
        needed_length -= len(rows)
        
    total_records = (
        start + length + (length * 2)
        if len(data) == length
        else start + len(data)
    )
    return {
        "draw": draw,
        "mode": "cursor",
        "data": data,
        "recordsTotal": total_records,
        "recordsFiltered": total_records,
        "missing_sns": []
    }

def search_logs(form):
    project_key = form.get("project_key")
    start = form.get("start", type=int, default=0)
    length = form.get("length", type=int, default=25)
    draw = form.get("draw", type=int, default=1)
    s_pn = form.get("s_pn")
    s_sn_raw = form.get("s_sn")
    s_machine = form.get("s_machine")
    s_status = form.get("s_status")
    s_stage = form.get("s_stage")
    s_year = form.get("s_year")
    s_fixture_id = form.get("s_fixture_id")
    
    sn_list = [sn.strip() for sn in (s_sn_raw or "").split(",") if sn.strip()][:500]
    db_years = [int(y) for y in get_years(project_key)]
    if s_year and s_year.isdigit():
        db_years = [int(s_year)]
        
    engine = get_tenant_engine(project_key)
    with engine.connect() as conn:
        if sn_list:
            return search_batch(
                conn,
                db_years,
                sn_list,
                s_pn,
                s_machine,
                s_status,
                s_stage,
                s_fixture_id,
                start,
                length,
                draw
            )
            
        where_clause, base_params = build_base_filters(
            s_pn,
            s_machine,
            s_status,
            s_stage,
            s_fixture_id
        )
        return search_normal(
            conn,
            db_years,
            where_clause,
            base_params,
            start,
            length,
            draw
        )