from app.utils.utils import load_ip_map, CACHE_DIR
from app.utils.smb_pool import smb_pool
import io
import os
import zipfile

def get_local_file(server_name, rel_path, project_key):
    ip = load_ip_map().get(server_name)
    if not ip:
        raise ValueError("IP not found")
    return smb_pool.get_local_cache(
        server_name, rel_path, ip, CACHE_DIR, project_key=project_key
    )

def create_zip_buffer(files, project_key):
    memory_output = io.BytesIO()
    ip_map = load_ip_map()
    with zipfile.ZipFile(memory_output, 'w', zipfile.ZIP_DEFLATED) as zf:
        for item in files:
            srv, rel_path = item.get('server'), item.get('path')
            ip = ip_map.get(srv)
            if not ip:
                continue
            try:
                local_file, filename = smb_pool.get_local_cache(
                    srv, rel_path, ip, CACHE_DIR, project_key=project_key
                )
                if os.path.exists(local_file):
                    zf.write(local_file, arcname=f"{filename}")
            except Exception:
                continue

    memory_output.seek(0)
    return memory_output