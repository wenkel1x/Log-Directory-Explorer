from app import create_portal_app
from werkzeug.middleware.proxy_fix import ProxyFix
from app.utils.logger import setup_logging
setup_logging()
app = create_portal_app()
app.wsgi_app = ProxyFix(app.wsgi_app,x_for=1,x_proto=1,x_host=1,x_prefix=1)
if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=False)
    #app.run(host='0.0.0.0',port=8001,debug=True)
