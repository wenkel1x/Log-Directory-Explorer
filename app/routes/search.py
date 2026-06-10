from flask import Blueprint, request, jsonify, render_template, send_file, url_for
from datetime import datetime
import os
import zipfile
import io
from sqlalchemy import text
from app.utils.utils import load_ip_map, clean_cache, CACHE_DIR, get_target_year
from app.utils.db_selector import get_tenant_engine
from app.utils.smb_pool import smb_pool

search_bp = Blueprint('search_bp', __name__)

@search_bp.route('/search')
def index():
    ip_data = load_ip_map()
    return render_template('search.html', ip_map=ip_data)

@search_bp.route('/api/get_years', methods=['GET'])
def get_years():
    # 抓取钥匙，动态切库
    project_key = request.args.get('project_key')
    try:
        engine = get_tenant_engine(project_key)

        # 使用目标数据库的连接执行 SHOW TABLES 动态发现年份表
        with engine.connect() as conn:
            result = conn.execute(text("SHOW TABLES LIKE 'log_index_2%'")).fetchall()
        years = []
        for row in result:
            table_name = row[0]
            if table_name == 'log_index_template': continue
            parts = table_name.split('_')
            if len(parts) >= 3 and parts[-1].isdigit():
                years.append(parts[-1])
        years = sorted(list(set(years)), reverse=True)
        if not years: years = [get_target_year()]
        return jsonify({"status": "success", "years": years})
    except Exception as e:
        return jsonify({"status": "success", "years": [get_target_year()]})

@search_bp.route('/api/get_servers', methods=['GET'])
def get_servers():
    project_key = request.args.get('project_key')
    try:
        engine = get_tenant_engine(project_key)
        sql = text("SELECT DISTINCT server_name FROM log_tree_data ORDER BY server_name ASC")

        with engine.connect() as conn:
            rows = conn.execute(sql).fetchall()

        servers = [row[0] for row in rows if row[0]]
        return jsonify({"status": "success", "servers": servers})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)})

@search_bp.route('/api/logs_server_side', methods=['POST'])
def logs_server_side():
    from datetime import datetime
    from sqlalchemy import text

    project_key = request.form.get('project_key')
    draw = request.form.get('draw', type=int)
    start = request.form.get('start', type=int, default=0)
    length = request.form.get('length', type=int, default=50)

    # 基础过滤参数
    s_pn = request.form.get('s_pn')
    s_sn_raw = request.form.get('s_sn')
    s_machine = request.form.get('s_machine')
    s_status = request.form.get('s_status')
    s_stage = request.form.get('s_stage')
    s_year = request.form.get('s_year')

    # 处理 SN 列表
    sn_list = []
    if s_sn_raw:
        sn_list = [sn.strip() for sn in s_sn_raw.split(',') if sn.strip()]

    # 限制 SN 数量
    MAX_SN = 200
    sn_list = sn_list[:MAX_SN]

    filters = {
        "pn": s_pn if s_pn else None,
        "machine": s_machine if s_machine else None,
        "status": s_status if s_status else None,
        "stage": s_stage if s_stage else None
    }

    is_blank_search = not (
        filters["pn"] or filters["machine"] or
        filters["status"] or filters["stage"] or sn_list
    )

    is_batch_mode = len(sn_list) > 1
    missing_sns = []
    found_sns = []

    try:
        engine = get_tenant_engine(project_key)

        with engine.connect() as conn:

            # 获取年份表
            result = conn.execute(text("SHOW TABLES LIKE 'log_index_2%'")).fetchall()
            db_years = []

            for row in result:
                table_name = row[0]
                if table_name == 'log_index_template':
                    continue
                parts = table_name.split('_')
                if len(parts) >= 3 and parts[-1].isdigit():
                    db_years.append(int(parts[-1]))

            db_years = sorted(db_years, reverse=True)

            # 确定查询年份
            if s_year and s_year.isdigit():
                target_years = [int(s_year)]
            else:
                if is_blank_search:
                    target_years = [db_years[0]] if db_years else [datetime.now().year]
                else:
                    target_years = db_years

            subqueries = []
            sql_params = {"start": start, "length": length}

            # 构建查询
            for y in target_years:
                if y not in db_years:
                    continue

                table_name = f"log_index_{y}"
                where = ["1=1"]

                if filters["pn"]:
                    where.append("pn = :pn")
                    sql_params["pn"] = filters["pn"]

                if filters["machine"]:
                    where.append("server_name = :machine")
                    sql_params["machine"] = filters["machine"]

                if filters["status"]:
                    where.append("status = :status")
                    sql_params["status"] = filters["status"]

                if filters["stage"]:
                    where.append("stage = :stage")
                    sql_params["stage"] = filters["stage"]
                if len(sn_list) == 1:
                    where.append("sn LIKE :sn_single")
                    sql_params["sn_single"] = f"{sn_list[0]}%"

                elif is_batch_mode:
                    like_clauses = []
                    for i, sn in enumerate(sn_list):
                        key = f"sn_b_{i}"
                        like_clauses.append(f"sn LIKE :{key}")
                        sql_params[key] = f"{sn}%"
                    where.append("(" + " OR ".join(like_clauses) + ")")

                # 每表限制
                sql_line = f"""
                (
                    SELECT log_time, server_name, sn, pn, status, stage, relative_path
                    FROM `{table_name}`
                    WHERE {' AND '.join(where)}
                    ORDER BY log_time DESC
                    LIMIT 5000
                )
                """
                subqueries.append(sql_line)

            if not subqueries:
                return jsonify({
                    "draw": draw,
                    "recordsTotal": 0,
                    "recordsFiltered": 0,
                    "data": [],
                    "message": "No data found",
                    "found_sns": [],
                    "missing_sns": [],
                    "success": True
                })

            # UNION 查询
            union_sql = " UNION ALL ".join(subqueries)

            final_sql = text(f"""
                SELECT *
                FROM ({union_sql}) AS combined
                ORDER BY log_time DESC
                LIMIT :start, :length
            """)

            logs = conn.execute(final_sql, sql_params).fetchall()
            found_sns_in_result = set()
            if logs:
                found_sns_in_result = set([row[2] for row in logs])

            requested_sns = set(sn_list)
            # missing / found
            if is_batch_mode:
                missing_sns = list(requested_sns - found_sns_in_result)
                found_sns = list(found_sns_in_result)
            # 统计数量
            records_filtered = len(logs) if is_blank_search else len(logs)

        # 格式化数据
        data = [{
            "log_time": l[0].strftime('%Y-%m-%d %H:%M:%S') if l[0] else "",
            "server": l[1],
            "sn": l[2],
            "pn": l[3],
            "status": l[4],
            "stage": l[5],
            "path": l[6]
        } for l in logs]

        message = ""

        if is_batch_mode:
            if not logs:
                message = "No records found for all SNs"
            elif missing_sns:
                preview = ", ".join(missing_sns[:5])
                message = f"Some SN(s) not found: {preview}"
        else:
            if not logs:
                message = "No data found"
        return jsonify({
            "draw": draw,
            "recordsTotal": records_filtered,
            "recordsFiltered": records_filtered,
            "data": data,

            "found_sns": found_sns,
            "missing_sns": missing_sns,

            "message": message,
            "success": True
        })

    except Exception as e:
        return jsonify({
            "draw": draw,
            "error": str(e),
            "data": [],
            "message": "Server error",
            "success": False
        })

@search_bp.route('/api/download/<server_name>/<path:rel_path>')
def download_log(server_name, rel_path):
    project_key = request.args.get('project_key')
    get_tenant_engine(project_key)

    clean_cache()
    ip = load_ip_map().get(server_name)
    if not ip:
        return "IP not found", 404
    try:
        local_file, filename = smb_pool.get_local_cache(server_name, rel_path, ip, CACHE_DIR, project_key=project_key)
        return send_file(local_file, as_attachment=True, download_name=filename)
    except Exception as e:
        return f"SMB Download Failed: {str(e)}", 500

@search_bp.route('/api/batch_download', methods=['POST'])
def batch_download():
    data = request.json or {}
    project_key = data.get('project_key')
    get_tenant_engine(project_key)

    clean_cache()
    files_to_pack = data.get('files', [])
    if not files_to_pack:
        return jsonify({"error": "No files selected"}), 400

    memory_output = io.BytesIO()
    ip_map = load_ip_map()

    with zipfile.ZipFile(memory_output, 'w', zipfile.ZIP_DEFLATED) as zf:
        for item in files_to_pack:
            srv, rel_path = item.get('server'), item.get('path')
            ip = ip_map.get(srv)
            if not ip:
                continue
            try:
                local_file, filename = smb_pool.get_local_cache(srv, rel_path, ip, CACHE_DIR, project_key=project_key)
                if os.path.exists(local_file):
                    zf.write(local_file, arcname=f"{filename}")
            except Exception:
                continue

    memory_output.seek(0)
    time_str = datetime.now().strftime('%Y%m%d%H%M')
    return send_file(
        memory_output,
        mimetype='application/zip',
        as_attachment=True,
        download_name=f"batch_logs_{time_str}.zip"
    )