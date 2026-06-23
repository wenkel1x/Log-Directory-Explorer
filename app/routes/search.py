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

@search_bp.route('/api/logs_hybrid', methods=['POST'])
def logs_hybrid():
    from sqlalchemy import text
    from flask import request, jsonify

    project_key = request.form.get('project_key')
    start = request.form.get('start', type=int, default=0)
    length = request.form.get('length', type=int, default=25)
    last_time = request.form.get('last_time')

    s_pn = request.form.get('s_pn')
    s_sn_raw = request.form.get('s_sn')
    s_machine = request.form.get('s_machine')
    s_status = request.form.get('s_status')
    s_stage = request.form.get('s_stage')
    s_year = request.form.get('s_year')

    # SN 处理
    sn_list = []
    if s_sn_raw:
        sn_list = [sn.strip() for sn in s_sn_raw.split(',') if sn.strip()][:500]

    is_batch = len(sn_list) > 0

    try:
        engine = get_tenant_engine(project_key)
        with engine.connect() as conn:

            # 获取物理年份表
            tables = conn.execute(text("SHOW TABLES LIKE 'log_index_2%'")).fetchall()
            db_years = [int(r[0].split('_')[-1]) for r in tables if r[0] != 'log_index_template']
            db_years.sort(reverse=True)

            if s_year and s_year.isdigit():
                db_years = [int(s_year)]

            # ===================================================
            # 模式 1：批量 SN 查询（精确分页模式）
            # ===================================================
            if is_batch:
                sub_sql_list = []
                all_params = {
                    "start": start,
                    "length": length
                }
                param_index = 0

                for y in db_years:
                    where = ["1=1"]
                    local_params = {}

                    # SN 条件过滤
                    if len(sn_list) == 1:
                        key = f"sn_{param_index}"
                        where.append(f"sn LIKE :{key}")
                        local_params[key] = sn_list[0] + "%"
                        param_index += 1
                    elif len(sn_list) > 1:
                        keys = []
                        for sn in sn_list:
                            key = f"sn_{param_index}"
                            keys.append(f":{key}")
                            local_params[key] = sn
                            param_index += 1
                        where.append(f"sn IN ({','.join(keys)})")

                    # 通用过滤
                    if s_pn:
                        key = f"pn_{param_index}"
                        where.append(f"pn = :{key}")
                        local_params[key] = s_pn
                        param_index += 1
                    if s_machine:
                        key = f"machine_{param_index}"
                        where.append(f"server_name = :{key}")
                        local_params[key] = s_machine
                        param_index += 1
                    if s_status:
                        key = f"status_{param_index}"
                        where.append(f"status = :{key}")
                        local_params[key] = s_status
                        param_index += 1
                    if s_stage:
                        key = f"stage_{param_index}"
                        where.append(f"stage = :{key}")
                        local_params[key] = s_stage
                        param_index += 1

                    sql = f"""
                        SELECT log_time, server_name, sn, pn, status, stage, relative_path
                        FROM log_index_{y}
                        WHERE {' AND '.join(where)}
                    """
                    sub_sql_list.append(sql)
                    all_params.update(local_params)

                if not sub_sql_list:
                    return jsonify({"mode": "batch", "data": [], "recordsTotal": 0, "recordsFiltered": 0, "missing_sns": sn_list})

                union_sql = " UNION ALL ".join(sub_sql_list)

                # 利用带索引的 SN 过滤条件，快速获取准确的 COUNT 总数
                count_sql = text(f"SELECT COUNT(*) FROM ({union_sql}) t")
                total_records = conn.execute(count_sql, all_params).scalar()

                # 数据分页查询
                final_sql = text(f"""
                    SELECT * FROM ({union_sql}) t
                    ORDER BY log_time DESC
                    LIMIT :start, :length
                """)
                logs = conn.execute(final_sql, all_params).fetchall()

                # 检查缺失 SN
                check_sub_queries = []
                check_params = {}
                chk_idx = 0
                for y in db_years:
                    placeholders = []
                    for sn in sn_list:
                        key = f"chk_{y}_{chk_idx}"
                        placeholders.append(f":{key}")
                        check_params[key] = sn
                        chk_idx += 1
                    check_sub_queries.append(f"SELECT sn FROM log_index_{y} WHERE sn IN ({','.join(placeholders)})")

                check_sql = text(f"SELECT DISTINCT sn FROM ({' UNION ALL '.join(check_sub_queries)}) t")
                rows = conn.execute(check_sql, check_params).fetchall()
                found_all = set([r[0] for r in rows])
                missing_sns = list(set(sn_list) - found_all)

                data = [{
                    "log_time": r[0].strftime('%Y-%m-%d %H:%M:%S') if r[0] else "",
                    "server": r[1], "sn": r[2], "pn": r[3], "status": r[4], "stage": r[5], "path": r[6]
                } for r in logs]

                return jsonify({
                    "mode": "batch",
                    "data": data,
                    "recordsTotal": total_records,
                    "recordsFiltered": total_records,
                    "missing_sns": missing_sns
                })

            # =====================================================
            # 模式 2：普通浏览模式（游标流式分页模式）
            # =====================================================
            else:
                buffer = []
                for y in db_years:
                    where = ["1=1"]
                    params = {"limit": length}

                    if last_time:
                        where.append("log_time < :last_time")
                        params["last_time"] = last_time
                    if s_pn:
                        where.append("pn = :pn")
                        params["pn"] = s_pn
                    if s_machine:
                        where.append("server_name = :machine")
                        params["machine"] = s_machine
                    if s_status:
                        where.append("status = :status")
                        params["status"] = s_status
                    if s_stage:
                        where.append("stage = :stage")
                        params["stage"] = s_stage

                    sql = text(f"""
                        SELECT log_time, server_name, sn, pn, status, stage, relative_path
                        FROM log_index_{y}
                        WHERE {' AND '.join(where)}
                        ORDER BY log_time DESC
                        LIMIT :limit
                    """)

                    rows = conn.execute(sql, params).fetchall()
                    buffer.extend(rows)

                # 合并多张年表的数据进行内存统一倒序排序
                buffer.sort(key=lambda x: x[0] if x[0] else '', reverse=True)
                result_rows = buffer[:length]

                data = [{
                    "log_time": r[0].strftime('%Y-%m-%d %H:%M:%S') if r[0] else "",
                    "server": r[1], "sn": r[2], "pn": r[3], "status": r[4], "stage": r[5], "path": r[6]
                } for r in result_rows]

                return jsonify({
                    "mode": "cursor",
                    "data": data,
                    "has_more": len(buffer) > length
                })

    except Exception as e:
        return jsonify({"error": str(e), "data": []}), 500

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