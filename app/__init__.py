from flask import Flask,request, abort
from flask_sqlalchemy import SQLAlchemy
import urllib.parse
from app.utils.utils import get_env_variable



# 全局唯一的 db 对象
db = SQLAlchemy()

def _security_gate():
    # 如果请求路径是以 /api/ 开头的接口
    if request.path.startswith('/api/'):
        return
    # 本機 / 開發環境直接放行
    if request.remote_addr in ('127.0.0.1', '::1', 'localhost'):
        return

    # analysis API 暫時放行（可依需求再收緊）
    if request.path.startswith('/api/analysis/'):
        return
        
    referer = request.headers.get('Referer')
    if not referer or "10.94.99.153" not in referer:
        print(f"[Security Block] Blocked unauthorized API access to {request.path} from {request.remote_addr}")
        abort(403, description="Access denied: Requests must originate from the official portal UI.")

def _configure_common(app):
    raw_password = get_env_variable("DB_PASSWORD", required=True)
    db_port = get_env_variable("DB_PORT", required=True)
    safe_password = urllib.parse.quote_plus(raw_password)

    app.config['SQLALCHEMY_DATABASE_URI'] = f'mysql+pymysql://root:{safe_password}@127.0.0.1:{db_port}/log_system?charset=utf8mb4'
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

    app.config['SQLALCHEMY_BINDS'] = {
        'log_system': f'mysql+pymysql://root:{safe_password}@127.0.0.1:{db_port}/log_system?charset=utf8mb4',
        'ict_log_system': f'mysql+pymysql://root:{safe_password}@127.0.0.1:{db_port}/ict_log_system?charset=utf8mb4'
    }

    app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
        "pool_size": 20,
        "max_overflow": 40,
        "pool_recycle": 1800,
        "pool_pre_ping": True,
        "pool_timeout": 30
    }

    db.init_app(app)

def create_portal_app():
    """前端展示服务"""
    app = Flask(__name__, template_folder='../templates', static_folder='../static')
    _configure_common(app)
    app.before_request(_security_gate)

    with app.app_context():
        from .main import main_bp
        from .routes.search import search_bp
        from .routes.tree import tree_bp
        from .routes.analysis import analysis_bp
        app.register_blueprint(main_bp)
        app.register_blueprint(search_bp)
        app.register_blueprint(tree_bp)
        app.register_blueprint(analysis_bp)

    return app

def create_ingestion_app():
    """后端上报服务"""
    app = Flask(__name__)
    _configure_common(app)

    with app.app_context():
        from .routes.upload import upload_bp
        app.register_blueprint(upload_bp)

    return app