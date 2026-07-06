from flask import Blueprint, request, jsonify, render_template, send_file
from app.services import search_service
from app.services import smb_service
from app.services import metadata_service
from datetime import datetime
import app.utils.utils as utils

search_bp = Blueprint('search_bp', __name__)

@search_bp.route('/search')
def index():
    ip_data = utils.load_ip_map()
    return render_template('search.html', ip_map=ip_data)

@search_bp.route('/api/get_years')
def get_years():
    project_key = request.args.get('project_key')
    try:
        years = metadata_service.get_years(project_key)
        return jsonify({"status": "success", "years": years})
    except Exception:
        return jsonify({"status": "success", "years": [utils.get_target_year()]})
    
@search_bp.route('/api/get_servers')
def get_servers():
    project_key = request.args.get('project_key')
    try:
        servers = metadata_service.get_servers(project_key)
        return jsonify({"status": "success", "servers": servers})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)})
    
@search_bp.route('/api/logs_hybrid', methods=['POST'])
def logs_hybrid():
    try:
        result = search_service.search_logs(request.form)
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    
@search_bp.route('/api/download/<server_name>/<path:rel_path>')
def download_log(server_name, rel_path):
    project_key = request.args.get('project_key')
    try:
        local_file, filename = smb_service.get_local_file(server_name, rel_path, project_key)
        return send_file(local_file, as_attachment=True, download_name=filename)
    except ValueError as e:
        return str(e), 404
    except Exception as e:
        return f"SMB Download Failed: {e}", 500
    
@search_bp.route('/api/batch_download', methods=['POST'])
def batch_download():
    data = request.json or {}
    files = data.get("files", [])
    if not files:
        return jsonify({"error": "No files selected"}), 400
    try:
        memory_output = smb_service.create_zip_buffer(files, data.get("project_key"))
        time_str = datetime.now().strftime("%Y%m%d%H%M")
        return send_file(
            memory_output,
            mimetype="application/zip",
            as_attachment=True,
            download_name=f"batch_logs_{time_str}.zip"
        )
    except Exception as e:
        return jsonify({"error": str(e)}), 500