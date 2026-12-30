"""
Failure Symptom Audit Routes
"""
from flask import Blueprint, request, jsonify, render_template
from app.services import analysis_service

analysis_bp = Blueprint('analysis_bp', __name__)


def _common_filters():
    return {
        "project_key": request.args.get("project_key", "log_system"),
        "symptom": request.args.get("symptom"),
        "start_time": request.args.get("start_time"),
        "end_time": request.args.get("end_time"),
        "stage": request.args.get("stages") or request.args.get("stage"),
        "pn": request.args.get("pns") or request.args.get("pn"),
        "servers": request.args.get("servers"),
    }


@analysis_bp.route('/analysis')
def analysis_page():
    project_key = request.args.get('project_key', 'log_system')
    return render_template('analysis.html', project_key=project_key)


@analysis_bp.route('/api/analysis/top_symptoms')
def api_top_symptoms():
    f = _common_filters()
    limit = request.args.get('limit', 10, type=int)
    try:
        data = analysis_service.get_top_symptoms(
            f["project_key"], f["start_time"], f["end_time"], f["stage"], limit, f["pn"], f["servers"]
        )
        return jsonify({"status": "success", "data": data})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@analysis_bp.route('/api/analysis/summary')
def api_summary():
    f = _common_filters()
    if not f["symptom"]:
        return jsonify({"status": "error", "message": "symptom is required"}), 400
    try:
        data = analysis_service.get_symptom_summary(
            f["project_key"], f["symptom"], f["start_time"], f["end_time"], f["stage"], f["pn"], f["servers"]
        )
        return jsonify({"status": "success", "data": data})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@analysis_bp.route('/api/analysis/trend')
def api_trend():
    f = _common_filters()
    if not f["symptom"]:
        return jsonify({"status": "error", "message": "symptom is required"}), 400
    bucket = request.args.get('bucket', 'hour')
    try:
        data = analysis_service.get_failure_trend(
            f["project_key"], f["symptom"], f["start_time"], f["end_time"], f["stage"], bucket, f["pn"], f["servers"]
        )
        return jsonify({"status": "success", "data": data})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@analysis_bp.route('/api/analysis/pn_distribution')
def api_pn_distribution():
    f = _common_filters()
    if not f["symptom"]:
        return jsonify({"status": "error", "message": "symptom is required"}), 400
    try:
        data = analysis_service.get_pn_distribution(
            f["project_key"], f["symptom"], f["start_time"], f["end_time"], f["stage"], f["pn"], f["servers"]
        )
        return jsonify({"status": "success", "data": data})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@analysis_bp.route('/api/analysis/affected_sns')
def api_affected_sns():
    f = _common_filters()
    if not f["symptom"]:
        return jsonify({"status": "error", "message": "symptom is required"}), 400
    limit = request.args.get('limit', 200, type=int)
    try:
        data = analysis_service.get_affected_sns(
            f["project_key"], f["symptom"], f["start_time"], f["end_time"], f["stage"], f["pn"], limit, f["servers"]
        )
        return jsonify({"status": "success", "data": data, "count": len(data)})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@analysis_bp.route('/api/analysis/fixture_detail')
def api_fixture_detail():
    f = _common_filters()
    fixture_id = request.args.get('fixture_id')
    if not f["symptom"] or not fixture_id:
        return jsonify({"status": "error", "message": "symptom and fixture_id are required"}), 400
    try:
        data = analysis_service.get_fixture_detail(
            f["project_key"], f["symptom"], fixture_id, f["start_time"], f["end_time"], f["stage"], f["pn"], f["servers"]
        )
        return jsonify({"status": "success", "data": data})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500
