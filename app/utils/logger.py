import logging
from logging.handlers import RotatingFileHandler
import os

LOG_DIR = "/mnt/mysql/server_logs"
LOG_FILE = os.path.join(LOG_DIR, "flask_apps.log")
os.makedirs(LOG_DIR, exist_ok=True)

# def setup_logging():
#     logging.basicConfig(
#         level=logging.DEBUG,
#         format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
#         force=True
#     )

#     logging.getLogger("werkzeug").setLevel(logging.WARNING)
#     logging.getLogger("spnego").setLevel(logging.WARNING)
#     logging.getLogger("urllib3").setLevel(logging.WARNING)
#     logging.getLogger("werkzeug").setLevel(logging.WARNING)

def setup_logging():
    formatter = logging.Formatter(
        '%(asctime)s [%(levelname)s] %(name)s: %(message)s '
        '[%(pathname)s:%(lineno)d]'
    )
    root_logger = logging.getLogger()
    log_file = os.path.abspath(LOG_FILE)
    for h in root_logger.handlers:
        if (
            isinstance(h, RotatingFileHandler)
            and getattr(h, "baseFilename", None) == log_file
        ):
            return
    handler = RotatingFileHandler(
        LOG_FILE,
        maxBytes=10 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8"
    )
    handler.setFormatter(formatter)
    root_logger.addHandler(handler)
    root_logger.setLevel(logging.INFO)

    logging.getLogger("smbprotocol").setLevel(logging.WARNING)
    logging.getLogger("smbclient").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
