"""
Failure Symptom Audit - Analysis Service
Provides aggregation logic for failure symptom dashboards.
Supports multi-select stage / pn via comma-separated strings.
"""
from sqlalchemy import text
from collections import defaultdict
from app.utils.db_selector import get_tenant_engine
from app.services.metadata_service import get_years
import logging

logger = logging.getLogger(__name__)


def _get_fail_status_clause():
    return "status IN ('FAIL', 'ABORT', 'Fail', 'Abort')"


def _parse_list(val):
    if not val:
        return None
    items = [x.strip() for x in str(val).split(",") if x.strip()]
    return items or None


def _append_in(where, params, column, values, prefix):
    if not values:
        return
    keys = []
    for i, v in enumerate(values):
        k = f"{prefix}_{i}"
        keys.append(f":{k}")
        params[k] = v
    where.append(f"{column} IN ({','.join(keys)})")


def _base_where(symptom=None, start_time=None, end_time=None, stage=None, pn=None, servers=None):
    where = [_get_fail_status_clause()]
    params = {}
    if symptom:
        where.append("error_code = :symptom")
        params["symptom"] = symptom
    else:
        where.append("error_code IS NOT NULL AND error_code != ''")
    if start_time:
        where.append("log_time >= :start_time")
        params["start_time"] = start_time
    if end_time:
        where.append("log_time <= :end_time")
        params["end_time"] = end_time
    _append_in(where, params, "stage", _parse_list(stage), "st")
    _append_in(where, params, "pn", _parse_list(pn), "pn")
    _append_in(where, params, "server_name", _parse_list(servers), "srv")
    return where, params


def get_top_symptoms(project_key, start_time=None, end_time=None, stage=None, limit=10, pn=None, servers=None):
    engine = get_tenant_engine(project_key)
    years = [int(y) for y in get_years(project_key)]
    if not years:
        return []

    where, params = _base_where(None, start_time, end_time, stage, pn, servers)
    params["limit"] = limit
    where_sql = " AND ".join(where)

    union_parts = []
    for y in years:
        union_parts.append(f"""
            SELECT error_code, COUNT(*) AS cnt
            FROM log_index_{y}
            WHERE {where_sql}
            GROUP BY error_code
        """)

    sql = text(f"""
        SELECT error_code, SUM(cnt) AS total
        FROM ({' UNION ALL '.join(union_parts)}) t
        GROUP BY error_code
        ORDER BY total DESC
        LIMIT :limit
    """)

    with engine.connect() as conn:
        rows = conn.execute(sql, params).fetchall()

    return [{"rank": i, "symptom": r[0], "count": int(r[1])} for i, r in enumerate(rows, 1)]


def get_symptom_summary(project_key, symptom, start_time=None, end_time=None, stage=None, pn=None, servers=None):
    engine = get_tenant_engine(project_key)
    years = [int(y) for y in get_years(project_key)]
    if not years:
        return _empty_summary()

    where, params = _base_where(symptom, start_time, end_time, stage, pn, servers)
    where_sql = " AND ".join(where)

    union_parts = []
    for y in years:
        union_parts.append(f"""
            SELECT sn, fixture_id, log_time, pn, status, stage, server_name, relative_path
            FROM log_index_{y}
            WHERE {where_sql}
        """)
    fail_sql = text(" UNION ALL ".join(union_parts) + " ORDER BY log_time ASC")

    with engine.connect() as conn:
        fail_rows = conn.execute(fail_sql, params).fetchall()

    if not fail_rows:
        return _empty_summary()

    total_events = len(fail_rows)
    unique_sns = set()
    fixture_counter = defaultdict(int)
    sn_fail_times = defaultdict(list)

    for r in fail_rows:
        sn = (r[0] or "").strip()
        fixture = (r[1] or "UNKNOWN").strip()
        if sn:
            unique_sns.add(sn)
            sn_fail_times[sn].append(r[2])
        fixture_counter[fixture] += 1

    first_pass_loss = 0
    ntf_recovered = 0
    hard_fail = 0
    sn_details = {}

    if unique_sns:
        sn_list = list(unique_sns)
        sn_params = {}
        placeholders = []
        for i, sn in enumerate(sn_list):
            k = f"sn_{i}"
            placeholders.append(f":{k}")
            sn_params[k] = sn

        history_parts = []
        for y in years:
            history_parts.append(f"""
                SELECT sn, status, log_time, stage
                FROM log_index_{y}
                WHERE sn IN ({','.join(placeholders)})
            """)
        history_sql = text(" UNION ALL ".join(history_parts) + " ORDER BY sn, log_time ASC")

        with engine.connect() as conn:
            hist_rows = conn.execute(history_sql, sn_params).fetchall()

        sn_history = defaultdict(list)
        for r in hist_rows:
            sn_history[r[0]].append({
                "status": (r[1] or "").upper(),
                "log_time": r[2],
                "stage": r[3]
            })

        for sn in unique_sns:
            events = sn_history.get(sn, [])
            if not events:
                hard_fail += 1
                sn_details[sn] = {"type": "hard_fail", "fail_count": len(sn_fail_times.get(sn, []))}
                continue
            first_status = events[0]["status"]
            has_pass = any(e["status"] == "PASS" for e in events)
            has_fail = any(e["status"] in ("FAIL", "ABORT") for e in events)
            if first_status in ("FAIL", "ABORT"):
                first_pass_loss += 1
            if has_fail and has_pass:
                ntf_recovered += 1
                sn_details[sn] = {"type": "ntf", "fail_count": len(sn_fail_times.get(sn, []))}
            elif has_fail and not has_pass:
                hard_fail += 1
                sn_details[sn] = {"type": "hard_fail", "fail_count": len(sn_fail_times.get(sn, []))}
            else:
                sn_details[sn] = {"type": "other", "fail_count": len(sn_fail_times.get(sn, []))}

    fixture_rank = sorted(
        [{"fixture": k, "events": v, "share": round(v / total_events * 100, 1)}
         for k, v in fixture_counter.items()],
        key=lambda x: -x["events"]
    )
    ntf_rate = round(ntf_recovered / len(unique_sns) * 100, 1) if unique_sns else 0.0

    return {
        "total_events": total_events,
        "unique_sns": len(unique_sns),
        "first_pass_loss": first_pass_loss,
        "ntf_recovered": ntf_recovered,
        "ntf_rate": ntf_rate,
        "hard_fail": hard_fail,
        "fixture_count": len(fixture_counter),
        "fixture_rank": fixture_rank[:20],
        "top_fixture": fixture_rank[0]["fixture"] if fixture_rank else "-",
        "sn_details": sn_details,
    }


def get_failure_trend(project_key, symptom, start_time=None, end_time=None, stage=None, bucket="hour", pn=None, servers=None):
    engine = get_tenant_engine(project_key)
    years = [int(y) for y in get_years(project_key)]
    if not years:
        return []

    where, params = _base_where(symptom, start_time, end_time, stage, pn, servers)
    where_sql = " AND ".join(where)
    fmt = "%Y-%m-%d %H:00:00" if bucket == "hour" else "%Y-%m-%d"

    union_parts = []
    for y in years:
        union_parts.append(f"""
            SELECT DATE_FORMAT(log_time, '{fmt}') AS bucket, COUNT(*) AS cnt
            FROM log_index_{y}
            WHERE {where_sql}
            GROUP BY bucket
        """)

    sql = text(f"""
        SELECT bucket, SUM(cnt) AS total
        FROM ({' UNION ALL '.join(union_parts)}) t
        GROUP BY bucket
        ORDER BY bucket ASC
    """)

    with engine.connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [{"time": r[0], "count": int(r[1])} for r in rows]


def get_pn_distribution(project_key, symptom, start_time=None, end_time=None, stage=None, pn=None, servers=None):
    engine = get_tenant_engine(project_key)
    years = [int(y) for y in get_years(project_key)]
    if not years:
        return []

    where, params = _base_where(symptom, start_time, end_time, stage, pn, servers)
    where_sql = " AND ".join(where)

    union_parts = []
    for y in years:
        union_parts.append(f"""
            SELECT pn, COUNT(*) AS cnt, COUNT(DISTINCT sn) AS unique_sns
            FROM log_index_{y}
            WHERE {where_sql}
            GROUP BY pn
        """)

    sql = text(f"""
        SELECT pn, SUM(cnt) AS events, SUM(unique_sns) AS sns
        FROM ({' UNION ALL '.join(union_parts)}) t
        GROUP BY pn
        ORDER BY events DESC
        LIMIT 20
    """)

    with engine.connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [{"pn": r[0] or "UNKNOWN", "events": int(r[1]), "unique_sns": int(r[2])} for r in rows]


def get_affected_sns(project_key, symptom, start_time=None, end_time=None, stage=None, pn=None, limit=200, servers=None):
    engine = get_tenant_engine(project_key)
    years = [int(y) for y in get_years(project_key)]
    if not years:
        return []

    where, params = _base_where(symptom, start_time, end_time, stage, pn, servers)
    params["limit"] = limit
    where_sql = " AND ".join(where)

    union_parts = []
    for y in years:
        union_parts.append(f"""
            SELECT sn, fixture_id, log_time, pn, status, stage, server_name, relative_path, error_code
            FROM log_index_{y}
            WHERE {where_sql}
        """)

    sql = text(f"""
        SELECT * FROM ({' UNION ALL '.join(union_parts)}) t
        ORDER BY log_time DESC
        LIMIT :limit
    """)

    with engine.connect() as conn:
        rows = conn.execute(sql, params).fetchall()

    return [{
        "sn": r[0] or "",
        "fixture_id": r[1] or "",
        "log_time": r[2].strftime("%Y-%m-%d %H:%M:%S") if r[2] else "",
        "pn": r[3] or "",
        "status": r[4] or "",
        "stage": r[5] or "",
        "server_name": r[6] or "",
        "relative_path": r[7] or "",
        "error_code": r[8] or "",
    } for r in rows]


def get_fixture_detail(project_key, symptom, fixture_id, start_time=None, end_time=None, stage=None, pn=None, servers=None):
    engine = get_tenant_engine(project_key)
    years = [int(y) for y in get_years(project_key)]
    if not years:
        return []

    where, params = _base_where(symptom, start_time, end_time, stage, pn, servers)
    where.append("fixture_id = :fixture_id")
    params["fixture_id"] = fixture_id
    where_sql = " AND ".join(where)

    union_parts = []
    for y in years:
        union_parts.append(f"""
            SELECT sn, log_time, pn, status, stage, server_name, relative_path
            FROM log_index_{y}
            WHERE {where_sql}
        """)

    sql = text(f"""
        SELECT * FROM ({' UNION ALL '.join(union_parts)}) t
        ORDER BY log_time DESC
        LIMIT 500
    """)

    with engine.connect() as conn:
        rows = conn.execute(sql, params).fetchall()

    return [{
        "sn": r[0] or "",
        "log_time": r[1].strftime("%Y-%m-%d %H:%M:%S") if r[1] else "",
        "pn": r[2] or "",
        "status": r[3] or "",
        "stage": r[4] or "",
        "server_name": r[5] or "",
        "relative_path": r[6] or "",
    } for r in rows]


def _empty_summary():
    return {
        "total_events": 0,
        "unique_sns": 0,
        "first_pass_loss": 0,
        "ntf_recovered": 0,
        "ntf_rate": 0.0,
        "hard_fail": 0,
        "fixture_count": 0,
        "fixture_rank": [],
        "top_fixture": "-",
        "sn_details": {},
    }
