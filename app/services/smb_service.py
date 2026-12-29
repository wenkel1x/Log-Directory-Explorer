from app.utils.utils import load_ip_map, CACHE_DIR
from app.utils.smb_pool import smb_pool
import io
import os
import zipfile
import logging
from flask import abort

logger = logging.getLogger(__name__)

def get_local_file(server_name, rel_path, project_key):
    ip = load_ip_map().get(server_name)
    if not ip:
        raise ValueError(f"IP not found: {server_name}")
    return smb_pool.get_local_cache(server_name, rel_path, ip, CACHE_DIR, project_key=project_key)

def create_zip_buffer(files, project_key):
    memory_output = io.BytesIO()
    with zipfile.ZipFile(memory_output,"w",zipfile.ZIP_DEFLATED) as zf:
        for item in files:
            server_name = item.get("server")
            rel_path = item.get("path")
            try:
                local_file, filename = get_local_file(server_name, rel_path, project_key)
                if os.path.exists(local_file):
                    zf.write(local_file, arcname=filename)
            except Exception:
                continue
    memory_output.seek(0)
    return memory_output

def read_text_file(server_name, rel_path, project_key):
    try:
        local_file, _ = get_local_file(server_name, rel_path, project_key)
        if not local_file or not os.path.exists(local_file):
            print(f"[Warning] Local file not found for {server_name} -> {rel_path}")
            abort(404, description=f"Log file not found: {rel_path}")
            
        with open(local_file, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
            
    except Exception as e:
        if hasattr(e, 'code') and e.code == 404:
            raise e
        print(f"[Error] Failed to read text file: {e}")
        abort(404, description=str(e))