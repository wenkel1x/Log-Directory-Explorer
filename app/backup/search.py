from flask import Blueprint, request, jsonify, render_template, send_file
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
    project_key = request.form.get('project_key')
    start = request.form.get('start', type=int, default=0)
    length = request.form.get('length', type=int, default=25)
    draw = request.form.get('draw', type=int, default=1)

    s_pn = request.form.get('s_pn')
    s_sn_raw = request.form.get('s_sn')
    s_machine = request.form.get('s_machine')
    s_status = request.form.get('s_status')
    s_stage = request.form.get('s_stage')
    s_year = request.form.get('s_year')

    # SN 预处理
    sn_list = []
    if s_sn_raw:
        sn_list = [sn.strip() for sn in s_sn_raw.split(',') if sn.strip()][:500]

    is_batch = len(sn_list) > 0

    try:
        engine = get_tenant_engine(project_key)
        with engine.connect() as conn:

            # 1. 获取物理年份表
            tables = conn.execute(text("SHOW TABLES LIKE 'log_index_2%'")).fetchall()
            db_years = [int(r[0].split('_')[-1]) for r in tables if r[0] != 'log_index_template']
            db_years.sort(reverse=True) # 从新到旧排序

            if s_year and s_year.isdigit():
                db_years = [int(s_year)]

            # =======================================================
            # 优化路径 A：如果是批量 SN 查询 (带精准索引，保持精准 Union 计数)
            # =======================================================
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
                        keys = [f":sn_{param_index+i}" for i, sn in enumerate(sn_list)]
                        for i, sn in enumerate(sn_list):
                            local_params[f"sn_{param_index+i}"] = sn
                        param_index += len(sn_list)
                        where.append(f"sn IN ({','.join(keys)})")

                    if s_pn:
                        key = f"pn_{param_index}"; where.append(f"pn = :{key}"); local_params[key] = s_pn; param_index += 1
                    if s_machine:
                        key = f"mac_{param_index}"; where.append(f"server_name = :{key}"); local_params[key] = s_machine; param_index += 1
                    if s_status:
                        key = f"st_{param_index}"; where.append(f"status = :{key}"); local_params[key] = s_status; param_index += 1
                    if s_stage:
                        key = f"sg_{param_index}"; where.append(f"stage = :{key}"); local_params[key] = s_stage; param_index += 1

                    sub_sql_list.append(f"SELECT log_time, server_name, sn, pn, status, stage, relative_path FROM log_index_{y} WHERE {' AND '.join(where)}")
                    all_params.update(local_params)

                if not sub_sql_list:
                    return jsonify({"draw": draw, "mode": "batch", "data": [], "recordsTotal": 0, "recordsFiltered": 0, "missing_sns": sn_list})

                union_sql = " UNION ALL ".join(sub_sql_list)
                count_sql = text(f"SELECT COUNT(*) FROM ({union_sql}) t")
                total_records = conn.execute(count_sql, all_params).scalar()

                final_sql = text(f"SELECT * FROM ({union_sql}) t ORDER BY log_time DESC LIMIT :start, :length")
                logs = conn.execute(final_sql, all_params).fetchall()

                data = [{
                    "log_time": r[0].strftime('%Y-%m-%d %H:%M:%S') if r[0] else "",
                    "server": r[1], "sn": r[2], "pn": r[3], "status": r[4], "stage": r[5], "path": r[6]
                } for r in logs]

                # 缺失 SN 检查
                missing_sns = []
                if len(sn_list) == 1:
                    if len(data) == 0:
                        missing_sns = sn_list
                else:
                    check_sub_queries = []
                    check_params = {}
                    chk_idx = 0
                    for y in db_years:
                        placeholders = [f":chk_{y}_{chk_idx+i}" for i, sn in enumerate(sn_list)]
                        for i, sn in enumerate(sn_list): check_params[f"chk_{y}_{chk_idx+i}"] = sn
                        chk_idx += len(sn_list)
                        check_sub_queries.append(f"SELECT sn FROM log_index_{y} WHERE sn IN ({','.join(placeholders)})")
                    check_sql = text(f"SELECT DISTINCT sn FROM ({' UNION ALL '.join(check_sub_queries)}) t")
                    rows = conn.execute(check_sql, check_params).fetchall()
                    found_all = set([r[0] for r in rows])
                    missing_sns = list(set(sn_list) - found_all)

                return jsonify({"draw": draw, "mode": "batch", "data": data, "recordsTotal": total_records, "recordsFiltered": total_records, "missing_sns": missing_sns})
            # =======================================================
            # 优化路径 B：普通模式
            # =======================================================
            else:
                data = []
                needed_length = length
                current_offset = start
                base_where = ["1=1"]
                base_params = {}
                p_idx = 0
                if s_pn:
                    base_where.append(f"pn = :p_{p_idx}")
                    base_params[f"p_{p_idx}"] = s_pn
                    p_idx += 1
                if s_machine:
                    base_where.append(f"server_name = :p_{p_idx}")
                    base_params[f"p_{p_idx}"] = s_machine
                    p_idx += 1
                if s_status:
                    base_where.append(f"status = :p_{p_idx}")
                    base_params[f"p_{p_idx}"] = s_status
                    p_idx += 1
                if s_stage:
                    base_where.append(f"stage = :p_{p_idx}")
                    base_params[f"p_{p_idx}"] = s_stage
                    p_idx += 1
                for y in db_years:
                    if needed_length <= 0:
                        break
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
                    if len(rows) == 0 and current_offset > 0:
                        count_sql = text(f"""
                            SELECT COUNT(*) FROM log_index_{y}
                            WHERE {' AND '.join(base_where)}
                        """)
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
                        # 一旦开始取数据，offset 已用完
                        current_offset = 0
                    # 填充数据
                    for r in rows:
                        data.append({
                            "log_time": r[0].strftime('%Y-%m-%d %H:%M:%S') if r[0] else "",
                            "server": r[1],
                            "sn": r[2],
                            "pn": r[3],
                            "status": r[4],
                            "stage": r[5],
                            "path": r[6]
                        })

                    needed_length -= len(rows)
                #计算 total_records
                if len(data) == length:
                    total_records = start + length + (length * 2)
                else:
                    total_records = start + len(data)
                return jsonify({
                    "draw": draw,
                    "mode": "cursor",
                    "data": data,
                    "recordsTotal": total_records,
                    "recordsFiltered": total_records,
                    "missing_sns": []
                })

    except Exception as e:
        return jsonify({"draw": draw, "error": str(e), "data": []}), 500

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