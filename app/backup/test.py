from ingestion_app import app
from app.services.ingestion_service import process_batch_insert

with app.app_context():

    process_batch_insert({
        "project_key": "log_system",
        "scan_id": 999999,
        "items": [
            {
                "server_name": "test_server",
                "share_name": "store",
                "file_name": "test.log",
                "relative_path": "store/test.log",
                "log_time": "2025-01-01 00:00:00",
                "pn": "TEST_PN_2",
                "sn": "TEST_REFACTOR_001",
                "status": "PASS",
                "stage": "FAT"
            }
        ]
    })

print("done")