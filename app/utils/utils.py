import os
import json
import time
from datetime import datetime
from flask import request
from dotenv import load_dotenv
from app.constants import MAX_CACHE_BYTES

APP_DIR = os.path.dirname(os.path.abspath(__file__))
IP_MAP_PATH = os.path.join(APP_DIR,'ip_map.json')
CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(APP_DIR)), 'static','cache')


class SmartIpMap(dict):
    def __init__(self, full_map):
        super().__init__(full_map)
        self.full_map = full_map

    def _get_case_insensitive(self, target_dict, key, default):
        """内部辅助函数：支持忽略大小写从字典中取值"""
        if not isinstance(target_dict, dict) or key is None:
            return default
        # 1. 先尝试精确匹配
        if key in target_dict:
            return target_dict[key]
        # 2. 如果精确匹配不到，忽略大小写遍历查找
        lower_key = str(key).lower()
        for k, v in target_dict.items():
            if str(k).lower() == lower_key:
                return v
        return default

    def get(self, key, default=None):
        project_key = (
            request.args.get('project_key') or
            (request.json and request.json.get('project_key')) or
            request.form.get('project_key') or
            'log_system'
        ).strip().lower()

        if project_key in self.full_map and isinstance(self.full_map[project_key], dict):
            res = self._get_case_insensitive(self.full_map[project_key], key, None)
            if res is not None:
                return res
        return self._get_case_insensitive(self.full_map, key, default)

def load_ip_map():
    if not os.path.exists(IP_MAP_PATH):
        return SmartIpMap({})
    try:
        with open(IP_MAP_PATH, 'r', encoding='utf-8') as f:
            return SmartIpMap(json.load(f))
    except:
        return SmartIpMap({})

def get_target_year():
    return request.args.get('year', str(datetime.now().year))

def clean_cache():
    if not os.path.exists(CACHE_DIR):
        os.makedirs(CACHE_DIR, exist_ok=True)
        return

    files = []
    total_size = 0

    for f in os.listdir(CACHE_DIR):
        path = os.path.join(CACHE_DIR, f)
        if os.path.isfile(path):
            try:
                stat = os.stat(path)
                # 激进策略：顺便清理掉超过 12 小时没人看的文件
                if (time.time() - stat.st_atime) > 43200:
                    os.remove(path)
                    continue
                files.append({
                    'path': path,
                    'atime': stat.st_atime,
                    'size': stat.st_size
                })
                total_size += stat.st_size
            except: continue

    # 空间触发清理
    if total_size > MAX_CACHE_BYTES:
        files.sort(key=lambda x: x['atime']) # 最旧的在前

        # 释放到只剩下 40% 的占用，为大文件预留更多空间
        target_to_free = total_size - (MAX_CACHE_BYTES * 0.4)
        freed = 0
        for f_info in files:
            try:
                os.remove(f_info['path'])
                freed += f_info['size']
                if freed >= target_to_free: break
            except: pass

def get_env_variable(key: str, default: str = None, required: bool = False) -> str:
    """
    安全读取环境变量的通用函
    :param default: 如果找不到变量，返回的默认值
    :param required: 为 True 且找不到变量，程序会直接报错中断
    :return: 环境变量的值
    """
    load_dotenv()
    value = os.getenv(key)
    if value is None:
        if required:
            raise KeyError(f"Critical configuration missing: The necessary environment variable '{key}' could not be found. Please check your .env file!")
        return default
    return value