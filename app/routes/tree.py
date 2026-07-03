from flask import Blueprint, request, jsonify, render_template, url_for, Response
from app.services import tree_service

tree_bp = Blueprint('tree_bp', __name__)

@tree_bp.route('/explorer')
def tree_view():
    return render_template('tree.html')

@tree_bp.route('/api/get_tree_base')
def get_tree_base():
    project_key = request.args.get('project_key')
    try:
        tree_data = tree_service.get_tree_base(project_key)
        return jsonify(tree_data)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@tree_bp.route('/api/get_pns')
def get_pns():
    project_key = request.args.get('project_key')
    srv = request.args.get('server')
    shr = request.args.get('share')
    try:
        pns_data = tree_service.get_pns(project_key, srv, shr)
        return jsonify(pns_data)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@tree_bp.route('/api/get_months')
def get_months():
    project_key = request.args.get('project_key')
    pn = request.args.get('pn')
    year = request.args.get('year')
    try:
        months_data = tree_service.get_months(project_key, pn, year)
        return jsonify(months_data)
    except Exception:
        return jsonify([])

@tree_bp.route('/api/get_month_logs')
def get_month_logs():
    project_key = request.args.get('project_key')
    pn = request.args.get('pn')
    mon = request.args.get('month')
    year = request.args.get('year')
    try:
        logs = tree_service.get_month_logs(project_key, pn, mon, year)
        data = []
        for r in logs:
            data.append({
                "sn": r["sn"],
                "pn": r["pn"],
                "server": r["server"],
                "path": r["path"],
                "download_url": url_for('search_bp.download_log', server_name=r["server"], rel_path=r["path"]),
                "last_time": r["last_time"],
                "status": r["status"],
                "stage": r["stage"]
            })
        return jsonify({"data": data})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@tree_bp.route('/api/preview_log')
def preview_log():
    project_key = request.args.get('project_key')
    server_name = request.args.get('server')
    rel_path = request.args.get('path')
    try:
        content = tree_service.preview_log(project_key, server_name, rel_path)
        return Response(content, mimetype='text/plain')
    except ValueError as e:
        return jsonify({"error": str(e)}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500