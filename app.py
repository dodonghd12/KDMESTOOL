from flask import Flask, render_template, request, jsonify, session, redirect, url_for, Response, make_response, send_file # type: ignore
from flask_session import Session
from decimal import Decimal
from functools import wraps
import pytz # type: ignore
import urllib3 # type: ignore
import requests # type: ignore
import os
import sys
import json
_base_dir = os.path.dirname(os.path.abspath(__file__))
_ocr_libs_path = os.path.join(_base_dir, 'ocr_libs')
if os.path.exists(_ocr_libs_path) and _ocr_libs_path not in sys.path:
    sys.path.append(_ocr_libs_path)
import base64
import yaml
import hashlib
import hmac
from datetime import datetime, timezone, timedelta, date
import re
import glob
import subprocess
import shutil
from typing import Optional
from db_execute import (execute_pg_select_query, execute_pg_kv1_select_query, execute_pg_update_query, execute_pg_kv1_update_query, execute_pg_dev_select_query, execute_pg_insert_query, execute_mssql_select_query, execute_mssql_dml_query)
from db_connections import (
    get_pg_connection,
    get_pg_prod_connection,
    get_pg_dev_connection,
    get_pg_kv1_connection,
    get_kv1_log_mssql_connection,
    get_current_db_env,
    DatabaseError,
    DatabaseConnectionError,
    DatabaseQueryError
)
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import difflib
import time
import uuid
import logging
from urllib3.util.retry import Retry
from requests.adapters import HTTPAdapter

logger = logging.getLogger(__name__)

_gitlab_session = None
_gitlab_session_lock = threading.Lock()
_recipe_path_cache = {}
_recipe_not_found_cache = {}
_yaml_not_found_cache = {}
_recipe_cache_lock = threading.Lock()
_RECIPE_NOT_FOUND_TTL = 180
_tree_subfolders_cache = {}
_tree_subfolders_cache_timestamps = {}
_tree_subfolders_lock = threading.Lock()
_TREE_CACHE_TTL = 3600

_commit_diff_cache = {}
_commit_diff_lock = threading.Lock()
_commit_detail_cache = {}
_commit_detail_lock = threading.Lock()

_actions_diff_cache = {}
_actions_diff_lock = threading.Lock()
_raw_actions_cache = {}
_raw_actions_lock = threading.Lock()
_actions_mr_cache = {}
_actions_mr_lock = threading.Lock()
_actions_pipeline_cache = {}
_actions_pipeline_lock = threading.Lock()

_recipe_commit_info_cache = {}
_recipe_commits_raw_cache = {}
_recipe_commit_info_timestamps = {}
_recipe_commit_info_lock = threading.Lock()
_RECIPE_INFO_CACHE_TTL = 900  # 15 mins cache for recipe commit dates & authors

_actions_window_cache = {}
_actions_window_lock = threading.Lock()


LOG_YAML_DELETED_NETWORK_PATH = r"\\198.1.10.2\Vitinh\Thu\QUAN TRONG KHONG XOA\log_yaml_deleted_alerts.jsonl"
LOG_YAML_DELETED_LOCAL_PATH = os.path.join(os.path.dirname(__file__), "log_yaml_deleted_alerts.jsonl")

POSTGRES_AUDIT_LOG_NETWORK_DIR = r"\\198.1.10.2\Vitinh\Thu\QUAN TRONG KHONG XOA\KvmesAuditDaemonLog"
POSTGRES_AUDIT_LOG_LOCAL_DIR = os.path.join(os.path.dirname(__file__), "KvmesAuditDaemonLog")

def get_yaml_deleted_log_path():
    try:
        net_dir = os.path.dirname(LOG_YAML_DELETED_NETWORK_PATH)
        if os.path.exists(net_dir):
            return LOG_YAML_DELETED_NETWORK_PATH
    except Exception:
        pass
    return LOG_YAML_DELETED_LOCAL_PATH

def validate_actions_yaml_content(content: str, recipe_id: str = '', actual_filename: str = '', match_type: str = '') -> dict:
    """
    Kiểm tra tính hợp lệ về cú pháp và cấu trúc thụt lề của file actions.yaml.
    Quy tắc:
    - recipe:
        files: (bắt buộc thụt lề 2 khoảng trắng dưới recipe:)
          - <tên_file.yaml>
    """
    result = {
        'is_valid': True,
        'has_indent_error': False,
        'errors': [],
        'parsed_recipe_files': []
    }

    if not content or not content.strip():
        result['is_valid'] = False
        result['errors'].append('Nội dung actions.yaml rỗng')
        return result

    # 1. Parse YAML với PyYAML
    parsed_yaml = None
    try:
        parsed_yaml = yaml.safe_load(content)
    except Exception as e:
        result['is_valid'] = False
        result['errors'].append(f'Lỗi cú pháp YAML (YAML Syntax Error): {str(e)}')

    # 2. Phân tích cấu trúc YAML
    if isinstance(parsed_yaml, dict):
        recipe_block = parsed_yaml.get('recipe')
        root_files = parsed_yaml.get('files')

        if root_files is not None and (recipe_block is None or not isinstance(recipe_block, dict) or 'files' not in recipe_block):
            result['is_valid'] = False
            result['has_indent_error'] = True
            result['errors'].append("Khóa 'files:' đang nằm ở cấp ngoài cùng (root) thay vì thụt lề 2 khoảng trắng dưới 'recipe:'")

        if isinstance(recipe_block, dict):
            r_files = recipe_block.get('files', [])
            if isinstance(r_files, list):
                result['parsed_recipe_files'] = [str(f) for f in r_files]
        elif recipe_block is None and 'recipe' in parsed_yaml:
            result['is_valid'] = False
            result['has_indent_error'] = True
            result['errors'].append("Khối 'recipe:' bị rỗng (None) do các khóa con (như 'files:') không được thụt lề vào trong")

    # 3. Quét từng dòng kiểm tra thụt lề chính xác của 'files:' sau 'recipe:'
    lines = content.splitlines()
    in_recipe_section = False
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue

        if line.startswith('recipe:'):
            in_recipe_section = True
            continue

        if in_recipe_section:
            if not line.startswith(' ') and not line.startswith('\t'):
                if stripped.startswith('files:'):
                    result['is_valid'] = False
                    result['has_indent_error'] = True
                    err_msg = f"Dòng {idx + 1}: 'files:' không được thụt lề 2 khoảng trắng dưới 'recipe:' (Đang ở lề ngoài cùng)"
                    if err_msg not in result['errors']:
                        result['errors'].append(err_msg)
                in_recipe_section = False
            else:
                if stripped.startswith('files:'):
                    indent_len = len(line) - len(line.lstrip(' '))
                    if indent_len < 2:
                        result['is_valid'] = False
                        result['has_indent_error'] = True
                        err_msg = f"Dòng {idx + 1}: 'files:' thụt lề không đúng ({indent_len} space thay vì tối thiểu 2 spaces)"
                        if err_msg not in result['errors']:
                            result['errors'].append(err_msg)

    # 4. Kiểm tra xem quy cách có trong files hay không theo actual_filename / recipe_id
    candidate_stems = set()
    for name in [actual_filename, recipe_id]:
        if name:
            stem = os.path.splitext(os.path.basename(name))[0].strip().lower()
            if stem:
                candidate_stems.add(stem)
                sanitized = re.sub(r'[:\\/*?"<>|+ ]', '_', stem)
                sanitized = re.sub(r'_+', '_', sanitized)
                candidate_stems.add(sanitized)
                candidate_stems.add(sanitized.replace('_', ''))

    found_in_recipe_files = False
    for rf in result.get('parsed_recipe_files', []):
        rf_clean = str(rf).strip().lower()
        rf_stem = os.path.splitext(rf_clean)[0]
        rf_sanitized = re.sub(r'[:\\/*?"<>|+ ]', '_', rf_stem)
        rf_sanitized = re.sub(r'_+', '_', rf_sanitized)
        rf_condensed = rf_sanitized.replace('_', '')

        for c_stem in candidate_stems:
            if c_stem in rf_clean or c_stem in rf_stem or c_stem in rf_sanitized or (c_stem in rf_condensed and len(c_stem) > 5):
                found_in_recipe_files = True
                break
        if found_in_recipe_files:
            break

    display_name = actual_filename or recipe_id
    # Khi commit là thao tác gỡ bỏ (remove), file đương nhiên không còn trong actions.yaml mới
    if match_type != 'remove' and result['is_valid'] and not found_in_recipe_files and result['parsed_recipe_files']:
        result['errors'].append(f"Không tìm thấy tên quy cách '{display_name}' trong danh sách files của 'recipe:'")

    if result['errors']:
        result['is_valid'] = False

    return result

def validate_recipe_yaml_content(content: str, product_type: str = None, label_config_keys: list = None, all_keys_map: dict = None, payload_product_type: str = None) -> dict:
    """
    Kiểm tra tính hợp lệ về cú pháp, cấu trúc và thụt lề của file Recipe YAML theo schema KDMES/DUI uploader.
    Phát hiện các lỗi thường gặp:
    - Tab characters thay vì spaces
    - Lỗi cú pháp YAML (PyYAML parse error)
    - Khóa 'configs:' hoặc các thuộc tính quá trình bị thụt lề lồng bên trong 'out-product:' (lỗi: field configs not found in type snr.RecipeOutputProduct)
    - Thụt lề sai lệch giữa 'configs:' và 'out-product:'
    - Khóa 'controls:' rỗng không khai báo 'controls: []'
    - Khóa trong version.note không khớp label-config
    - tools.type và tools.ID không hợp lệ
    """
    result = {
        'is_valid': True,
        'has_indent_error': False,
        'errors': [],
        'total_errors': 0
    }

    if not content or not content.strip():
        result['is_valid'] = False
        result['errors'].append({'lineIndex': 0, 'line_number': 1, 'type': 'empty', 'message': 'Nội dung file YAML rỗng'})
        result['total_errors'] = len(result['errors'])
        return result

    lines = content.splitlines()

    # 1. Kiểm tra ký tự TAB
    for idx, line in enumerate(lines):
        if line.startswith('\t') or (line.lstrip(' ').startswith('\t')):
            result['errors'].append({
                'lineIndex': idx,
                'line_number': idx + 1,
                'type': 'tab_character',
                'message': f'Dòng {idx + 1}: Sử dụng ký tự TAB (\\t) để thụt lề. YAML yêu cầu dùng khoảng trắng (spaces).'
            })

    # 2. Parse thử với PyYAML để bắt lỗi cú pháp
    try:
        yaml.safe_load(content)
    except yaml.YAMLError as e:
        line_num = getattr(e, 'problem_mark', None)
        line_idx = (line_num.line) if line_num else 0
        col_idx = (line_num.column + 1) if line_num else 1
        problem = getattr(e, 'problem', str(e))
        result['errors'].append({
            'lineIndex': line_idx,
            'line_number': line_idx + 1,
            'type': 'yaml_syntax_error',
            'message': f'Dòng {line_idx + 1}, Cột {col_idx}: Lỗi cú pháp YAML: {problem}'
        })

    # 3. Phân tích ngữ cảnh từng dòng theo cấu trúc processes -> out-product -> configs
    in_out_product = False
    out_product_indent = 0
    in_process = False

    valid_tool_types = {
        'MOLD', 'BLADDER', 'RING', 'BLOCK',
        'PREFORMER', 'PREFORMER-1', 'PREFORMER-2', 'PREFORMER-3', 'PREFORMER-4',
        'COLOR_LINE_LEFT_1', 'COLOR_LINE_LEFT_2', 'COLOR_LINE_LEFT_3',
        'COLOR_LINE_MIDDLE',
        'COLOR_LINE_RIGHT_1', 'COLOR_LINE_RIGHT_2', 'COLOR_LINE_RIGHT_3', 'COLOR_LINE_RIGHT_4',
        'MARKING'
    }

    indent_stack = []

    for idx, line in enumerate(lines):
        trimmed = line.lstrip(' ')
        if not trimmed or trimmed.startswith('#'):
            continue
        indent = len(line) - len(trimmed)

        while indent_stack and indent_stack[-1]['indent'] >= indent:
            indent_stack.pop()

        key_match = re.match(r'^-?\s*([\w\-]+)\s*:', trimmed)
        current_key = key_match.group(1) if key_match else ''
        if current_key:
            indent_stack.append({'indent': indent, 'type': current_key})

        # Bắt đầu 1 process mới trong processes
        if re.match(r'^\s*-\s*name\s*:', line) or (re.match(r'^\s*name\s*:', line) and indent_stack and indent_stack[-1]['type'] == 'processes'):
            in_process = True
            in_out_product = False

        # Gặp out-product
        if re.match(r'^\s*out-product\s*:', line):
            in_out_product = True
            out_product_indent = indent
            continue

        if in_out_product:
            if indent <= out_product_indent:
                in_out_product = False
            else:
                if current_key:
                    clean_k = current_key.lower()
                    if clean_k in {'configs', 'batch-size', 'common-properties', 'steps', 'controls', 'materials', 'tools'}:
                        result['errors'].append({
                            'lineIndex': idx,
                            'line_number': idx + 1,
                            'type': 'misplaced_configs_in_out_product',
                            'message': f"Dòng {idx + 1}: Khóa '{current_key}:' đang bị thụt lề lồng bên trong 'out-product:' ({indent} spaces > {out_product_indent} spaces). Khóa này phải nằm ngang cấp với 'out-product:' ({out_product_indent} spaces). Lỗi này sẽ khiến Go Uploader/DUI báo lỗi: 'field {current_key} not found in type snr.RecipeOutputProduct'."
                        })

        if re.match(r'^\s*configs\s*:', line):
            if in_process and out_product_indent > 0:
                if indent > out_product_indent:
                    result['errors'].append({
                        'lineIndex': idx,
                        'line_number': idx + 1,
                        'type': 'configs_indent_error',
                        'message': f"Dòng {idx + 1}: Khóa 'configs:' đang thụt lề {indent} spaces (lớn hơn 'out-product:' {out_product_indent} spaces). 'configs:' phải cùng cấp thụt lề {out_product_indent} spaces như 'out-product:'."
                    })

        # Kiểm tra controls rỗng
        if re.match(r'^\s*controls\s*:', line):
            after = line.split(':', 1)[1].strip()
            if after in ('null', '~'):
                result['errors'].append({
                    'lineIndex': idx,
                    'line_number': idx + 1,
                    'type': 'controls_empty',
                    'message': "controls: Khóa controls không có dữ liệu, bắt buộc phải khai báo là 'controls: []'"
                })
            elif not after or after.startswith('#'):
                has_children = False
                for j in range(idx + 1, len(lines)):
                    nxt = lines[j].lstrip(' ')
                    if not nxt or nxt.startswith('#'):
                        continue
                    nxt_indent = len(lines[j]) - len(nxt)
                    if nxt_indent > indent or (nxt_indent == indent and nxt.startswith('-')):
                        has_children = True
                    break
                if not has_children:
                    result['errors'].append({
                        'lineIndex': idx,
                        'line_number': idx + 1,
                        'type': 'controls_empty',
                        'message': "controls: Khóa controls không có dữ liệu, bắt buộc phải khai báo là 'controls: []'"
                    })

    # 4. Kiểm tra các giá trị trong steps -> materials (mọi product_type) và controls (khi product_type là GREEN_TIRE)
    is_green_tire = any(
        str(pt or '').strip().upper() == 'GREEN_TIRE'
        for pt in (product_type, payload_product_type)
    )
    try:
        composed_tree = yaml.compose(content)
        if composed_tree:
            def check_step_items_seq(items_seq, is_control=False):
                if not isinstance(items_seq, yaml.SequenceNode):
                    return
                for item in items_seq.value:
                    if not isinstance(item, yaml.MappingNode):
                        continue
                    item_name = ''
                    value_node = None
                    for m_k, m_v in item.value:
                        k_str = str(m_k.value).strip()
                        if k_str == 'name' and hasattr(m_v, 'value'):
                            item_name = str(m_v.value).strip()
                        elif k_str == 'value' and isinstance(m_v, yaml.MappingNode):
                            value_node = m_v

                    if value_node is None:
                        continue

                    val_keys = {str(vk.value).strip(): (vk, vv) for vk, vv in value_node.value}

                    # Materials bắt buộc có mid; Controls với GREEN_TIRE không được để mid rỗng ("")
                    if 'mid' not in val_keys:
                        if not is_control:
                            result['errors'].append({
                                'lineIndex': value_node.start_mark.line,
                                'line_number': value_node.start_mark.line + 1,
                                'type': 'material_value_mid_missing',
                                'message': f"Dòng {value_node.start_mark.line + 1}: Material '{item_name}' - Mục 'value' thiếu thuộc tính 'mid'. Bắt buộc phải có dữ liệu."
                            })
                        continue

                    k_n, v_n = val_keys['mid']
                    line_idx = k_n.start_mark.line
                    is_null = (getattr(v_n, 'tag', '') == 'tag:yaml.org,2002:null')
                    raw_val = '' if is_null else str(getattr(v_n, 'value', '')).strip()
                    if raw_val == '':
                        if is_control:
                            result['errors'].append({
                                'lineIndex': line_idx,
                                'line_number': line_idx + 1,
                                'type': 'control_value_mid_empty',
                                'message': f"Dòng {line_idx + 1}: Control '{item_name}' - Mục 'mid' không được để trống ('mid: \"\"') đối với GREEN_TIRE."
                            })
                        else:
                            result['errors'].append({
                                'lineIndex': line_idx,
                                'line_number': line_idx + 1,
                                'type': 'material_value_mid_empty',
                                'message': f"Dòng {line_idx + 1}: Material '{item_name}' - Mục 'mid' bắt buộc phải có dữ liệu (không được để trống 'mid:' hoặc để rỗng 'mid: \"\"')."
                            })

            def walk_step_nodes(node, in_step=False):
                if isinstance(node, yaml.MappingNode):
                    for k_node, v_node in node.value:
                        key = str(k_node.value).strip()
                        if key in ('steps', 'step'):
                            walk_step_nodes(v_node, in_step=True)
                        elif key == 'materials' and in_step:
                            check_step_items_seq(v_node, is_control=False)
                        elif key == 'controls' and is_green_tire:
                            check_step_items_seq(v_node, is_control=True)
                        else:
                            walk_step_nodes(v_node, in_step=in_step)
                elif isinstance(node, yaml.SequenceNode):
                    for item in node.value:
                        walk_step_nodes(item, in_step=in_step)

            walk_step_nodes(composed_tree)
    except Exception:
        pass

    result['total_errors'] = len(result['errors'])
    result['is_valid'] = (result['total_errors'] == 0)
    result['has_indent_error'] = any('thụt lề' in e['message'] or 'indent' in e.get('type', '') for e in result['errors'])
    return result

def get_gitlab_token():
    token = os.environ.get('GITLAB_PRIVATE_TOKEN', '').strip()
    if token:
        return token

    # Check candidate paths for .env
    candidate_paths = [
        os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'),
        os.path.join(os.getcwd(), '.env'),
        r'E:\KV2_Services\KDMES\MATERIALMANAGEMENT_PUBLISH\.env',
        r'\\198.1.9.245\KV2_Services\KDMES\MATERIALMANAGEMENT_PUBLISH\.env'
    ]
    for env_path in candidate_paths:
        if os.path.exists(env_path):
            try:
                with open(env_path, 'r', encoding='utf-8') as f:
                    for line in f:
                        line = line.strip()
                        if line.startswith('GITLAB_PRIVATE_TOKEN='):
                            val = line.split('=', 1)[1].strip().strip('"\'')
                            if val:
                                os.environ['GITLAB_PRIVATE_TOKEN'] = val
                                return val
            except Exception:
                pass

    return os.environ.get('GITLAB_PRIVATE_TOKEN', '')

gitlab_private_token = get_gitlab_token()

def get_gitlab_session():
    global _gitlab_session
    if _gitlab_session is None:
        with _gitlab_session_lock:
            if _gitlab_session is None:
                token = get_gitlab_token()
                s = requests.Session()
                retries = Retry(total=2, backoff_factor=0.2, status_forcelist=[500, 502, 503, 504])
                adapter = HTTPAdapter(pool_connections=50, pool_maxsize=50, max_retries=retries)
                s.mount('https://', adapter)
                s.mount('http://', adapter)
                s.headers.update({
                    'PRIVATE-TOKEN': token,
                    'User-Agent': 'KDMESTOOL-Client/1.0'
                })
                s.verify = False
                _gitlab_session = s
    else:
        token = get_gitlab_token()
        if token and _gitlab_session.headers.get('PRIVATE-TOKEN') != token:
            _gitlab_session.headers['PRIVATE-TOKEN'] = token
    return _gitlab_session

def get_repository_tree_subfolders(project_id: int, path_prefix: str) -> list:
    """
    Fetch subfolder names under path_prefix in GitLab repository tree.
    Cached for 1 hour to provide instant subfolder resolution.
    """
    global _tree_subfolders_cache, _tree_subfolders_cache_timestamps
    cache_key = (project_id, path_prefix)
    now = time.time()
    with _tree_subfolders_lock:
        if cache_key in _tree_subfolders_cache:
            ts = _tree_subfolders_cache_timestamps.get(cache_key, 0)
            if now - ts < _TREE_CACHE_TTL:
                return _tree_subfolders_cache[cache_key]

    s = get_gitlab_session()
    try:
        url = f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/tree'
        r = s.get(url, params={'path': path_prefix, 'per_page': 100}, timeout=4)
        if r.ok and isinstance(r.json(), list):
            subdirs = [x['name'] for x in r.json() if x.get('type') == 'tree']
            with _tree_subfolders_lock:
                _tree_subfolders_cache[cache_key] = subdirs
                _tree_subfolders_cache_timestamps[cache_key] = now
            return subdirs
    except Exception as e:
        logger.warning(f"Error fetching tree for {project_id} at {path_prefix}: {e}")
    return []


def get_prdexp_expdays() -> dict:
    """
    Truy vấn bảng [erp].[dbo].[prdexp] trên SQL Server 10.33 để lấy hạn sử dụng expday theo từng loại sản phẩm.
    """
    query = """
        SELECT [id], [subno], [factory], [ptype], [itcls], [rubkind], [rubno], [expday], [indat], [usrno]
        FROM [erp].[dbo].[prdexp]
        WHERE factory = 'V'
          AND ptype NOT IN ('RD', 'RR', 'RC', 'RB')
    """
    rubkind_map = {}
    try:
        rows, cols = execute_mssql_select_query(query)
        cols_lower = [str(c).lower() for c in cols]
        rubkind_idx = cols_lower.index('rubkind') if 'rubkind' in cols_lower else 5
        expday_idx = cols_lower.index('expday') if 'expday' in cols_lower else 7

        for r in rows:
            rk = str(r[rubkind_idx]).strip().upper() if len(r) > rubkind_idx and r[rubkind_idx] is not None else ""
            ed = r[expday_idx] if len(r) > expday_idx else None
            if rk and ed is not None:
                rubkind_map[rk] = ed
    except Exception as e:
        print(f"Error querying prdexp from SQL Server 10.33: {e}")
        return {}

    # Quy tắc ánh xạ Product Type -> danh sách rubkind
    product_type_rubkinds = {
        'STEEL_BELT': ['TRANG BO KEM'],
        'PLY': ['TRANG BO VAI'],
        'CARCASS_PLY': ['CAT BO VAI'],
        'INNER_LINER': ['KMT'],
        'BEAD': ['VONG TANH'],
        'BEAD_AND_BEAD_FILLER_PREASSEMBLY': ['TANH BA CANH'],
        'CHAFER': ['TANH CHONG CO'],
        'BELT_AND_EDGE_GUM_PREASSEMBLY': ['CAT BO KEM', 'CAT BO KEM (EDGE)'],
        'SQUEEZE': ['EDGE'],
        'CAP_PLY': ['SNOW', 'BIG SNOW'],
        'SIDEWALL': ['KH'],
        'TREAD': ['KMN'],
        'GREEN_TIRE': ['VO SONG'],
    }

    expday_map = {}
    for ptype, kinds in product_type_rubkinds.items():
        matched_expdays = []
        for k in kinds:
            val = rubkind_map.get(k.upper())
            if val is not None and val not in matched_expdays:
                matched_expdays.append(val)
        if matched_expdays:
            expday_map[ptype] = " / ".join(str(x) for x in matched_expdays) if len(matched_expdays) > 1 else str(matched_expdays[0])

    return expday_map

_TECH_SPEC_CACHE = {}
_TECH_SPEC_CACHE_TIMESTAMP = 0
_TECH_SPEC_CACHE_TTL = 60  # Cache 60s để tối ưu hiệu năng và độ mượt mà

def get_technical_specifications_data(force_refresh: bool = False) -> dict:
    """
    Tải trực tiếp cấu hình thông số kỹ thuật động từ bảng PostgreSQL kvmes.material_resource_config:
    SELECT product_type, config, updated_at, updated_by, source FROM kvmes.material_resource_config;
    Kết hợp thời gian chờ/hạn sử dụng từ limitary-hour (Project 99) và SQL Server ERP 10.33 (get_prdexp_expdays).
    """
    global _TECH_SPEC_CACHE, _TECH_SPEC_CACHE_TIMESTAMP
    now = time.time()
    if not force_refresh and _TECH_SPEC_CACHE and (now - _TECH_SPEC_CACHE_TIMESTAMP < _TECH_SPEC_CACHE_TTL):
        return _TECH_SPEC_CACHE

    # 1. Truy vấn trực tiếp từ bảng kvmes.material_resource_config
    product_types = []
    config_map = {}
    keys_by_product_type = {}
    resource_map = {}

    PREFERRED_ORDER = [
        'INNER_LINER', 'CARCASS_PLY', 'SIDEWALL', 'TREAD', 'BEAD',
        'BEAD_AND_BEAD_FILLER_PREASSEMBLY', 'CHAFER', 'GREEN_TIRE',
        'STEEL_BELT', 'PLY', 'BELT_AND_EDGE_GUM_PREASSEMBLY', 'SQUEEZE', 'CAP_PLY'
    ]

    try:
        query_mrc = "SELECT product_type, config, updated_at, updated_by, source FROM kvmes.material_resource_config;"
        rows, _ = execute_pg_select_query(query_mrc)
        if not rows:
            rows, _ = execute_pg_dev_select_query(query_mrc)

        if rows:
            for row in rows:
                ptype = str(row[0] or '').strip().upper()
                if not ptype:
                    continue
                product_types.append(ptype)
                raw_cfg = row[1]
                if isinstance(raw_cfg, str):
                    try:
                        raw_cfg = json.loads(raw_cfg)
                    except Exception:
                        continue
                if not isinstance(raw_cfg, dict):
                    continue

                req_labels = raw_cfg.get('required-labels') or raw_cfg.get('required_labels') or []
                table_rows = []
                keys = []
                res_dict = {}
                for lbl in req_labels:
                    if isinstance(lbl, dict):
                        key = str(lbl.get('key') or '').strip()
                        resource = lbl.get('resource')
                        if key:
                            keys.append(key)
                            if resource is not None:
                                try:
                                    res_val = int(resource)
                                except (ValueError, TypeError):
                                    res_val = str(resource).strip()
                                res_dict[key] = res_val
                        langs = lbl.get('languages', {}) if isinstance(lbl.get('languages'), dict) else {}
                        l_lower = {str(k).lower(): str(v).strip() for k, v in langs.items() if v}
                        if key or langs:
                            table_rows.append([
                                key,
                                l_lower.get('vi') or l_lower.get('vn') or '',
                                l_lower.get('cn') or '',
                                l_lower.get('tw') or '',
                                l_lower.get('en') or '',
                                l_lower.get('id') or ''
                            ])
                config_map[ptype] = table_rows
                keys_by_product_type[ptype] = keys
                if res_dict:
                    resource_map[ptype] = res_dict

            # Sắp xếp product_types ưu tiên các loại chuẩn hiển thị trước
            product_types.sort(key=lambda x: (PREFERRED_ORDER.index(x) if x in PREFERRED_ORDER else 999, x))
    except Exception as pg_err:
        app.logger.error(f"Error querying kvmes.material_resource_config: {pg_err}")

    # 2. Giữ nguyên: Tải limitary-hour.yaml từ Project 99 (cho standing_time & limitary_hour / expday-kd)
    limitary_hours = {}
    try:
        s = get_gitlab_session()
        ref = 'master'
        project_id_lh = 99
        encoded_path_lh = 'yamls%2Flimitary-hour.yaml'
        content_raw_lh = ''
        raw_url_lh = f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id_lh}/repository/files/{encoded_path_lh}/raw'
        r_lh = s.get(raw_url_lh, params={'ref': ref}, timeout=6)
        if r_lh.status_code == 200:
            content_raw_lh = r_lh.text
        elif r_lh.status_code not in [401, 403]:
            file_url = f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id_lh}/repository/files/{encoded_path_lh}'
            r2 = s.get(file_url, params={'ref': ref}, timeout=6)
            if r2.ok:
                c_b64 = r2.json().get('content', '')
                if c_b64:
                    content_raw_lh = base64.b64decode(c_b64).decode('utf-8')

        if content_raw_lh:
            parsed_lh = yaml.safe_load(content_raw_lh)
            if isinstance(parsed_lh, list):
                for item in parsed_lh:
                    if isinstance(item, dict) and item.get('product-type'):
                        pt = str(item.get('product-type')).strip().upper()
                        lh_obj = item.get('limitary-hour', {})
                        if isinstance(lh_obj, dict):
                            min_v = lh_obj.get('min')
                            max_v = lh_obj.get('max')
                            limitary_hours[pt] = {
                                'standing_time': min_v,
                                'limitary_hour': max_v
                            }
    except Exception as lh_err:
        app.logger.warning(f"Error loading limitary-hour yaml: {lh_err}")

    # 3. Giữ nguyên: Tải hạn sử dụng expday-kv từ SQL Server ERP 10.33
    expdays = get_prdexp_expdays()

    result = {
        'product_types': product_types,
        'config_map': config_map,
        'keys_by_product_type': keys_by_product_type,
        'resource_map': resource_map,
        'limitary_hours': limitary_hours,
        'expdays': expdays,
        'source': 'material_resource_config'
    }

    if product_types:
        _TECH_SPEC_CACHE = result
        _TECH_SPEC_CACHE_TIMESTAMP = now

    return result

def get_recipe_id_variants(recipe_id: str) -> list:
    """
    Generate variants of recipe_id to handle MES naming conventions vs GitLab filename sanitization.
    MES IDs may have special characters like '+', '*', spaces, which GitLab normalizes to '_'.
    Returns a deduplicated list of non-empty variant strings: e.g. [clean_id, sanitized_id].
    """
    if not recipe_id:
        return []
    clean_id = recipe_id.replace('.yaml', '').strip()
    if not clean_id:
        return []
    variants = [clean_id]
    sanitized = re.sub(r'[:\\/*?"<>|+ ]', '_', clean_id)
    sanitized = re.sub(r'_+', '_', sanitized)
    if sanitized and sanitized not in variants:
        variants.append(sanitized)
    return variants

def resolve_recipe_path(project_id: int, recipe_id: str, product_type: str = '', include_fallbacks: bool = True) -> Optional[str]:
    cache_key = (project_id, recipe_id)
    now = time.time()
    with _recipe_cache_lock:
        if cache_key in _recipe_path_cache:
            return _recipe_path_cache[cache_key]
        if include_fallbacks:
            exp = _recipe_not_found_cache.get(cache_key)
            if exp and now < exp:
                return None

    s = get_gitlab_session()
    variants = get_recipe_id_variants(recipe_id)
    if not variants:
        return None

    # Prioritize sanitized variants (without special characters like *, +) first
    sorted_variants = sorted(variants, key=lambda v: any(c in v for c in '*+ ?<>:'), reverse=False)

    candidate_paths = []
    seen_cand = set()
    pt_folder = product_type.lower().replace(' ', '_').replace('-', '_') if product_type else ''

    subdirs = []
    if pt_folder:
        prefixes = [f'yamls/{pt_folder}/KV/KV2', f'yamls/{pt_folder}/KV']
        with ThreadPoolExecutor(max_workers=2) as sub_pool:
            for res_list in sub_pool.map(lambda pfx: get_repository_tree_subfolders(project_id, pfx), prefixes):
                subdirs.extend(res_list)

    for v in sorted_variants:
        if pt_folder:
            for sub in subdirs:
                p_sub = f'yamls/{pt_folder}/KV/KV2/{sub}/{v}.yaml'
                if p_sub not in seen_cand:
                    candidate_paths.append(p_sub)
                    seen_cand.add(p_sub)
            for prefix in [f'yamls/{pt_folder}/KV/KV2', f'yamls/{pt_folder}/KV', f'yamls/{pt_folder}']:
                p1 = f'{prefix}/{v}.yaml'
                if p1 not in seen_cand:
                    candidate_paths.append(p1)
                    seen_cand.add(p1)
        p3 = f'yamls/{v}.yaml'
        if p3 not in seen_cand:
            candidate_paths.append(p3)
            seen_cand.add(p3)

    # Parallel HEAD requests with as_completed for immediate return on first match
    def check_head(cand):
        try:
            enc = cand.replace('/', '%2F')
            head_url = f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/files/{enc}'
            r = s.head(head_url, params={'ref': 'master'}, timeout=2.5)
            return cand, r.status_code
        except Exception as _head_err:
            logger.debug(f"HEAD check failed for {cand}: {_head_err}")
            return cand, 500

    if candidate_paths:
        with ThreadPoolExecutor(max_workers=min(len(candidate_paths), 16)) as pool:
            futures = {pool.submit(check_head, cand): cand for cand in candidate_paths}
            for fut in as_completed(futures):
                cand, status_code = fut.result()
                if status_code == 200:
                    with _recipe_cache_lock:
                        _recipe_path_cache[cache_key] = cand
                        _recipe_not_found_cache.pop(cache_key, None)
                        for v in variants:
                            _recipe_path_cache[(project_id, v)] = cand
                    return cand

    if not include_fallbacks:
        return None

    # 2. Run commit search & blob search in parallel for moved / historical files
    clean_id = sorted_variants[0]

    def _search_commits():
        try:
            sr_resp = s.get(
                f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/search',
                params={'scope': 'commits', 'search': clean_id},
                timeout=4.0
            )
            if sr_resp.ok and isinstance(sr_resp.json(), list):
                for sc in sr_resp.json()[:3]:
                    cid = sc.get('id', '')
                    if not cid:
                        continue
                    df_resp = s.get(
                        f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/commits/{cid}/diff',
                        timeout=3.0
                    )
                    if df_resp.ok and isinstance(df_resp.json(), list):
                        for d in df_resp.json():
                            op = d.get('old_path', '')
                            np = d.get('new_path', '')
                            for var in variants:
                                if var in op or var in np:
                                    return op if var in op else np
        except Exception as _sc_err:
            logger.debug(f"Commit search failed for {clean_id}: {_sc_err}")
        return None

    def _search_blobs():
        try:
            search_url = f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/search'
            res = s.get(search_url, params={'scope': 'blobs', 'search': clean_id}, timeout=4.0)
            if res.ok:
                data = res.json()
                if data and isinstance(data, list):
                    for item in data:
                        item_path = item.get('path', '')
                        if any(var in item_path for var in variants):
                            return item_path
                    fallback_path = data[0].get('path', '')
                    if fallback_path:
                        return fallback_path
        except Exception as _sb_err:
            logger.debug(f"Blob search failed for {clean_id}: {_sb_err}")
        return None

    with ThreadPoolExecutor(max_workers=2) as fb_pool:
        fb_futures = [fb_pool.submit(_search_commits), fb_pool.submit(_search_blobs)]
        for fut in as_completed(fb_futures):
            found_path = fut.result()
            if found_path:
                with _recipe_cache_lock:
                    _recipe_path_cache[cache_key] = found_path
                    _recipe_not_found_cache.pop(cache_key, None)
                    for v in variants:
                        _recipe_path_cache[(project_id, v)] = found_path
                return found_path

    with _recipe_cache_lock:
        _recipe_not_found_cache[cache_key] = time.time() + _RECIPE_NOT_FOUND_TTL
    return None
def json_serial_fallback(obj):
    if isinstance(obj, Decimal):
        return float(obj) if obj % 1 else int(obj)
    if isinstance(obj, (datetime, date, timedelta)):
        return str(obj)
    return str(obj)

def format_pg_array_literal(val):
    """
    Format a value into a valid PostgreSQL array literal string (e.g. '{elem1,elem2}' or '{}').
    Handles lists, tuples, sets, strings (including JSON arrays or existing PG arrays), and empty/None values.
    """
    if val is None or isinstance(val, bool):
        return '{}'
    if isinstance(val, (list, tuple, set)):
        items = []
        for x in val:
            if x is not None:
                sx = str(x).strip().strip("'\"")
                if sx and sx not in ('None', 'null', 'NULL', '-'):
                    items.append(sx)
        if not items:
            return '{}'
        return f"{{{','.join(items)}}}"
    
    s = str(val).strip()
    if not s or s in ('-', 'null', 'NULL', 'None'):
        return '{}'
    
    # Unwrap matching outer quotes if any
    while len(s) >= 2 and ((s.startswith("'") and s.endswith("'")) or (s.startswith('"') and s.endswith('"'))):
        s = s[1:-1].strip()
        
    if not s or s in ('-', 'null', 'NULL', 'None'):
        return '{}'
    
    if s.startswith('[') and s.endswith(']'):
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                return format_pg_array_literal(parsed)
        except Exception:
            pass
        inner = s[1:-1].strip()
        if not inner:
            return '{}'
        elements = [e.strip().strip("'\"") for e in inner.split(',') if e.strip().strip("'\"") and e.strip().strip("'\"") not in ('None', 'null', 'NULL', '-')]
        return f"{{{','.join(elements)}}}" if elements else '{}'
        
    if s.startswith('{') and s.endswith('}'):
        inner = s[1:-1].strip()
        if not inner:
            return '{}'
        elements = [e.strip().strip("'\"") for e in inner.split(',') if e.strip().strip("'\"") and e.strip().strip("'\"") not in ('None', 'null', 'NULL', '-')]
        return f"{{{','.join(elements)}}}" if elements else '{}'
        
    cleaned = s.strip("'\"")
    if not cleaned or cleaned in ('-', 'null', 'NULL', 'None'):
        return '{}'
    return f"{{{cleaned}}}"

def serialize_row(row, column_names=None):
    serialized = []
    for idx, value in enumerate(row):
        col_name = column_names[idx] if column_names and idx < len(column_names) else None
        if col_name in ('feed_records_id', 'records_id'):
            serialized.append(format_pg_array_literal(value))
        elif isinstance(value, Decimal):
            serialized.append(float(value) if value % 1 else int(value))
        elif isinstance(value, dict):
            serialized.append(json.dumps(value, indent=2, ensure_ascii=False, default=json_serial_fallback))
        elif isinstance(value, (list, tuple)) and value and isinstance(value[0], (dict, list)):
            serialized.append(json.dumps(value, indent=2, ensure_ascii=False, default=json_serial_fallback))
        elif isinstance(value, (datetime, date, timedelta, uuid.UUID)):
            serialized.append(str(value))
        else:
            serialized.append(value)
    return serialized

def get_auth_headers(session):
    headers = {
        'accept': 'application/json',
        'x-mui-auth-key': session.get('user_token', '')
    }
    
    # Get Cookie string from session
    if 'user_cookie_string' in session:
        headers['Cookie'] = session['user_cookie_string']
    
    return headers

def get_client_ip():
    user_ip = request.headers.get("x-forwarded-for")
    if user_ip:
        return user_ip.split(",")[0].strip()
    
    return request.remote_addr

DEFAULT_MES_USER = os.environ.get('DEFAULT_MES_USER', 'thsang')
DEFAULT_MES_PASS = os.environ.get('DEFAULT_MES_PASS', 'thsang')

def generate_ip_token(user_ip: str, issued_at: int) -> str:
    """Tạo token ký số HMAC-SHA256 theo IP người dùng và timestamp."""
    secret = app.secret_key if isinstance(app.secret_key, bytes) else str(app.secret_key).encode('utf-8')
    raw_payload = f"{user_ip}:{issued_at}".encode('utf-8')
    signature = hmac.new(secret, raw_payload, hashlib.sha256).hexdigest()[:32]
    return f"kd_{user_ip}_{issued_at}_{signature}"

def perform_mes_login(user_id=None, password=None):
    """
    Tự động cấp token nội bộ theo IP người dùng (thời hạn 1 tiếng - 3600s).
    Không còn gọi và sử dụng https://198.1.10.85:8810/api/user/login,
    không sử dụng username hay password.
    """
    try:
        user_ip = get_client_ip() or "127.0.0.1"
    except Exception:
        user_ip = "127.0.0.1"
    
    now = int(time.time())
    token = generate_ip_token(user_ip, now)
    
    session['user_id'] = f"user_{user_ip}"
    session['user_ip'] = user_ip
    session['user_token'] = token
    session['user_token_created_at'] = now
    session['user_token_expires_at'] = now + 3600  # Thời hạn 1 tiếng (3600 giây)
    session['user_cookie_string'] = ''
    return True

def fetch_mes_api_with_retry(method, url, **kwargs):
    """
    Tự động gọi API MES (198.1.10.85:8810) với cơ chế tự động làm mới Token nếu Token hết hạn (401/403).
    Không bao giờ để gián đoạn người dùng.
    """
    if 'user_token' not in session or not session.get('user_token'):
        perform_mes_login()
    
    kwargs['verify'] = False
    if 'timeout' not in kwargs:
        kwargs['timeout'] = 12

    try:
        kwargs['headers'] = kwargs.get('headers') or get_auth_headers(session)
        if method.upper() == 'GET':
            resp = requests.get(url, **kwargs)
        else:
            resp = requests.post(url, **kwargs)
            
        # Nếu token hết hạn (401 hoặc 403) -> Tự động re-login và retry ngay lập tức
        if resp.status_code in [401, 403]:
            logger.info("MES Token expired (401/403). Silently re-authenticating with MES...")
            if perform_mes_login():
                kwargs['headers'] = get_auth_headers(session)
                if method.upper() == 'GET':
                    resp = requests.get(url, **kwargs)
                else:
                    resp = requests.post(url, **kwargs)
        return resp
    except Exception as e:
        logger.error(f"fetch_mes_api_with_retry error: {e}")
        raise e


# --- Core Application Constants & Helpers ---
APP_VERSION = "2.4.98"
_SERVER_BOOT_TIME = int(time.time())

def get_asset_version():
    return f"{APP_VERSION}.{_SERVER_BOOT_TIME}"
VN_TZ = timezone(timedelta(hours=7))
API_LOG_FILE_PATH = r"\\198.1.10.2\Vitinh\Thu\QUAN TRONG KHONG XOA\log_kd_mes_tool.txt"

_config_cache = None
_config_date_modified = None

def convert_iso_datetime(value):
    if not value:
        return value
    try:
        val_str = str(value)
        if val_str.endswith('Z'):
            val_str = val_str[:-1] + '+00:00'
        dt = datetime.fromisoformat(val_str)
        if dt.tzinfo:
            dt = dt.astimezone(VN_TZ)
        return dt.strftime('%Y-%m-%d %H:%M:%S')
    except Exception:
        return value

def convert_timestamp(data, column_names=None, target_columns=None):
    def convert_single(value):
        if not value or not isinstance(value, (int, float)):
            return value
        ts = int(value)
        if ts > 1e18:
            ts = ts / 1e9
        elif ts > 1e15:
            ts = ts / 1e6
        elif ts > 1e12:
            ts = ts / 1e3
        dt = datetime.fromtimestamp(ts, VN_TZ)
        return dt.strftime("%Y-%m-%d %H:%M:%S")

    if column_names is None:
        return convert_single(data)

    new_result = []
    for row in data:
        row_list = list(row)
        for col in (target_columns or []):
            if col in column_names:
                idx = column_names.index(col)
                row_list[idx] = convert_single(row_list[idx])
        new_result.append(tuple(row_list))
    return new_result

def get_config_data(key):
    global _config_cache, _config_date_modified
    encoded_path = "XFwxOTguMS4xMC4yXFZpdGluaFxUaHVcUVVBTiBUUk9ORyBLSE9ORyBYT0FcY29uZmlnLmpzb24="
    config_path = base64.b64decode(encoded_path).decode("utf-8")
    
    if not os.path.exists(config_path):
        _config_cache = {}
        return []

    try:
        mtime = os.path.getmtime(config_path)
        if _config_cache is None or mtime != _config_date_modified:
            with open(config_path, "r", encoding='utf-8') as f:
                _config_cache = json.load(f)
            _config_date_modified = mtime
    except Exception:
        _config_cache = {}

    return _config_cache.get(key, []) if _config_cache else []

def _append_api_log_entry(log_line: str):
    try:
        dir_path = os.path.dirname(API_LOG_FILE_PATH)
        if dir_path and not os.path.exists(dir_path):
            os.makedirs(dir_path, exist_ok=True)
        with open(API_LOG_FILE_PATH, 'a', encoding='utf-8') as f:
            f.write(log_line + '\n')
    except Exception as e:
        print(f"[API_LOG_ERROR] Lỗi khi ghi file log: {e}", file=sys.stderr)

def write_api_log(api: str, user_ip: str, payload=None):
    try:
        now_str = datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        safe_payload = payload
        if safe_payload is None:
            safe_payload = {}
        elif isinstance(safe_payload, dict):
            if 'password' in safe_payload:
                safe_payload = dict(safe_payload)
                safe_payload['password'] = '******'

        log_obj = {
            "api": api or "",
            "user_ip": user_ip or "",
            "execution_time": now_str,
            "payload": safe_payload
        }
        log_line = json.dumps(log_obj, ensure_ascii=False, default=str)
        threading.Thread(target=_append_api_log_entry, args=(log_line,), daemon=True).start()
    except Exception as e:
        print(f"[API_LOG_ERROR] {e}", file=sys.stderr)


app = Flask(__name__)
app.secret_key = os.environ.get('FLASK_SECRET_KEY', 'kdmes-production-secret-key-salt-9810-v2-secure')
app.config['SESSION_TYPE'] = 'filesystem'
app.config['SESSION_FILE_DIR'] = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'flask_session')
app.config['SESSION_FILE_THRESHOLD'] = 2000
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=2)
Session(app)

def extract_request_payload():
    try:
        if request.is_json:
            return request.get_json(silent=True) or {}
        if request.form:
            return request.form.to_dict()
        if request.args:
            return request.args.to_dict()
        if request.data:
            try:
                return json.loads(request.data.decode('utf-8'))
            except Exception:
                return request.data.decode('utf-8', errors='ignore')
        return {}
    except Exception:
        return {}

@app.before_request
def log_api_requests():
    if request.path.startswith('/api/'):
        user_ip = session.get('user_ip')
        if user_ip:
            payload = extract_request_payload()
            write_api_log(api=request.path, user_ip=user_ip, payload=payload)

@app.after_request
def suppress_browser_auth_popup(response):
    response.headers.pop('WWW-Authenticate', None)
    response.headers.pop('www-authenticate', None)

    if request.path.startswith(('/static/vendor/', '/static/fonts/', '/static/img/', '/static/video/')):
        response.headers['Cache-Control'] = 'public, max-age=2592000, immutable'
    elif request.path.startswith('/static/'):
        response.headers['Cache-Control'] = 'public, max-age=86400'
    elif request.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    else:
        if 'Cache-Control' not in response.headers:
            response.headers['Cache-Control'] = 'no-cache, must-revalidate'
    return response

def make_unauthorized_response(message='Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.'):
    session.clear()
    response = make_response(jsonify({
        'error': True,
        'code': 'UNAUTHORIZED',
        'message': message
    }), 403)
    response.headers.pop('WWW-Authenticate', None)
    response.headers.pop('www-authenticate', None)
    return response


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        token = session.get('user_token')
        expires_at = session.get('user_token_expires_at')
        
        # Nếu chưa có token trong session (ví dụ request API khi chưa khởi tạo phiên)
        if not token or not expires_at:
            if not perform_mes_login():
                return make_unauthorized_response()
            expires_at = session.get('user_token_expires_at')
            
        # Kiểm tra token đã hết hạn 1 tiếng (3600s) chưa
        now = int(time.time())
        if now >= expires_at:
            logger.warning(f"Phiên token đã hết hạn cho IP {session.get('user_ip')} (hết hạn lúc {expires_at}, hiện tại {now})")
            return make_unauthorized_response('Phiên đăng nhập đã hết hạn (1 tiếng). Vui lòng tải lại trang.')
            
        return f(*args, **kwargs)
    return decorated_function

CBK_PRODUCT_TYPES = {
    'BEAD', 'BEAD_AND_BEAD_FILLER_PREASSEMBLY', 'BEAD_WIRE', 'BEAD_FILLER',
    'BELT_AND_EDGE_GUM_PREASSEMBLY', 'BELT_AND_EDGE_GUM_PREASSMBLY', 'CARCASS_PLY', 'CAP_PLY', 'CHAFER',
    'GASKET', 'INNER_LINER', 'KEVLAR_BEAD_RING', 'PLY', 'REFLECTIVE_TAPE',
    'SIDEWALL', 'SPLIT', 'SQUEEZE', 'STEEL_BELT', 'STEEL_WIRE', 'TREAD',
    'WRAPPING'
}

def get_gitlab_project_id(product_type: str, default_id: int = 136) -> int:
    pt = (product_type or '').strip().upper()
    if pt in ('GREEN_TIRE', 'BUILDING'):
        return 133
    elif pt in ('TIRE', 'CURING'):
        return 134
    elif pt in CBK_PRODUCT_TYPES or 'KITTING' in pt or 'PREASS' in pt:
        return 135
    return default_id

@app.errorhandler(401)
def custom_401_handler(e):
    return make_unauthorized_response()

@app.errorhandler(403)
def custom_403_handler(e):
    return make_unauthorized_response()

@app.errorhandler(DatabaseConnectionError)
def custom_db_conn_error_handler(e):
    return jsonify({
        'success': False,
        'message': f'{str(e)}',
        'result': [],
        'columns': []
    }), 500

@app.errorhandler(DatabaseQueryError)
def custom_db_query_error_handler(e):
    return jsonify({
        'success': False,
        'message': f'{str(e)}',
        'result': [],
        'columns': []
    }), 500

@app.errorhandler(DatabaseError)
def custom_db_error_handler(e):
    return jsonify({
        'success': False,
        'message': f'{str(e)}',
        'result': [],
        'columns': []
    }), 500

@app.context_processor
def inject_global_context():
    return {
        'version': APP_VERSION + '.' + str(int(time.time())),
        'app_version': APP_VERSION,
        'active_db_env': get_current_db_env()
    }

# Default language
default_language = "vi"


# ==============================================================================
# Database Environment Switcher API (KV1 / KV2 / DEV)
# ==============================================================================
@app.route('/api/system/set-db-env', methods=['POST'])
def api_set_db_env():
    """Lưu trữ môi trường DB người dùng chọn (KV1 / KV2 / DEV) vào session & cookie."""
    data = request.get_json(silent=True) or {}
    env = (data.get('env') or data.get('db_env') or 'KV2').strip().upper()
    if env not in ('KV1', 'KV2', 'DEV'):
        return jsonify({'success': False, 'message': 'Môi trường không hợp lệ (chỉ chấp nhận KV1, KV2, DEV)'}), 400
    
    session['db_env'] = env
    
    host_map = {
        'KV1': '198.1.1.92:5432',
        'KV2': '198.1.10.85:5432',
        'DEV': '198.1.10.3:5432'
    }
    db_map = {
        'KV1': 'kverp',
        'KV2': 'kverp',
        'DEV': 'kverp_dev'
    }
    
    resp = jsonify({
        'success': True,
        'env': env,
        'host': host_map.get(env),
        'database': db_map.get(env),
        'message': f'Đã chuyển sang môi trường {env} ({host_map.get(env)})'
    })
    resp.set_cookie('kdmes_db_env', env, max_age=31536000, path='/', samesite='Lax')
    return resp

@app.route('/api/system/get-db-env', methods=['GET'])
def api_get_db_env():
    """Lấy môi trường DB hiện tại của client."""
    env = get_current_db_env()
    host_map = {
        'KV1': '198.1.1.92:5432',
        'KV2': '198.1.10.85:5432',
        'DEV': '198.1.10.3:5432'
    }
    db_map = {
        'KV1': 'kverp',
        'KV2': 'kverp',
        'DEV': 'kverp_dev'
    }
    return jsonify({
        'success': True,
        'env': env,
        'host': host_map.get(env),
        'database': db_map.get(env)
    })

@app.route('/')
def index():
    return render_page_or_shell('main.html', '/main', 'Main')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        if perform_mes_login():
            return jsonify({'success': True})
        return jsonify({'success': False, 'message': 'Tự động xác thực thất bại'})
    return redirect(url_for('main'))

@app.route('/api/check-auth', methods=['GET'])
@login_required
def check_auth():
    return jsonify({'success': True})

#========= PAGE ROUTES =========#
def render_page_or_shell(template_name, page_path, page_title="KDMES TOOL"):
    now = int(time.time())
    if 'user_token' not in session or now >= session.get('user_token_expires_at', 0):
        perform_mes_login()
    is_frame = request.args.get('frame') == '1'
    current_version = get_asset_version()
    user_id = session.get('user_id', DEFAULT_MES_USER)
    user_ip = session.get('user_ip', get_client_ip() or '127.0.0.1')
    if not is_frame:
        return render_template('spa_shell.html',
                               initial_path=page_path,
                               page_title=page_title,
                               user_id=user_id,
                               user_ip=user_ip,
                               version=current_version,
                               app_version=APP_VERSION)
    return render_template(template_name,
                           is_frame=True,
                           user_id=user_id,
                           user_ip=user_ip,
                           version=current_version,
                           app_version=APP_VERSION)

@app.route('/main')
def main():
    return render_page_or_shell('main.html', '/main', 'Main')

@app.route('/input-data-validation')
def input_data_validation():
    return render_page_or_shell('input_data_validation.html', '/input-data-validation', 'Kiểm tra cấp liệu')

@app.route('/scan-barcode-history')
def scan_barcode_history():
    return render_page_or_shell('scan_barcode_history.html', '/scan-barcode-history', 'Lịch sử quét tem theo Máy')

@app.route('/print-barcode-history')
def print_barcode_history():
    return render_page_or_shell('print_barcode_history.html', '/print-barcode-history', 'Lịch sử in tem theo Máy')

@app.route('/reprint')
def reprint():
    return render_page_or_shell('reprint.html', '/reprint', 'Truy vấn in bù')

@app.route('/reprint-label')
def reprint_label():
    '''Trang In lại tem (Standalone & Embed-friendly, không có sidebar, mặc định Light Mode).'''
    current_version = get_asset_version()
    url_username = (request.args.get('username') or '').strip()
    if url_username:
        session['username'] = url_username
    username = url_username or session.get('username') or ''
    user_id = session.get('user_id', DEFAULT_MES_USER)
    user_ip = session.get('user_ip', get_client_ip() or '127.0.0.1')

    # Định tuyến môi trường tự động: URL Query (?env=) > Header > Referer (8011) > Cookie > Mặc định KV2
    active_env = get_current_db_env()
    if active_env not in ('KV1', 'KV2'):
        active_env = 'KV2'

    referer = request.referrer or request.headers.get('Referer') or ''
    is_portal_embed = ('198.1.1.106' in referer) or ('198.1.9.245:8011' in referer) or (':8011' in referer)
    portal_arg = (request.args.get('log_target') or request.args.get('portal') or '').strip()
    if portal_arg == 'kv1_106' or '198.1.1.106' in portal_arg or '198.1.1.106' in referer or (is_portal_embed and active_env == 'KV1'):
        log_target = 'kv1_106'
    else:
        log_target = 'erp_1033'

    cups_host = "198.1.1.92" if active_env == 'KV1' else "198.1.10.85"
    cups_server = f"https://{cups_host}:631/printers/"

    resp = make_response(render_template('reprint_label.html',
                           is_frame=True,
                           username=username,
                           user_id=user_id,
                           user_ip=user_ip,
                           version=current_version,
                           app_version=APP_VERSION,
                           active_db_env=active_env,
                           cups_host=cups_host,
                           cups_server=cups_server,
                           is_portal_embed=is_portal_embed,
                           log_target=log_target))
    resp.set_cookie('kdmes_db_env', active_env, max_age=86400*30, path='/')
    resp.set_cookie('kdmes_reprint_log_target', log_target, max_age=86400*30, path='/')
    return resp

@app.route('/material-transfer')
def material_transfer():
    return render_page_or_shell('material_transfer.html', '/material-transfer', 'Tem vận chuyển')

@app.route('/check-qc-data')
def check_qc_data():
    return render_page_or_shell('check_qc_data.html', '/check-qc-data', 'Check QC Data')

@app.route('/substitutions')
def substitutions():
    return render_page_or_shell('substitutions.html', '/substitutions', 'NVL thay thế')

@app.route('/check-mesync')
def check_mesync():
    return render_page_or_shell('check_mesync.html', '/check-mesync', 'Check Mesync')

@app.route('/station-configuration')
def station_configuration():
    return render_page_or_shell('station_configuration.html', '/station-configuration', 'Thiết lập máy')

@app.route('/technical-specifications')
def technical_specifications():
    return render_page_or_shell('technical_specifications.html', '/technical-specifications', 'Thông số kỹ thuật')

@app.route('/gitlab-deleted-files')
def gitlab_deleted_files():
    return render_page_or_shell('gitlab_deleted_files.html', '/gitlab-deleted-files', 'Gitlab Deleted Files')

@app.route('/postgres-deleted-data')
def postgres_deleted_data():
    return render_page_or_shell('postgres_deleted_data.html', '/postgres-deleted-data', 'Postgres Deleted Data')

@app.route('/bypass')
def bypass():
    return render_page_or_shell('bypass.html', '/bypass', 'Bypass')

@app.route('/manual-data-insertion')
def manual_data_insertion():
    if request.args.get('frame') == '1':
        return redirect(url_for('main', frame='1'))
    return redirect(url_for('main'))

@app.route('/printer-setup')
def printer_setup():
    return render_page_or_shell('printer_setup.html', '/printer-setup', 'Printer Setup')

@app.route('/reprint-label-log')
def reprint_label_log():
    return render_page_or_shell('reprint_label_log.html', '/reprint-label-log', 'Reprint Label Log')

@app.route('/site-reset-recovery')
def site_reset_recovery():
    return render_page_or_shell('site_reset_recovery.html', '/site-reset-recovery', 'Site Reset Recovery')

@app.route('/create-kd-account')
def create_kd_account():
    return render_page_or_shell('create_kd_account.html', '/create-kd-account', 'Tạo Tài Khoản')

@app.route('/check-kd-account')
def check_kd_account():
    return render_page_or_shell('check_kd_account.html', '/check-kd-account', 'Kiểm Tra Tài Khoản')

#========= API =========#
def format_to_utc7_str(time_val) -> str:
    if not time_val or time_val == '-':
        return '-'
    try:
        s = str(time_val).strip()
        if 'T' in s or '+' in s or s.endswith('Z'):
            dt = datetime.fromisoformat(s.replace('Z', '+00:00'))
            utc7_tz = timezone(timedelta(hours=7))
            return dt.astimezone(utc7_tz).strftime('%Y-%m-%d %H:%M:%S')
        if '.' in s:
            return s.split('.')[0]
        return s
    except Exception:
        return str(time_val)


def format_postgres_timestamp(time_val) -> str:
    if not time_val or time_val == '-':
        return '-'
    try:
        s = str(time_val).strip()
        if 'T' in s:
            s = s.replace('T', ' ')
        if '.' in s:
            s = s.split('.')[0]
        elif '+' in s:
            s = s.split('+')[0].strip()
        elif s.endswith('Z'):
            s = s[:-1].strip()
        return s
    except Exception:
        return str(time_val)


@app.route('/api/gitlab/webhook', methods=['POST'])
def gitlab_webhook():
    try:
        data = request.get_json(force=True, silent=True) or {}
        project = data.get('project') or {}
        project_name = project.get('name') or project.get('path_with_namespace') or 'unknown'
        
        commits = data.get('commits', [])
        deleted_records = []
        now_utc7 = datetime.now(timezone(timedelta(hours=7))).strftime('%Y-%m-%d %H:%M:%S')
        
        for commit in commits:
            removed_files = commit.get('removed', [])
            if not removed_files:
                continue
            
            author = commit.get('author') or {}
            author_name = author.get('name') or data.get('user_name') or 'unknown'
            author_email = author.get('email') or data.get('user_email') or ''
            commit_id = commit.get('id', '')
            commit_message = (commit.get('message') or '').strip()
            commit_url = commit.get('url') or ''
            raw_ts = commit.get('timestamp')
            timestamp = format_to_utc7_str(raw_ts) if raw_ts else now_utc7
            
            for f in removed_files:
                if f.lower().endswith(('.yaml', '.yml')):
                    record = {
                        'project': project_name,
                        'file': f,
                        'author': author_name,
                        'email': author_email,
                        'time': timestamp,
                        'commit_id': commit_id[:10] if commit_id else '',
                        'commit_message': commit_message,
                        'commit_url': commit_url,
                        'raw_commit_id': commit_id
                    }
                    deleted_records.append(record)
                    
        if deleted_records:
            log_path = get_yaml_deleted_log_path()
            try:
                with open(log_path, 'a', encoding='utf-8') as lf:
                    for rec in deleted_records:
                        lf.write(json.dumps(rec, ensure_ascii=False) + '\n')
            except Exception:
                local_path = LOG_YAML_DELETED_LOCAL_PATH
                if log_path != local_path:
                    try:
                        with open(local_path, 'a', encoding='utf-8') as lf:
                            for rec in deleted_records:
                                lf.write(json.dumps(rec, ensure_ascii=False) + '\n')
                    except Exception:
                        pass
                
        return jsonify({'status': 'ok', 'logged_count': len(deleted_records)})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@app.route('/api/gitlab/get-deleted-files-log', methods=['POST', 'GET'])
@login_required
def get_deleted_files_log():
    columns = [
        'Project',
        'File Name',
        'deleted_by',
        'Email',
        'Thời gian',
        'File Path',
        'Commit URL',
        'Commit Message'
    ]
    
    found_lines = []
    log_paths = [LOG_YAML_DELETED_NETWORK_PATH, LOG_YAML_DELETED_LOCAL_PATH]
    
    for lp in log_paths:
        if os.path.exists(lp):
            try:
                with open(lp, 'r', encoding='utf-8') as lf:
                    for line in lf:
                        line = line.strip()
                        if line:
                            found_lines.append(line)
                if found_lines:
                    break
            except Exception:
                continue
                
    records = []
    seen = set()
    for line in found_lines:
        try:
            item = json.loads(line)
            key = (item.get('project'), item.get('file'), item.get('raw_commit_id') or item.get('commit_id'))
            if key not in seen:
                seen.add(key)
                full_path = item.get('file', '-')
                file_name = full_path.replace('\\', '/').split('/')[-1] if (full_path and full_path != '-') else '-'
                records.append([
                    item.get('project', '-'),
                    file_name,
                    item.get('author', '-'),
                    item.get('email', '-'),
                    format_to_utc7_str(item.get('time', '-')),
                    full_path,
                    item.get('commit_url', '-'),
                    item.get('commit_message', '-')
                ])
        except Exception:
            continue
            
    records.reverse()
    
    return jsonify({
        'result': records,
        'columns': columns
    })


from pg_log_shipper import run_log_shipper_stream

# Khoi chay luong thu thap log xoa tap trung tu PostgreSQL 198.1.10.85
threading.Thread(target=run_log_shipper_stream, daemon=True, name="PgLogShipper").start()


@app.route('/api/postgres/get-deleted-records-log', methods=['POST', 'GET'])
@login_required
def get_postgres_deleted_records_log():
    columns = [
        'Table',
        'Time',
        'client_ip',
        'Database',
        'Data'
    ]
    
    dirs_to_check = [POSTGRES_AUDIT_LOG_NETWORK_DIR, POSTGRES_AUDIT_LOG_LOCAL_DIR]
    found_files = []
    
    for d in dirs_to_check:
        if os.path.exists(d):
            try:
                pattern = os.path.join(d, "deleted_records_*.jsonl")
                matched = glob.glob(pattern)
                if matched:
                    found_files = sorted(matched, reverse=True)
                    break
            except Exception:
                continue
                
    records = []
    seen = set()
    
    for fpath in found_files:
        try:
            with open(fpath, 'r', encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        item = json.loads(line)
                        raw_ts = item.get('timestamp', '-')
                        ts = format_postgres_timestamp(raw_ts)
                        schema = item.get('schema', '-')
                        table = item.get('table', '-')
                        client_ip = item.get('client_ip') or item.get('ip') or '-'
                        record_oid = item.get('record_oid') or ''
                        data = item.get('data') or {}
                        
                        if isinstance(data, str):
                            try:
                                data = json.loads(data)
                            except Exception:
                                pass

                        if isinstance(data, dict):
                            if 'feed_records_id' in data:
                                data['feed_records_id'] = format_pg_array_literal(data['feed_records_id'])
                            if 'records_id' in data:
                                data['records_id'] = format_pg_array_literal(data['records_id'])
                        
                        raw_ts_str = str(raw_ts)[:19]
                        unique_key = (raw_ts_str, schema, table, client_ip, record_oid, str(data))
                        if unique_key in seen:
                            continue
                        seen.add(unique_key)
                        
                        if isinstance(data, (dict, list)):
                            data_str = json.dumps(data, ensure_ascii=False)
                        else:
                            data_str = str(data)
                            
                        records.append([
                            table,
                            ts,
                            client_ip,
                            schema,
                            data_str
                        ])
                    except Exception:
                        continue
        except Exception:
            continue
            
    records.sort(key=lambda x: str(x[1]), reverse=True)
    
    return jsonify({
        'result': records,
        'columns': columns
    })


@app.route('/api/postgres/audit-slot-status', methods=['GET', 'POST'])
@login_required
def get_postgres_audit_slot_status():
    try:
        from pg_log_shipper import shipper_status
        has_network_dir = os.path.exists(POSTGRES_AUDIT_LOG_NETWORK_DIR)
        return jsonify({
            'status': 'ok',
            'active': bool(shipper_status.get('connected') or has_network_dir),
            'connected': bool(shipper_status.get('connected')),
            'mode': 'native_stream',
            'last_captured': shipper_status.get('last_captured'),
            'total_captured': shipper_status.get('total_captured', 0),
            'storage': 'network_share' if has_network_dir else 'local'
        })
    except Exception as e:
        return jsonify({
            'status': 'error',
            'message': str(e)
        }), 500



_pg_table_columns_cache = {}
_pg_table_columns_lock = threading.Lock()

def get_pg_table_columns_meta(schema_name, table_name):
    key = (schema_name, table_name)
    with _pg_table_columns_lock:
        if key in _pg_table_columns_cache:
            return _pg_table_columns_cache[key]
    
    cols = []
    try:
        rows, _ = execute_pg_select_query("""
            SELECT column_name, data_type, udt_name 
            FROM information_schema.columns 
            WHERE table_schema = %s AND table_name = %s 
            ORDER BY ordinal_position
        """, (schema_name, table_name))
        cols = [{'name': r[0], 'type': r[1], 'udt': r[2]} for r in rows]
    except Exception as e:
        print(f"Error fetching table columns for {schema_name}.{table_name}: {e}")
            
    with _pg_table_columns_lock:
        _pg_table_columns_cache[key] = cols
    return cols

def format_pg_sql_literal(val, col_meta=None):
    if col_meta:
        col_name = col_meta.get('name', '')
        col_type = col_meta.get('type', '')
        col_udt = str(col_meta.get('udt', ''))
        is_array_col = (col_name in ('feed_records_id', 'records_id')) or (col_type == 'ARRAY') or col_udt.startswith('_')
    else:
        is_array_col = False

    if is_array_col:
        arr_lit = format_pg_array_literal(val)
        escaped = arr_lit.replace("'", "''")
        return f"'{escaped}'"

    if val is None:
        return 'NULL'
    if isinstance(val, bool):
        return 'TRUE' if val else 'FALSE'
    if isinstance(val, (int, float, Decimal)):
        return str(val)
    if isinstance(val, (dict, list)):
        j_str = json.dumps(val, ensure_ascii=False).replace("'", "''")
        return f"'{j_str}'"
    s = str(val).strip()
    if s == '' and col_meta and col_meta.get('type') in ['integer', 'bigint', 'smallint', 'numeric', 'uuid', 'date', 'timestamp without time zone', 'timestamp with time zone']:
        return 'NULL'
    escaped = s.replace("'", "''")
    return f"'{escaped}'"

@app.route('/api/postgres/generate-insert-query', methods=['POST'])
@login_required
def generate_postgres_insert_query():
    try:
        payload = request.get_json(force=True, silent=True) or {}
        rows = payload.get('rows') or []
        if not rows:
            return jsonify({'success': False, 'message': 'Không có dữ liệu để tạo câu lệnh Insert.'}), 400
        
        grouped = {}
        valid_count = 0
        for r in rows:
            if isinstance(r, dict):
                table = r.get('table') or 'material_resource'
                schema = r.get('schema') or r.get('database') or 'kvmes'
                data = r.get('data')
            elif isinstance(r, (list, tuple)):
                if len(r) >= 5:
                    table = r[0]
                    schema = r[3]
                    data = r[4]
                elif len(r) >= 4:
                    table = r[0]
                    schema = r[2]
                    data = r[3]
                else:
                    continue
            else:
                continue
            
            if isinstance(data, str):
                try:
                    data = json.loads(data)
                except Exception:
                    continue
            if not isinstance(data, dict):
                continue
            
            if 'feed_records_id' in data:
                data['feed_records_id'] = format_pg_array_literal(data['feed_records_id'])
            if 'records_id' in data:
                data['records_id'] = format_pg_array_literal(data['records_id'])
            
            k = (schema, table)
            if k not in grouped:
                grouped[k] = []
            grouped[k].append(data)
            valid_count += 1
            
        if not grouped:
            return jsonify({'success': False, 'message': 'Không tìm thấy dữ liệu hợp lệ dạng JSON để tạo câu lệnh Insert.'}), 400
            
        header_comment = [
            "-- ====================================================================",
            "-- KDMES POSTGRESQL INSERT QUERY RECOVERY SCRIPT",
            f"-- Thoi gian xuat: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"-- Tong so bang: {len(grouped)}, Tong so ban ghi: {valid_count}",
            "-- ====================================================================\n"
        ]
        
        statements = []
        for (schema, table), data_list in grouped.items():
            cols_meta = get_pg_table_columns_meta(schema, table)
            if cols_meta:
                active_cols = [c for c in cols_meta if any(c['name'] in d for d in data_list)]
            else:
                all_keys = []
                for d in data_list:
                    for k in d.keys():
                        if k not in all_keys:
                            all_keys.append(k)
                active_cols = [
                    {'name': k, 'type': 'ARRAY' if k in ('feed_records_id', 'records_id') else 'text', 'udt': '_text' if k in ('feed_records_id', 'records_id') else 'text'}
                    for k in all_keys
                ]
                
            col_names = [c['name'] for c in active_cols]
            col_names_str = ', '.join(col_names)
            
            val_rows = []
            for d in data_list:
                row_vals = [format_pg_sql_literal(d.get(c['name']), c) for c in active_cols]
                val_rows.append(f"  ({', '.join(row_vals)})")
                
            stmt_header = f"-- Bang: {schema}.{table} ({len(data_list)} ban ghi)"
            stmt = f"{stmt_header}\nINSERT INTO {schema}.{table} ({col_names_str})\nVALUES\n" + ",\n".join(val_rows) + ";"
            statements.append(stmt)
            
        full_content = "\n".join(header_comment) + "\n\n".join(statements) + "\n"
        filename = f"postgres_insert_queries_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
        
        return jsonify({
            'success': True,
            'filename': filename,
            'content': full_content,
            'count': valid_count
        })
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


def parse_label_datetime_range(s, window_sec=2):
    if not s:
        return None
    s = str(s).strip()
    try:
        # 1. YYYY-MM-DD HH:MM:SS or YYYY-MM-DDTHH:MM:SS or YYYY-MM-DDHH:MM:SS (hỗ trợ cả dấu cách/không dấu giữa phút và giây)
        m = re.search(r'(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:\s+|T|(?=\d{2}:))(\d{1,2}):(\d{1,2})[:\s]*(\d{1,2})', s)
        if not m:
            m = re.search(r'(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\s*(\d{1,2}):(\d{1,2})[:\s]*(\d{1,2})', s)
        if m:
            y, mo, d, h, mi, sec = map(int, m.groups())
            dt = datetime(y, mo, d, h, mi, sec, tzinfo=VN_TZ)
            ts_ns = int(dt.timestamp() * 1_000_000_000)
            return (ts_ns - window_sec * 1_000_000_000, ts_ns + (window_sec + 1) * 1_000_000_000)

        # 1b. YYYY-MM-DD HH:MM (không có giây)
        m2 = re.search(r'(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:\s+|T)(\d{1,2}):(\d{1,2})', s)
        if m2:
            y, mo, d, h, mi = map(int, m2.groups())
            dt = datetime(y, mo, d, h, mi, 0, tzinfo=VN_TZ)
            ts_ns = int(dt.timestamp() * 1_000_000_000)
            return (ts_ns - 60 * 1_000_000_000, ts_ns + 60 * 1_000_000_000)

        # 2. Compact 14-digit: 20261015201929
        m = re.search(r'(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})', s)
        if m:
            y, mo, d, h, mi, sec = map(int, m.groups())
            dt = datetime(y, mo, d, h, mi, sec, tzinfo=VN_TZ)
            ts_ns = int(dt.timestamp() * 1_000_000_000)
            return (ts_ns - window_sec * 1_000_000_000, ts_ns + (window_sec + 1) * 1_000_000_000)

        # 3. DD-MM-YYYY HH:MM:SS
        m = re.search(r'(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})\s*(\d{1,2}):(\d{1,2})[:\s]*(\d{1,2})', s)
        if m:
            d, mo, y, h, mi, sec = map(int, m.groups())
            dt = datetime(y, mo, d, h, mi, sec, tzinfo=VN_TZ)
            ts_ns = int(dt.timestamp() * 1_000_000_000)
            return (ts_ns - window_sec * 1_000_000_000, ts_ns + (window_sec + 1) * 1_000_000_000)

        # 4. Date-only: YYYY-MM-DD
        m = re.search(r'(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})', s)
        if m:
            y, mo, d = map(int, m.groups())
            dt_start = datetime(y, mo, d, 0, 0, 0, tzinfo=VN_TZ)
            dt_end = datetime(y, mo, d, 23, 59, 59, 999999, tzinfo=VN_TZ)
            return (int(dt_start.timestamp() * 1_000_000_000), int(dt_end.timestamp() * 1_000_000_000))

        # 5. Date-only: DD-MM-YYYY
        m = re.search(r'(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})', s)
        if m:
            d, mo, y = map(int, m.groups())
            dt_start = datetime(y, mo, d, 0, 0, 0, tzinfo=VN_TZ)
            dt_end = datetime(y, mo, d, 23, 59, 59, 999999, tzinfo=VN_TZ)
            return (int(dt_start.timestamp() * 1_000_000_000), int(dt_end.timestamp() * 1_000_000_000))
    except Exception:
        pass
    return None

def parse_label_datetime(s):
    """Hàm alias tương thích ngược nếu cần lấy timestamp tính theo giây."""
    r = parse_label_datetime_range(s)
    if r:
        return int((r[0] + r[1]) // (2 * 1_000_000_000))
    return None


def get_product_id_search_variants(pid):
    """
    Tạo các biến thể tìm kiếm cho product_id để khắc phục trường hợp OCR nhận diện sai
    ký tự đặc biệt (*, +, -, _) thành dấu nháy đơn, nháy kép, khoảng trắng hoặc bỏ sót dấu.
    """
    if not pid:
        return []
    clean = re.sub(r'\s+', '', str(pid).strip())
    variants = []
    def add_var(v):
        if v and v not in variants:
            variants.append(v)

    add_var(clean)
    # 1. Thay thế bất kỳ ký tự phi chữ số nào bằng '%' (e.g. "BH1'5X..." -> "BH1%5X...")
    fuzzy = re.sub(r'[^A-Za-z0-9]+', '%', clean).strip('%')
    if fuzzy:
        add_var(fuzzy)

    # 2. Nếu là chuỗi chữ số liền nhau (length >= 6) nhưng OCR làm mất dấu phân tách (như BH15X169226214A05)
    # Thử chèn wildcard '%' vào sau ký tự thứ 3 hoặc 4 (vị trí thường có dấu * hoặc + trong mã bán thành phẩm MES)
    if re.match(r'^[A-Za-z0-9]+$', clean) and len(clean) >= 6:
        add_var(clean[:3] + '%' + clean[3:])
        add_var(clean[:4] + '%' + clean[4:])

    return variants


_MATERIAL_RESOURCE_COLS = """
    id,
    COALESCE(NULLIF(info->>'recipe_id', ''), NULLIF(info->'production_info'->>'recipe_id', ''), '') AS recipe_id,
    product_id,
    quantity,
    initial_quantity,
    product_type,
    status,
    expiry_time,
    created_at,
    created_by,
    updated_at,
    updated_by,
    standing_time,
    feed_records_id,
    info,
    oid,
    reprint_reason,
    collected,
    erp_tire_barcode_synced
"""
_MATERIAL_RESOURCE_SELECT = f"SELECT {_MATERIAL_RESOURCE_COLS} FROM kvmes.material_resource"


def query_material_resource_by_label_fields(label_data, query_fn=None):
    if query_fn is None:
        query_fn = execute_pg_select_query
    """
    Truy vấn bảng kvmes.material_resource theo các thuộc tính trích xuất từ nhãn tem:
    - barcode (id trực tiếp hoặc biến thể OCR)
    - station (info->'production_info'->>'station')
    - product_id (product_id, hỗ trợ wildcard ký tự phân tách và biến thể OCR)
    - lot_number (info->>'lot_number')
    - quantity (quantity)
    - production_time (created_at fast-path)
    - expiry_time (expiry_time fast-path)
    """
    if not label_data:
        return [], []

    station = (label_data.get('station') or '').strip()
    product_id = (label_data.get('product_id') or '').strip()
    lot_number = (label_data.get('lot_number') or '').strip()
    qty_raw = label_data.get('quantity')
    prod_time_str = (label_data.get('production_time') or '').strip()
    exp_time_str = (label_data.get('expiry_time') or '').strip()
    barcode = (label_data.get('barcode') or '').strip()

    base_cols = _MATERIAL_RESOURCE_COLS

    # 1. Ưu tiên 0: Tra cứu trực tiếp theo mã barcode nhận diện được trên tem
    if barcode and len(barcode) >= 8:
        clean_bc = re.sub(r'[^A-Za-z0-9]', '', barcode).upper()
        q_bc = f"""
            SELECT {base_cols}
            FROM kvmes.material_resource
            WHERE id ILIKE %s
            ORDER BY created_at DESC
            LIMIT 10;
        """
        res_bc, col_bc = query_fn(q_bc, (f"%{clean_bc}%",))
        if res_bc:
            return res_bc, col_bc
        for cand in get_ocr_barcode_variants(clean_bc):
            res_cand, col_cand = query_fn(q_bc, (f"%{cand}%",))
            if res_cand:
                return res_cand, col_cand

    where_clauses = ['1=1']
    params = []

    if station:
        clean_st = re.sub(r'[^A-Za-z0-9\-_]', '', station)
        clean_st = re.sub(r'CARCA8SPLY', 'CARCASSPLY', clean_st, flags=re.I)
        clean_st = re.sub(r'CARCA8S', 'CARCASS', clean_st, flags=re.I)
        clean_st = re.sub(r'8TEEL', 'STEEL', clean_st, flags=re.I)
        clean_st = re.sub(r'8ELT', 'BELT', clean_st, flags=re.I)
        where_clauses.append('''REPLACE(REPLACE(COALESCE(info->'production_info'->>'station', ''), ' ', ''), '_', '-') ILIKE %s''')
        params.append(f'%{clean_st}%')

    pid_variants = get_product_id_search_variants(product_id) if product_id else []
    if pid_variants:
        pid_clauses = " OR ".join(["product_id ILIKE %s" for _ in pid_variants])
        where_clauses.append(f"({pid_clauses})")
        params.extend([f"%{v}%" for v in pid_variants])

    if lot_number:
        clean_lot = re.sub(r'\s+', '', lot_number)
        where_clauses.append('''REPLACE(COALESCE(info->>'lot_number', ''), ' ', '') ILIKE %s''')
        params.append(f'%{clean_lot}%')

    qty_val = None
    if qty_raw is not None and str(qty_raw).strip():
        m_q = re.search(r'(\d+(?:\.\d+)?)', str(qty_raw))
        if m_q:
            qty_val = float(m_q.group(1))
            where_clauses.append('quantity = %s')
            params.append(qty_val)

    prod_range = parse_label_datetime_range(prod_time_str, window_sec=3)
    exp_range = parse_label_datetime_range(exp_time_str, window_sec=3)

    # 2. Fast-path ưu tiên: Khớp cả created_at VÀ expiry_time (chính xác đến từng giây)
    if prod_range and exp_range:
        p_start, p_end = prod_range
        e_start, e_end = exp_range
        fast_where = list(where_clauses) + [
            'created_at BETWEEN %s AND %s',
            'expiry_time BETWEEN %s AND %s'
        ]
        fast_params = list(params) + [p_start, p_end, e_start, e_end]
        q_both = f"""
            SELECT {base_cols}
            FROM kvmes.material_resource
            WHERE {' AND '.join(fast_where)}
            ORDER BY created_at DESC
            LIMIT 100;
        """
        try:
            res_both, col_both = query_fn(q_both, tuple(fast_params))
            if res_both:
                return res_both, col_both
        except Exception as _fe:
            logger.warning(f"Fast path (prod + exp) label query failed: {_fe}")

    # 3. Fast-path theo created_at (Ngày sản xuất)
    # Vì created_at chính xác đến từng giây ở xưởng MES là định danh độc nhất,
    # kết hợp cùng product_id (hoặc lot_number hoặc station)
    if prod_range:
        p_start, p_end = prod_range

        # 3.1: created_at + toàn bộ điều kiện lọc
        fast_where = list(where_clauses) + ['created_at BETWEEN %s AND %s']
        fast_params = list(params) + [p_start, p_end]
        q_prod = f"""
            SELECT {base_cols}
            FROM kvmes.material_resource
            WHERE {' AND '.join(fast_where)}
            ORDER BY created_at DESC
            LIMIT 100;
        """
        try:
            res_prod, col_prod = query_fn(q_prod, tuple(fast_params))
            if res_prod:
                return res_prod, col_prod
        except Exception as _fe:
            logger.warning(f"Fast path prod query failed: {_fe}")

        # 3.2: Nới lỏng: created_at + product_id variants
        if pid_variants:
            pid_sql = " OR ".join(["product_id ILIKE %s" for _ in pid_variants])
            q_pid = f"""
                SELECT {base_cols}
                FROM kvmes.material_resource
                WHERE created_at BETWEEN %s AND %s AND ({pid_sql})
                ORDER BY created_at DESC
                LIMIT 10;
            """
            params_pid = [p_start, p_end] + [f"%{v}%" for v in pid_variants]
            try:
                res_pid, col_pid = query_fn(q_pid, tuple(params_pid))
                if res_pid:
                    return res_pid, col_pid
            except Exception:
                pass

        # 3.3: Nới lỏng: created_at + lot_number
        if lot_number:
            clean_lot = re.sub(r'\s+', '', lot_number)
            q_lot = f"""
                SELECT {base_cols}
                FROM kvmes.material_resource
                WHERE created_at BETWEEN %s AND %s 
                  AND REPLACE(COALESCE(info->>'lot_number', ''), ' ', '') ILIKE %s
                ORDER BY created_at DESC
                LIMIT 10;
            """
            try:
                res_lot, col_lot = query_fn(q_lot, (p_start, p_end, f"%{clean_lot}%"))
                if res_lot:
                    return res_lot, col_lot
            except Exception:
                pass

        # 3.4: Nới lỏng: created_at + station
        if station:
            clean_st = re.sub(r'[^A-Za-z0-9\-_]', '', station)
            q_st = f"""
                SELECT {base_cols}
                FROM kvmes.material_resource
                WHERE created_at BETWEEN %s AND %s 
                  AND REPLACE(REPLACE(COALESCE(info->'production_info'->>'station', ''), ' ', ''), '_', '-') ILIKE %s
                ORDER BY created_at DESC
                LIMIT 10;
            """
            try:
                res_st, col_st = query_fn(q_st, (p_start, p_end, f"%{clean_st}%"))
                if res_st:
                    return res_st, col_st
            except Exception:
                pass

    # 4. Fast-path theo expiry_time (Ngày hết hạn)
    if exp_range:
        e_start, e_end = exp_range
        fast_where = list(where_clauses) + ['expiry_time BETWEEN %s AND %s']
        fast_params = list(params) + [e_start, e_end]
        q_exp = f"""
            SELECT {base_cols}
            FROM kvmes.material_resource
            WHERE {' AND '.join(fast_where)}
            ORDER BY created_at DESC
            LIMIT 100;
        """
        try:
            res_exp, col_exp = query_fn(q_exp, tuple(fast_params))
            if res_exp:
                return res_exp, col_exp
        except Exception as _fe:
            logger.warning(f"Fast path exp query failed: {_fe}")

    # 5. Khớp theo product_id variants + lot_number (khi không có timestamp hoặc timestamp bị lệch)
    if pid_variants and lot_number:
        clean_lot = re.sub(r'\s+', '', lot_number)
        pid_sql = " OR ".join(["product_id ILIKE %s" for _ in pid_variants])
        q_pid_lot = f"""
            SELECT {base_cols}
            FROM kvmes.material_resource
            WHERE ({pid_sql}) AND REPLACE(COALESCE(info->>'lot_number', ''), ' ', '') ILIKE %s
            ORDER BY created_at DESC
            LIMIT 10;
        """
        params_pid_lot = [f"%{v}%" for v in pid_variants] + [f"%{clean_lot}%"]
        try:
            res_pl, col_pl = query_fn(q_pid_lot, tuple(params_pid_lot))
            if res_pl:
                return res_pl, col_pl
        except Exception:
            pass

    # 6. Fallback tiêu chuẩn nếu không có mốc thời gian hoặc cần nới lỏng
    query = f"""
        SELECT {base_cols}
        FROM kvmes.material_resource
        WHERE {' AND '.join(where_clauses)}
        ORDER BY created_at DESC
        LIMIT 100;
    """
    res_gen, col_gen = query_fn(query, tuple(params))
    if res_gen:
        return res_gen, col_gen

    # 7. Fallback cuối cùng bằng chuỗi con mã vạch nhận diện được từ ảnh
    if barcode and len(barcode) >= 6:
        tail = barcode[-6:]
        q_tail = f"""
            SELECT {base_cols}
            FROM kvmes.material_resource
            WHERE id ILIKE %s
            ORDER BY created_at DESC
            LIMIT 10;
        """
        res_tail, col_tail = query_fn(q_tail, (f"%{tail}%",))
        if res_tail:
            return res_tail, col_tail

    return [], []


def get_ocr_barcode_variants(kw):
    """Tạo các biến thể thay thế ký tự thường bị nhầm lẫn trong OCR (O<->0, I<->1, S<->5)."""
    if not kw or len(kw) < 8:
        return []
    variants = []
    # 1. Thay thế toàn bộ 'O' <-> '0'
    if 'O' in kw: variants.append(kw.replace('O', '0'))
    if '0' in kw: variants.append(kw.replace('0', 'O'))

    # 2. Thay thế từng vị trí đơn lẻ
    for i, ch in enumerate(kw):
        if ch == 'O': variants.append(kw[:i] + '0' + kw[i+1:])
        elif ch == '0': variants.append(kw[:i] + 'O' + kw[i+1:])
        elif ch == 'I': variants.append(kw[:i] + '1' + kw[i+1:])
        elif ch == '1': variants.append(kw[:i] + 'I' + kw[i+1:])
        elif ch == 'S': variants.append(kw[:i] + '5' + kw[i+1:])
        elif ch == '5': variants.append(kw[:i] + 'S' + kw[i+1:])
    return list(dict.fromkeys(variants))


# Sử dụng _MATERIAL_RESOURCE_SELECT định nghĩa ở trên cho /api/barcodes (gồm recipe_id)

def _format_material_resource_rows(result, column_names):
    """Chuẩn hóa timestamp, mảng Postgres và serialize danh sách hàng material_resource."""
    if not result:
        return []
    convert_columns = ["expiry_time", "updated_at", "created_at", "standing_time"]
    result = convert_timestamp(result, column_names, convert_columns)
    if 'feed_records_id' in column_names:
        fr_idx = column_names.index('feed_records_id')
        result = [
            tuple(format_pg_array_literal(v) if i == fr_idx else v for i, v in enumerate(row))
            for row in result
        ]
    return [serialize_row(list(row), column_names) for row in result]

def _query_material_resources_by_barcodes(barcode_list):
    """Truy vấn hàng loạt các barcode (kèm biến thể OCR O<->0, I<->1, S<->5) theo đúng thứ tự đầu vào."""
    cleaned_inputs = []
    seen = set()
    for raw in (barcode_list or []):
        clean = re.sub(r'[^A-Za-z0-9]', '', str(raw or '').strip()).upper()
        if len(clean) >= 6 and clean not in seen:
            seen.add(clean)
            cleaned_inputs.append(clean)

    if not cleaned_inputs:
        return [], [], []

    candidate_to_order = {}
    all_candidates = []
    for idx, bc in enumerate(cleaned_inputs):
        for cand in [bc] + get_ocr_barcode_variants(bc):
            if cand not in candidate_to_order:
                candidate_to_order[cand] = idx
                all_candidates.append(cand)

    query = f"{_MATERIAL_RESOURCE_SELECT} WHERE id = ANY(%s) LIMIT 200;"
    result, column_names = execute_pg_select_query(query, (all_candidates,))
    if not result:
        return [], column_names, []

    id_idx = column_names.index('id') if 'id' in column_names else 0
    result = sorted(result, key=lambda r: candidate_to_order.get(str(r[id_idx] or '').upper(), 999999))
    resolved_ids = [r[id_idx] for r in result if len(r) > id_idx and r[id_idx]]
    return _format_material_resource_rows(result, column_names), column_names, resolved_ids

def _extract_multi_barcodes_from_payload(data, label_data, keyword):
    """Trích xuất danh sách nhiều barcode từ barcodes[], label_data.barcodes[], hoặc keyword nhiều mã."""
    raw_barcodes = data.get('barcodes')
    if isinstance(raw_barcodes, list):
        vals = [str(x).strip() for x in raw_barcodes if str(x or '').strip()]
        if vals:
            return vals
    elif isinstance(raw_barcodes, str) and raw_barcodes.strip():
        vals = [x.strip() for x in re.split(r'[\s,;]+', raw_barcodes) if len(x.strip()) >= 6]
        if vals:
            return vals

    if isinstance(label_data, dict) and isinstance(label_data.get('barcodes'), list):
        vals = [str(x).strip() for x in label_data['barcodes'] if str(x or '').strip()]
        if len(vals) >= 2:
            return vals

    if keyword:
        tokens = [x.strip() for x in re.split(r'[\s,;]+', keyword) if x.strip()]
        if len(tokens) >= 2 and all(re.match(r'^[A-Za-z0-9\-_]{8,}$', t) for t in tokens):
            return tokens

    return []

@app.route('/api/barcodes', methods=['POST'])
@login_required
def search_barcode():
    data = request.get_json(silent=True) or {}
    keyword = (data.get('keyword') or data.get('barcode') or '').strip()
    label_data = data.get('label_data')

    # 0. Trường hợp truy vấn nhiều barcode từ ảnh OCR hoặc nhập nhiều mã cùng lúc
    multi_barcodes = _extract_multi_barcodes_from_payload(data, label_data, keyword)
    if multi_barcodes:
        serialized_result, column_names, resolved_ids = _query_material_resources_by_barcodes(multi_barcodes)
        return jsonify({
            'success': True,
            'result': serialized_result,
            'columns': column_names or [],
            'resolved_barcode': resolved_ids[0] if resolved_ids else None,
            'resolved_barcodes': resolved_ids
        })

    # 1. Trường hợp truy vấn từ tem nhận diện OCR (Mã máy, Mã SP, Lô SX, Số lượng, Barcode)
    if label_data and (label_data.get('is_label') or any(label_data.get(k) for k in ('station', 'product_id', 'lot_number', 'quantity', 'barcode'))):
        result, column_names = query_material_resource_by_label_fields(label_data)
        if result:
            serialized_result = _format_material_resource_rows(result, column_names)
            resolved_bc = result[0][column_names.index('id')] if 'id' in column_names and result else None
            return jsonify({
                'success': True,
                'result': serialized_result,
                'columns': column_names,
                'resolved_barcode': resolved_bc
            })
        else:
            return jsonify({
                'success': True,
                'result': [],
                'columns': column_names or [],
                'resolved_barcode': None
            })

    # 2. Trường hợp tra cứu Barcode đơn lẻ thông thường
    if not keyword:
        return jsonify({'result': [], 'columns': []})
    
    query = f"{_MATERIAL_RESOURCE_SELECT} WHERE id ILIKE %s LIMIT 100;"
    result, column_names = execute_pg_select_query(query, (f"%{keyword}%",))
    resolved_id = None

    # Tự động khắc phục lỗi nhận diện OCR ký tự tương đồng (O <-> 0, I <-> 1, S <-> 5) nếu không tìm thấy bản ghi trực tiếp
    if not result and len(keyword) >= 8:
        for cand in get_ocr_barcode_variants(keyword):
            cand_res, cand_cols = execute_pg_select_query(query, (f"%{cand}%",))
            if cand_res:
                result = cand_res
                column_names = cand_cols
                resolved_id = cand
                break

    if result:
        serialized_result = _format_material_resource_rows(result, column_names)
        return jsonify({
            'success': True,
            'result': serialized_result,
            'columns': column_names,
            'resolved_barcode': resolved_id
        })
    else:
        return jsonify({
            'success': True,
            'result': [],
            'columns': column_names,
            'resolved_barcode': None
        })

@app.route('/api/recipes', methods=['POST'])
@login_required
def search_work_order():
    
    keyword = request.json.get('keyword', '').strip()
    if not keyword:
        return jsonify({'result': [], 'columns': []})
    
    query = """
        SELECT
            r.id            AS recipe_id,
            r.product_type  AS product_type,
            r.product_id    AS product_id,
            r.released_at,
            cfg->'stations' AS stations,
            
            (
                SELECT jsonb_agg(mat)
                FROM jsonb_array_elements(cfg->'steps') step
                CROSS JOIN jsonb_array_elements(step->'materials') mat
            ) AS materials,

            (
                SELECT jsonb_agg(mat)
                FROM jsonb_array_elements(cfg->'steps') step
                CROSS JOIN jsonb_array_elements(step->'controls') mat
            ) AS controls,

            r.note,
            rpd.limitary_hour
            
        FROM kvmes.recipe r
        JOIN LATERAL jsonb_array_elements(r.processes::jsonb) proc ON TRUE
        JOIN kvmes.recipe_process_definition rpd ON rpd.oid = (proc->>'reference_oid')::uuid
        JOIN LATERAL jsonb_array_elements(rpd.configs::jsonb) cfg ON TRUE
        WHERE r.id ILIKE %s
        LIMIT 100;
    """
    result, column_names = execute_pg_select_query(query, (f"%{keyword}%",))
    if result:
        convert_columns = ["released_at"]
        result = convert_timestamp(result, column_names, convert_columns)
        serialized_result = [serialize_row(list(row)) for row in result]
        return jsonify({
            'success': True,
            'result': serialized_result,
            'columns': column_names
        })
    else:
        return jsonify({
            'success': True,
            'result': [],
            'columns': column_names
        })

@app.route('/api/feed_records', methods=['POST'])
@login_required
def search_feed_record():
    
    keyword = request.json.get('keyword', '').strip()
    if not keyword:
        return jsonify({'result': [], 'columns': []})
    
    query = """
        SELECT id, product_id, product_type,
               quantity, status, expiry_time,
               created_at, updated_at, updated_by, created_by,
               standing_time, feed_records_id, info, oid,
               reprint_reason, collected, erp_tire_barcode_synced
        FROM kvmes.material_resource
        WHERE kvmes.immutable_array_to_string(feed_records_id, ' ') ILIKE %s
        LIMIT 100;
    """
    result, column_names = execute_pg_select_query(query, (f"%{keyword}%",))
    if result:
        convert_columns = ["expiry_time", "updated_at", "created_at", "standing_time"]
        result = convert_timestamp(result, column_names, convert_columns)
        if 'feed_records_id' in column_names:
            fr_idx = column_names.index('feed_records_id')
            result = [
                tuple(format_pg_array_literal(v) if i == fr_idx else v for i, v in enumerate(row))
                for row in result
            ]
        serialized_result = [serialize_row(list(row), column_names) for row in result]
        return jsonify({
            'success': True,
            'result': serialized_result,
            'columns': column_names
        })
    else:
        return jsonify({
            'success': True,
            'result': [],
            'columns': column_names
        })

@app.route('/api/work-orders', methods=['POST'])
@login_required
def search_work_orders():
    keyword = request.json.get('keyword', '').strip()
    if not keyword:
        return jsonify({'result': [], 'columns': []})
    
    query = """
        SELECT id, recipe_id,
               COALESCE(information->'plan_quantity'->>'plan_quantity', information->'fixed_quantity'->>'plan_quantity') AS plan_quantity,
               department_id, status, station, reserved_date, updated_at, updated_by, created_at, created_by, information, process_name, process_type, reserved_sequence
        FROM kvmes.work_order
        WHERE id ILIKE %s
        LIMIT 100;
    """
    try:
        result, column_names = execute_pg_select_query(query, (f"%{keyword}%",))
        if result:
            convert_columns = ["updated_at", "created_at"]
            result = convert_timestamp(result, column_names, convert_columns)
            serialized_result = [serialize_row(list(row)) for row in result]
            return jsonify({
                'success': True,
                'result': serialized_result,
                'columns': column_names
            })
        else:
            return jsonify({
                'success': True,
                'result': [],
                'columns': column_names or []
            })
    except Exception as e:
        app.logger.error(f"Error searching work orders: {e}")
        return jsonify({
            'success': False,
            'message': str(e),
            'result': [],
            'columns': []
        }), 500
    
@app.route('/api/work-orders/get-details', methods=['POST'])
@login_required
def get_work_order_by_id():
    
    work_order_id = request.json.get('work_order_id', '').strip()
    if not work_order_id:
        return jsonify({'result': [], 'columns': []})
    
    query = """
        SELECT id, recipe_id, station, reserved_date::text AS reserved_date,
               status, process_type, department_id,
               process_name, reserved_sequence, information,
               updated_at, updated_by, created_at, created_by
        FROM kvmes.work_order
        WHERE id like %s
        ORDER BY reserved_date DESC;
    """

    result, column_names = execute_pg_select_query(query, (f"%{work_order_id}%",))
    if result:
        convert_columns = ["updated_at", "created_at"]
        result = convert_timestamp(result, column_names, convert_columns)
        serialized_result = [serialize_row(list(row)) for row in result]
        return jsonify({
            'success': True,
            'result': serialized_result,
            'columns': column_names
        })
    else:
        return jsonify({
            'success': True,
            'result': [],
            'columns': column_names
        })

@app.route('/api/station/scan-barcode-history', methods=['POST'])
@login_required
def search_scan_barcode_history_by_station():
    
    fromDate = request.json.get('fromDate', '').strip()
    toDate = request.json.get('toDate', '').strip()
    station = request.json.get('station', '').strip()
    if not station:
        return jsonify({'result': [], 'columns': []})
    
    params = [f"%{station}%"]
    
    if fromDate and toDate:
        params.extend([fromDate, toDate])

    query = """
        WITH base AS (
            SELECT
                a.station,
                a.name,
                a.content::jsonb,
                wo.recipe_id,

                to_timestamp(a.updated_at::numeric / 1e9)
                    AT TIME ZONE 'Asia/Ho_Chi_Minh'
                    AS updated_at_ts

            FROM kvmes.site_contents a
            JOIN kvmes.work_order wo
                ON wo.station = a.station
            JOIN kvmes.recipe_process_definition rpd
                ON rpd.recipe_id = wo.recipe_id

            WHERE a.station LIKE %s
            AND a.name <> ''
            AND to_timestamp(a.updated_at::numeric / 1e9)
                    AT TIME ZONE 'Asia/Ho_Chi_Minh'
                >= %s::date
            AND to_timestamp(a.updated_at::numeric / 1e9)
                    AT TIME ZONE 'Asia/Ho_Chi_Minh'
                <  (%s::date + INTERVAL '1 day')
        ),
        materials AS (
            SELECT
                b.recipe_id,
                b.station,
                b.name,
                b.updated_at_ts,

                b.content#>>'{slot,material,resource_id}' AS barcode,
                b.content#>>'{slot,material,material,id}' AS product_id
            FROM base b
            WHERE b.content ? 'slot'

            UNION ALL

            SELECT
                b.recipe_id,
                b.station,
                b.name,
                b.updated_at_ts,

                c->'material'->>'resource_id' AS barcode,
                c->'material'->'material'->>'id' AS product_id
            FROM base b
            CROSS JOIN LATERAL jsonb_array_elements(b.content->'container') c
            WHERE b.content ? 'container'
        )

        SELECT
            m.barcode,
            m.product_id,
            mr.quantity,
            to_char(MAX(m.updated_at_ts), 'YYYY-MM-DD HH24:MI:SS') AS last_updated_time,
            m.name,
            m.recipe_id,
            mr.expiry_time
        FROM materials m
        JOIN kvmes.recipe_process_definition rpd
            ON rpd.recipe_id = m.recipe_id
        LEFT JOIN kvmes.material_resource mr
            ON mr.id = m.barcode

        WHERE rpd.configs::jsonb @> jsonb_build_array(
                jsonb_build_object(
                    'steps', jsonb_build_array(
                        jsonb_build_object(
                            'materials', jsonb_build_array(
                                jsonb_build_object('name', m.product_id))))))

        GROUP BY
            m.barcode,
            m.product_id,
            m.recipe_id,
            m.name,
            mr.quantity,
            mr.expiry_time

        ORDER BY MAX(m.updated_at_ts) DESC
    """

    result, column_names = execute_pg_select_query(query, tuple(params))
    if result:
        convert_columns = ["expiry_time"]
        result = convert_timestamp(result, column_names, convert_columns)
        serialized_result = [serialize_row(list(row)) for row in result]
        return jsonify({
            'success': True,
            'result': serialized_result,
            'columns': column_names
        })
    else:
        return jsonify({
            'success': True,
            'result': [],
            'columns': column_names
        })

@app.route('/api/station/print-barcode-history', methods=['POST'])
@login_required
def search_print_barcode_history_by_station():
    
    fromDate = request.json.get('fromDate', '').strip()
    toDate = request.json.get('toDate', '').strip()

    station = request.json.get('station', '').strip()
    if not station:
        return jsonify({'result': [], 'columns': []})
    
    params = [f"%{station}%"]
    
    query = """
        WITH cr_ts AS (
            SELECT
                cr.work_order,
                cr.lot_number,
                to_char(cr.work_date, 'YYYY-MM-DD') AS work_date,
                cr.resource_oid,
                (cr.detail->>'quantity')::numeric AS quantity,
                cr.detail->>'operator_id' AS created_by,

                (
                    timestamp with time zone 'epoch'
                    + (cr.created_at / 1e9) * interval '1 second'
                ) AT TIME ZONE 'Asia/Ho_Chi_Minh' AS created_at_ts
            FROM kvmes.collect_record cr
            WHERE cr.station LIKE %s
        )

        SELECT
            mr.id,
            mr.product_id,
            cr.quantity,
            cr.work_order,
            cr.work_date,
            cr.lot_number,
            to_char(MAX(cr.created_at_ts), 'YYYY-MM-DD HH24:MI:SS') AS created_at,
            cr.created_by
        FROM cr_ts cr
        JOIN kvmes.material_resource mr
            ON mr.oid = cr.resource_oid
        """
    
    query += """
        GROUP BY
            mr.id,
            mr.product_id,
            cr.quantity,
            cr.work_order,
            cr.work_date,
            cr.lot_number,
            cr.created_by
        """

    if fromDate and toDate:
        query += """
            HAVING
                MAX(cr.created_at_ts) >= %s::date
            AND
                MAX(cr.created_at_ts) <  %s::date + INTERVAL '1 day'
            """
        
        params.extend([fromDate, toDate])

    query += """
       ORDER BY MAX(cr.created_at_ts) DESC;
    """
    
    result, column_names = execute_pg_select_query(query, tuple(params))
    if result:
        convert_columns = ["created_at"]
        result = convert_timestamp(result, column_names, convert_columns)
        serialized_result = [serialize_row(list(row)) for row in result]
        return jsonify({
            'success': True,
            'result': serialized_result,
            'columns': column_names
        })
    else:
        return jsonify({
            'success': True,
            'result': [],
            'columns': column_names
        })
 
def query_scan_in_station_by_barcode(cursor, resource_id):
    """Truy vấn thông tin trạm/máy HIỆN TẠI barcode đang được gắn vào."""
    if not resource_id:
        return {'result': [], 'columns': []}

    query = """
        SELECT *
        FROM (
            WITH matched_sv AS MATERIALIZED (
                SELECT sv.station, sv.name, sv.updated_at, sv.updated_by, sv.content
                FROM kvmes.site_view sv
                WHERE sv.content IS NOT NULL
                  AND jsonb_typeof(sv.content) = 'object'
                  AND strpos(sv.content::text, %s) > 0
            ),
            target_sites AS (
                SELECT
                    sv.station,
                    sv.name AS site,
                    top.key AS site_type,
                    sv.updated_at AS scan_at,
                    COALESCE(NULLIF(TRIM(m->>'user_id'), ''), NULLIF(TRIM(sv.updated_by), ''), '') AS scan_by,
                    NULLIF(TRIM(m->>'quantity'), '')::numeric AS bind_quantity,
                    COALESCE(NULLIF(TRIM(m->'material'->>'id'), ''), NULLIF(TRIM(m->>'id'), '')) AS material_id
                FROM matched_sv sv
                CROSS JOIN LATERAL jsonb_each(sv.content) AS top(key, val)
                CROSS JOIN LATERAL jsonb_path_query(
                    top.val,
                    '$.** ? (@.resource_id == $rid)',
                    jsonb_build_object('rid', %s::text)
                ) AS m
            )
            SELECT DISTINCT ON (ts.station, ts.site)
                ts.station              AS station,
                ts.site                 AS site,
                ts.site_type            AS site_type,
                ts.scan_at              AS bind_at,
                ts.scan_by              AS bind_by,
                ts.bind_quantity        AS bind_quantity,

                TRIM(wo.id)             AS work_order,
                wo.reserved_date::text  AS reserved_date,

                rpd.recipe_id
            FROM target_sites ts
            JOIN kvmes.work_order wo
                ON wo.station = ts.station
               AND wo.status IN (0, 1, 5)
               AND COALESCE((wo.information->>'abnormality')::int, 0) = 0
            JOIN kvmes.recipe_process_definition rpd
                ON rpd.recipe_id = wo.recipe_id
            WHERE jsonb_path_exists(
                rpd.configs::jsonb,
                '$[*] ? (@.stations[*] == $station).steps[*].materials[*] ? (@.name == $mat_id && @.site == $site)',
                jsonb_build_object('station', ts.station, 'mat_id', ts.material_id, 'site', ts.site)
            )
            ORDER BY
                ts.station,
                ts.site,
                CASE WHEN wo.reserved_date >= (CURRENT_DATE - INTERVAL '14 days') THEN 0 ELSE 1 END ASC,
                CASE wo.status
                    WHEN 1 THEN 1
                    WHEN 0 THEN 2
                    WHEN 5 THEN 3
                    ELSE 4
                END ASC,
                wo.reserved_date DESC,
                wo.updated_at DESC,
                ts.scan_at DESC
        ) sub
        ORDER BY bind_at DESC;
    """

    cursor.execute(query, (resource_id, resource_id))
    rows = cursor.fetchall()
    column_names = [desc[0] for desc in cursor.description] if cursor.description else []
    if rows:
        rows = convert_timestamp(rows, column_names, ["bind_at"])
        serialized_result = [serialize_row(list(row)) for row in rows]
        return {'result': serialized_result, 'columns': column_names}
    return {'result': [], 'columns': column_names}
    
@app.route('/api/barcodes/fetch-work-orders', methods=['POST'])
@login_required
def fetch_work_order_by_barcode():
    
    fromDate = request.json.get('fromDate', '').strip()
    toDate = request.json.get('toDate', '').strip()
    resource_id = request.json.get('resource_id', '').strip()

    station = request.json.get('station', '').strip()
    if not station or not resource_id:
        return jsonify({'result': [], 'columns': []})
    
    params = [resource_id]
    
    query = """
        SELECT DISTINCT
            wo.id                  AS work_order,
            wo.recipe_id,
            wo.status,
            wo.station,
            wo.reserved_date::text AS reserved_date,
            wo.updated_at,
            wo.updated_by,
            wo.created_at,
            wo.created_by,
            wo.information,
            wo.department_id,
            wo.reserved_sequence,
            wo.process_name,
            wo.process_type
        FROM kvmes.material_resource mr
        JOIN kvmes.collect_record cr 
            ON cr.resource_oid = mr.oid
        JOIN kvmes.work_order wo 
            ON wo.id = TRIM(cr.work_order)::character(20)
        WHERE mr.id = %s
    """
    if station:
        query += """
            AND cr.station LIKE %s
        """
        params.append(f"%{station}%")

    if fromDate and toDate:
        query += """
            AND (
                    timestamp with time zone 'epoch'
                    + (cr.created_at / 1e9) * interval '1 second'
                ) AT TIME ZONE 'Asia/Ho_Chi_Minh'
                >= %s::date
            AND (
                    timestamp with time zone 'epoch'
                    + (cr.created_at / 1e9) * interval '1 second'
                ) AT TIME ZONE 'Asia/Ho_Chi_Minh'
                < %s::date + INTERVAL '1 day'
        """
        params.extend([fromDate, toDate])
    
    result, column_names = execute_pg_select_query(query, tuple(params))
    if result:
        convert_columns = ["created_at", "updated_at"]
        result = convert_timestamp(result, column_names, convert_columns)
        serialized_result = [serialize_row(list(row)) for row in result]
        return jsonify({
            'success': True,
            'result': serialized_result,
            'columns': column_names
        })
    else:
        return jsonify({
            'success': True,
            'result': [],
            'columns': column_names
        })

@app.route('/api/barcodes/fetch-same-mes-barcodes', methods=['POST'])
@login_required
def fetch_same_mes_barcodes():
    data = request.get_json(silent=True) or {}
    barcode_id = data.get('barcode_id') or data.get('id') or data.get('resource_id') or ''
    barcode_id = barcode_id.strip()

    if not barcode_id:
        return jsonify({
            'success': False,
            'message': 'Thiếu thông tin mã Barcode ID',
            'result': [],
            'columns': []
        }), 400

    query = """
        SELECT 
            mr.id AS barcode_id,
            mr.product_id,
            mr.product_type,
            mr.quantity,
            mr.initial_quantity,
            (cr.detail->>'quantity')::numeric AS collect_quantity,
            to_timestamp(mr.expiry_time::numeric / 1e9) AT TIME ZONE 'Asia/Ho_Chi_Minh' AS expiry_time,
            to_timestamp(mr.created_at::numeric / 1e9) AT TIME ZONE 'Asia/Ho_Chi_Minh' AS created_at,
            COALESCE(cr.lot_number, mr.info->>'lot_number') AS lot_number,
            mr.status,
            mr.created_by,
            COALESCE(NULLIF(TRIM(mr.station), ''), cr.station) AS station,
            mr.info
        FROM kvmes.collect_record cr
        JOIN kvmes.material_resource mr ON mr.oid = cr.resource_oid
        WHERE cr.work_order = (
            SELECT cr_sub.work_order
            FROM kvmes.material_resource mr_sub
            JOIN kvmes.collect_record cr_sub ON cr_sub.resource_oid = mr_sub.oid
            WHERE mr_sub.id = %s
            LIMIT 1
        )
        ORDER BY cr.sequence ASC;
    """

    try:
        result, column_names = execute_pg_select_query(query, (barcode_id,))
        if result:
            serialized_result = [serialize_row(list(row), column_names) for row in result]
            return jsonify({
                'success': True,
                'result': serialized_result,
                'columns': column_names
            })
        else:
            return jsonify({
                'success': True,
                'result': [],
                'columns': column_names,
                'message': f'Không tìm thấy tem cùng MES cho barcode {barcode_id}'
            })
    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'Lỗi truy vấn tem cùng MES: {str(e)}',
            'result': [],
            'columns': []
        }), 500


MATERIAL_LOCK_STATUS_MAP = {
    1: 'Mở tem',
    2: 'Khóa tem',
    3: 'Chờ kiểm tra',
}

# Đồng bộ theo MaterialHoldReason trong gitlab/mes (mpb v0.0.25) và mui/ui/src/lang/vi.ts
MATERIAL_HOLD_REASON_MAP = {
    0: '-',
    1: 'Kiểm tra không đạt',
    2: 'Quá hạn',
    3: 'Ngoại quan không đạt',
    4: 'Keo chết',
    5: 'Chiều rộng không đạt',
    6: 'Độ dày không đạt',
    7: 'Trọng lượng không đạt',
    8: 'Thu cuộn không đạt',
    9: 'Dị vật',
    10: 'Chênh lệch bất thường',
    11: 'Độ đảo không đạt',
    12: 'Bị phồng',
    13: 'Dùng sai nguyên vật liệu',
    14: 'Khác',
}


def _format_ns_to_vn_datetime(ts_val):
    if ts_val is None or ts_val == '':
        return '-'
    try:
        num = int(ts_val)
        if num <= 0:
            return '-'
        if num > 10_000_000_000_000_000:
            sec = num / 1_000_000_000
        elif num > 10_000_000_000_000:
            sec = num / 1_000_000
        elif num > 10_000_000_000:
            sec = num / 1_000
        else:
            sec = num
        return datetime.fromtimestamp(sec, tz=VN_TZ).strftime('%Y-%m-%d %H:%M:%S')
    except Exception:
        return '-'


@app.route('/api/barcodes/lock-history', methods=['POST'])
@login_required
def fetch_barcode_lock_history():
    data = request.get_json(silent=True) or {}
    resource_id = (data.get('resource_id') or data.get('barcode_id') or data.get('id') or '').strip()

    if not resource_id:
        return jsonify({
            'success': False,
            'message': 'Thiếu thông tin mã Barcode ID',
            'result': [],
            'columns': []
        }), 400

    columns = ['status', 'updated_at', 'updated_by', 'expiry_time', 'hold_reason']
    query = "SELECT info->'change_log' FROM kvmes.material_resource WHERE id = %s LIMIT 1;"

    try:
        rows, _ = execute_pg_select_query(query, (resource_id,))
        if not rows:
            return jsonify({
                'success': True,
                'result': [],
                'columns': columns,
                'barcode_id': resource_id,
                'message': f'Không tìm thấy barcode {resource_id}'
            })

        raw_log = rows[0][0]
        if isinstance(raw_log, str):
            try:
                raw_log = json.loads(raw_log)
            except Exception:
                raw_log = []

        if not isinstance(raw_log, list) or not raw_log:
            return jsonify({
                'success': True,
                'result': [],
                'columns': columns,
                'barcode_id': resource_id,
                'message': f'Barcode {resource_id} chưa có lịch sử khóa tem'
            })

        formatted_rows = []
        for entry in raw_log:
            if not isinstance(entry, dict):
                continue

            raw_status = entry.get('status')
            try:
                status_int = int(raw_status)
                status_text = MATERIAL_LOCK_STATUS_MAP.get(status_int, str(raw_status))
            except (TypeError, ValueError):
                status_text = str(raw_status) if raw_status is not None else '-'

            updated_at_text = _format_ns_to_vn_datetime(entry.get('updated_at'))
            updated_by_text = str(entry.get('updated_by') or '').strip() or '-'
            expiry_time_text = _format_ns_to_vn_datetime(entry.get('expiry_time'))

            raw_hr = entry.get('hold_reason')
            if raw_hr is None or raw_hr == '':
                hr_text = '-'
            else:
                try:
                    hr_int = int(raw_hr)
                    hr_text = MATERIAL_HOLD_REASON_MAP.get(hr_int, f'Mã lý do {hr_int}')
                except (TypeError, ValueError):
                    hr_text = str(raw_hr)

            formatted_rows.append([
                status_text,
                updated_at_text,
                updated_by_text,
                expiry_time_text,
                hr_text
            ])

        return jsonify({
            'success': True,
            'result': formatted_rows,
            'columns': columns,
            'barcode_id': resource_id
        })
    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'Lỗi truy vấn lịch sử khóa tem: {str(e)}',
            'result': [],
            'columns': columns
        }), 500
          
@app.route('/api/barcodes/fetch-input-barcodes', methods=['POST'])
def get_input_barcode():
    data = request.json
    material_id = data.get('id')
    product_type = data.get('product_type')

    if not material_id or not product_type:
        return jsonify({'error': 'Missing id or product_type'}), 400

    try:
        query = """
            SELECT
                fr_elem->>'resource_id'            AS barcode,
                fr_elem->>'product_id'             AS product_id,
                m_elem->'site'->>'name'            AS site_name,
                fr_elem->>'quantity'               AS quantity,
                m_elem->>'station'                 AS station
            FROM kvmes.material_resource mr
            JOIN kvmes.feed_record fr
                ON fr.id = ANY (mr.feed_records_id)
            CROSS JOIN LATERAL jsonb_array_elements(fr.materials) AS m_elem
            CROSS JOIN LATERAL jsonb_array_elements(m_elem->'feed_resources') AS fr_elem
            WHERE mr.id = %s
            AND mr.product_type = %s
        """

        result, column_names = execute_pg_select_query(query, (material_id, product_type))
        if result:
            serialized_result = [serialize_row(list(row)) for row in result]
            return jsonify({
                'success': True,
                'result': serialized_result,
                'columns': column_names
            })
        else:
            return jsonify({
                'success': True,
                'result': [],
                'columns': column_names
            })

    except Exception as e:
        return jsonify({'success': False, 'message': f'Lỗi: {str(e)}'})

@app.route('/api/barcodes/check-used-history', methods=['POST'])
@login_required
def get_used_history_by_barcode():
    material_oid = request.json.get('material_oid')
    if not material_oid:
        return jsonify({'success': False, 'message': 'Thiếu material_oid'})
    
    material_type = request.json.get('material_type')
    if not material_type:
        return jsonify({'success': False, 'message': 'Thiếu material_type'})
    
    if material_type == "TIRE":
        return jsonify({'error': 'Không quản lý quét tem từ Ép Vỏ qua QC'}), 400

    columns = [
        'work_order',
        'recipe_id',
        'station',
        'reserved_date',
        'consumption',
        'total_barcode',
        'total_fail_barcode',
        'total_consumption',
        'created_by'
    ]

    try:
        with get_pg_connection() as conn:
            cursor = conn.cursor()

            scan_in_station_data = query_scan_in_station_by_barcode(cursor, material_oid)

            # 1. Query feed_records directly using GIN index on materials
            cursor.execute("""
                SELECT 
                    f.id,
                    f.time,
                    site_elem->>'station' AS station,
                    (elem->>'quantity')::numeric AS fed_quantity,
                    NULLIF(TRIM(elem->>'bound_resource_user_id'), '') AS bound_user_id
                FROM kvmes.feed_record f
                CROSS JOIN LATERAL jsonb_array_elements(f.materials) site_elem
                CROSS JOIN LATERAL jsonb_array_elements(site_elem->'feed_resources') elem
                WHERE f.materials @> jsonb_build_array(jsonb_build_object('feed_resources', jsonb_build_array(jsonb_build_object('resource_id', %s::text))))
                  AND elem->>'resource_id' = %s
            """, (material_oid, material_oid))
            matched_feeds = cursor.fetchall()

            if not matched_feeds:
                return jsonify({'success': True, 'result': [], 'columns': columns, 'sum_consumption': 0, 'scan_in_station': scan_in_station_data})

            feed_qty_map = {}
            feed_station_map = {}
            feed_user_map = {}
            for fid, f_time, f_st, f_qty, f_user in matched_feeds:
                feed_qty_map[fid] = feed_qty_map.get(fid, 0.0) + float(f_qty or 0)
                if f_st:
                    feed_station_map[fid] = f_st
                if f_user:
                    feed_user_map.setdefault(fid, set()).add(f_user)

            matched_feed_ids = list(feed_qty_map.keys())
            feed_dates = [row[1] for row in matched_feeds if row[1]]
            feed_stations = list({row[2] for row in matched_feeds if row[2]})

            # 2. Query candidate work orders and batches (leveraging station and date indexes)
            candidate_batches = []
            if feed_dates and feed_stations:
                min_date = min(feed_dates).date() - timedelta(days=14)
                max_date = max(feed_dates).date() + timedelta(days=14)
                cursor.execute("""
                    SELECT 
                        b.work_order,
                        b.number AS batch_seq,
                        b.status,
                        b.records_id,
                        wo.recipe_id,
                        wo.station,
                        wo.reserved_date,
                        NULLIF(TRIM(b.updated_by), '') AS batch_user
                    FROM kvmes.work_order wo
                    JOIN kvmes.batch b ON b.work_order = wo.id
                    WHERE wo.station = ANY(%s)
                      AND wo.reserved_date BETWEEN %s AND %s
                      AND b.records_id && %s
                """, (feed_stations, min_date, max_date, matched_feed_ids))
                candidate_batches = cursor.fetchall()
            elif feed_dates:
                min_date = min(feed_dates).date() - timedelta(days=14)
                max_date = max(feed_dates).date() + timedelta(days=14)
                cursor.execute("""
                    SELECT 
                        b.work_order,
                        b.number AS batch_seq,
                        b.status,
                        b.records_id,
                        wo.recipe_id,
                        wo.station,
                        wo.reserved_date,
                        NULLIF(TRIM(b.updated_by), '') AS batch_user
                    FROM kvmes.work_order wo
                    JOIN kvmes.batch b ON b.work_order = wo.id
                    WHERE wo.reserved_date BETWEEN %s AND %s
                      AND b.records_id && %s
                """, (min_date, max_date, matched_feed_ids))
                candidate_batches = cursor.fetchall()
            elif feed_stations:
                cursor.execute("""
                    SELECT 
                        b.work_order,
                        b.number AS batch_seq,
                        b.status,
                        b.records_id,
                        wo.recipe_id,
                        wo.station,
                        wo.reserved_date,
                        NULLIF(TRIM(b.updated_by), '') AS batch_user
                    FROM kvmes.work_order wo
                    JOIN kvmes.batch b ON b.work_order = wo.id
                    WHERE wo.station = ANY(%s)
                      AND b.records_id && %s
                """, (feed_stations, matched_feed_ids))
                candidate_batches = cursor.fetchall()
            elif matched_feed_ids:
                cursor.execute("""
                    SELECT 
                        b.work_order,
                        b.number AS batch_seq,
                        b.status,
                        b.records_id,
                        wo.recipe_id,
                        wo.station,
                        wo.reserved_date,
                        NULLIF(TRIM(b.updated_by), '') AS batch_user
                    FROM kvmes.work_order wo
                    JOIN kvmes.batch b ON b.work_order = wo.id
                    WHERE b.records_id && %s
                """, (matched_feed_ids,))
                candidate_batches = cursor.fetchall()

            result_rows = []
            covered_feed_ids = set()

            # 3. Xử lý các batch / work order chính thống
            if candidate_batches:
                matched_work_orders = set()
                batch_data = {}
                for b in candidate_batches:
                    wo, b_seq, status, records_id, recipe_id, station, res_date, b_user = b
                    matched_work_orders.add(wo)
                    fed_qty = 0.0
                    batch_users = set()
                    if b_user:
                        batch_users.add(b_user)
                    for fid in (records_id or []):
                        if fid in feed_qty_map:
                            covered_feed_ids.add(fid)
                            fed_qty += feed_qty_map[fid]
                            batch_users.update(feed_user_map.get(fid, ()))
                    key = (wo, b_seq)
                    batch_data[key] = {
                        'wo': wo,
                        'batch_seq': b_seq,
                        'status': status,
                        'recipe_id': recipe_id,
                        'station': station,
                        'reserved_date': res_date,
                        'fed_qty': fed_qty,
                        'output_qty': 0.0,
                        'users': batch_users
                    }

                # 4. Fetch collect_records for matched work orders to get output quantities & operator_id
                if matched_work_orders:
                    cursor.execute("""
                        SELECT 
                            cr.work_order,
                            cr.sequence,
                            COALESCE((cr.detail->>'quantity')::numeric, 0) AS output_quantity,
                            NULLIF(TRIM(cr.detail->>'operator_id'), '') AS operator_id
                        FROM kvmes.collect_record cr
                        WHERE cr.work_order = ANY(%s)
                    """, (list(matched_work_orders),))
                    for cr_wo, cr_seq, out_qty, op_id in cursor.fetchall():
                        key = (cr_wo, cr_seq)
                        if key in batch_data:
                            batch_data[key]['output_qty'] = float(out_qty or 0)
                            if op_id:
                                batch_data[key]['users'].add(op_id)

                # 5. Group by work order
                summary = {}
                for (wo, b_seq), binfo in batch_data.items():
                    if wo not in summary:
                        res_date_str = binfo['reserved_date'].strftime('%Y-%m-%d') if hasattr(binfo['reserved_date'], 'strftime') else str(binfo['reserved_date']) if binfo['reserved_date'] else None
                        summary[wo] = {
                            'work_order': wo,
                            'recipe_id': binfo['recipe_id'],
                            'station': binfo['station'],
                            'reserved_date': res_date_str,
                            'total_barcode': 0,
                            'total_fail_barcode': 0,
                            'total_output_qty': 0.0,
                            'total_consumption': 0.0,
                            'users': set()
                        }
                    if binfo['status'] == 2:
                        summary[wo]['total_barcode'] += 1
                    elif binfo['status'] == 1:
                        summary[wo]['total_fail_barcode'] += 1
                    summary[wo]['total_output_qty'] += binfo['output_qty']
                    summary[wo]['total_consumption'] += binfo['fed_qty']
                    summary[wo]['users'].update(binfo['users'])

                for wo in sorted(summary.keys()):
                    s = summary[wo]
                    consumption = str(round(s['total_consumption'] / s['total_output_qty'], 6)) if s['total_output_qty'] > 0 else "0"
                    created_by_val = ', '.join(sorted(s['users'])) if s['users'] else None
                    row = [
                        s['work_order'],
                        s['recipe_id'],
                        s['station'],
                        s['reserved_date'],
                        consumption,
                        s['total_barcode'],
                        s['total_fail_barcode'],
                        round(s['total_consumption'], 6),
                        created_by_val
                    ]
                    result_rows.append(serialize_row(row))

            # 6. Xử lý các feed_records chưa được gán vào Work Order / Batch nào (tiêu hao trực tiếp / Return Compound)
            unprocessed_feed_ids = [fid for fid in matched_feed_ids if fid not in covered_feed_ids]
            if unprocessed_feed_ids:
                for fid in unprocessed_feed_ids:
                    fed_qty = feed_qty_map.get(fid, 0.0)
                    feed_st = feed_station_map.get(fid, '')

                    cursor.execute("""
                        SELECT 
                            mr.id AS output_barcode,
                            mr.station,
                            mr.info->'production_info'->>'station' AS prod_station,
                            mr.info->'production_info'->>'recipe_id' AS recipe_id,
                            NULLIF(TRIM(cr.detail->>'operator_id'), '') AS operator_id,
                            cr.station AS cr_station
                        FROM kvmes.material_resource mr
                        LEFT JOIN kvmes.collect_record cr ON cr.resource_oid = mr.oid
                        WHERE kvmes.immutable_array_to_string(mr.feed_records_id, ' ') LIKE %s
                        LIMIT 1;
                    """, (f'%{fid}%',))
                    mr_out = cursor.fetchone()

                    recipe_id_val = None
                    out_barcode_count = 1 if mr_out else 0
                    feed_users = set(feed_user_map.get(fid, ()))

                    if mr_out:
                        station_val = (mr_out[1] or '').strip() or (mr_out[2] or '').strip() or (mr_out[5] or '').strip() or (feed_st or '').strip() or None
                        recipe_id_val = (mr_out[3] or '').strip() or None
                        if mr_out[4]:
                            feed_users.add(mr_out[4])
                    else:
                        station_val = (feed_st or '').strip() or None

                    created_by_feed = ', '.join(sorted(feed_users)) if feed_users else None

                    row = [
                        None,                      # work_order: null (-)
                        recipe_id_val,             # recipe_id
                        station_val,               # station
                        None,                      # reserved_date: null (-)
                        fed_qty,                   # consumption
                        out_barcode_count,         # total_barcode
                        0,                         # total_fail_barcode
                        fed_qty,                   # total_consumption
                        created_by_feed            # created_by
                    ]
                    result_rows.append(serialize_row(row))

            # Tính tổng total_consumption (sum_consumption) cho toàn bộ kết quả (cột index 7)
            total_sum = 0.0
            for r in result_rows:
                try:
                    val = float(r[7]) if r[7] is not None else 0.0
                    total_sum += val
                except (ValueError, TypeError):
                    pass

            sum_consumption = round(total_sum, 6) if total_sum else 0
            if isinstance(sum_consumption, float) and sum_consumption.is_integer():
                sum_consumption = int(sum_consumption)

            return jsonify({
                'success': True,
                'result': result_rows,
                'columns': columns,
                'sum_consumption': sum_consumption,
                'scan_in_station': scan_in_station_data
            })

    except Exception as e:
        logger.error(f"[CHECK_USED_HISTORY_ERROR] Lỗi kiểm tra tiêu thụ tem: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Lỗi: {str(e)}'})

@app.route('/api/workorders/fetch-output-barcodes', methods=['POST'])
@login_required
def fetch_output_barcode_by_work_order():

    data = request.get_json() or {}

    raw_work_order_id = str(data.get('work_order_id') or '')
    clean_work_order_id = raw_work_order_id.strip()
    if not clean_work_order_id:
        return jsonify({'success': False, 'message': 'Thiếu Work Order ID'})

    try:
        # 1. Tra cứu tem đầu ra từ kvmes.collect_record (quy trình in chuẩn)
        query_cr = """
            SELECT
                mr.id AS barcode,
                mr.product_id,
                mr.product_type,
                COALESCE(mr.quantity, (cr.detail->>'quantity')::numeric) AS quantity,
                mr.initial_quantity,
                (cr.detail->>'quantity') AS collect_quantity,
                mr.expiry_time,
                COALESCE(mr.created_at, cr.created_at) AS created_at,
                COALESCE(cr.lot_number, mr.info->>'lot_number') AS lot_number,
                mr.status,
                mr.created_by,
                COALESCE(cr.station, mr.info->'production_info'->>'station') AS station,
                mr.info
            FROM kvmes.collect_record cr
            LEFT JOIN kvmes.material_resource mr
                ON mr.oid = cr.resource_oid
            WHERE cr.work_order = %s OR cr.work_order = %s OR btrim(cr.work_order) = btrim(%s)
            ORDER BY cr.sequence ASC
        """

        result_cr, column_names = execute_pg_select_query(query_cr, (raw_work_order_id, clean_work_order_id, clean_work_order_id))
        result_cr = result_cr or []
        base_cols = list(column_names) if column_names else [
            'barcode', 'product_id', 'product_type', 'quantity', 'initial_quantity', 'collect_quantity',
            'expiry_time', 'created_at', 'lot_number', 'status', 'created_by', 'station', 'info'
        ]

        # 2. Tra cứu kvmes.batch theo work order (sử dụng index batch_pkey / idx_batch_trim_wo: 0.1ms)
        query_batch = """
            SELECT "number", status, records_id 
            FROM kvmes.batch 
            WHERE work_order = %s OR work_order = %s OR btrim(work_order) = btrim(%s)
            ORDER BY "number" ASC
        """
        b_rows, _ = execute_pg_select_query(query_batch, (raw_work_order_id, clean_work_order_id, clean_work_order_id))
        
        patterns = []
        for b_num, b_stat, r_ids in (b_rows or []):
            for rid in (r_ids or []):
                patterns.append(f'%{rid}%')

        batch_mr_rows = []
        mr_cols = []
        if patterns:
            # Tra cứu material_resource qua GIN trgm index idx_material_resource_feed_records_trgm (chỉ mất ~100ms thay vì seq scan 36tr dòng)
            query_mr = """
                SELECT 
                    mr.id AS barcode,
                    mr.product_id,
                    mr.product_type,
                    mr.quantity,
                    mr.initial_quantity,
                    NULL::text AS collect_quantity,
                    mr.expiry_time,
                    mr.created_at,
                    mr.info->>'lot_number' AS lot_number,
                    mr.status,
                    mr.created_by,
                    mr.info->'production_info'->>'station' AS station,
                    mr.info,
                    mr.feed_records_id
                FROM kvmes.material_resource mr
                WHERE kvmes.immutable_array_to_string(mr.feed_records_id, ' ') LIKE ANY(%s)
                ORDER BY mr.created_at ASC
            """
            mr_rows, mr_cols = execute_pg_select_query(query_mr, (patterns,))
            batch_mr_rows = mr_rows or []

        found_barcodes = set()
        barcode_idx = base_cols.index('barcode') if 'barcode' in base_cols else 0

        combined_rows = []
        # Các dòng đã lưu collect_record thành công
        for cr_row in result_cr:
            row_list = list(cr_row)
            bc = row_list[barcode_idx] if barcode_idx < len(row_list) else None
            if bc:
                found_barcodes.add(bc)
            combined_rows.append(row_list)

        # Các dòng từ batch bị thiếu collect_record (collect_quantity = null)
        if batch_mr_rows and mr_cols:
            bc_idx = mr_cols.index('barcode')
            for r in batch_mr_rows:
                code = r[bc_idx]
                if code and code not in found_barcodes:
                    found_barcodes.add(code)
                    new_row = [
                        r[mr_cols.index('barcode')],
                        r[mr_cols.index('product_id')],
                        r[mr_cols.index('product_type')],
                        r[mr_cols.index('quantity')],
                        r[mr_cols.index('initial_quantity')],
                        None,  # collect_quantity chưa có do lỗi collect_record
                        r[mr_cols.index('expiry_time')],
                        r[mr_cols.index('created_at')],
                        r[mr_cols.index('lot_number')],
                        r[mr_cols.index('status')],
                        r[mr_cols.index('created_by')],
                        r[mr_cols.index('station')],
                        r[mr_cols.index('info')]
                    ]
                    combined_rows.append(new_row)

        if not combined_rows:
            return jsonify({'success': False, 'message': 'Đơn điều động không có tem đầu ra'})

        final_columns = base_cols
        convert_columns = ["created_at", "expiry_time"]
        converted_result = convert_timestamp(combined_rows, final_columns, convert_columns)
        serialized_result = [serialize_row(row) for row in converted_result]

        return jsonify({
            'success': True,
            'result': serialized_result,
            'columns': final_columns
        })

    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'Lỗi: {str(e)}'
        })


@app.route('/api/workorders/fetch-input-barcodes', methods=['POST'])
@login_required
def fetch_input_barcodes_by_work_order():
    data = request.get_json() or {}
    barcode_ids = data.get('barcode_ids') or []
    product_type = str(data.get('product_type') or '').strip()
    work_order_id = str(data.get('work_order_id') or '').strip()

    if not barcode_ids:
        return jsonify({'success': False, 'message': 'Thiếu danh sách mã tem đầu ra', 'result': [], 'columns': []})

    # Nếu product_type rỗng nhưng có work_order_id, tra cứu trực tiếp từ kvmes.work_order
    if not product_type and work_order_id:
        try:
            q_pt = "SELECT information->>'product_type' FROM kvmes.work_order WHERE id = %s OR btrim(id) = btrim(%s) LIMIT 1;"
            res_pt, _ = execute_pg_select_query(q_pt, (work_order_id, work_order_id))
            if res_pt and res_pt[0][0]:
                product_type = str(res_pt[0][0]).strip()
        except Exception as e_pt:
            logger.warning(f"[FETCH_INPUT_BARCODES] Không lấy được product_type từ work_order: {e_pt}")

    if not product_type:
        return jsonify({'success': False, 'message': 'Thiếu loại sản phẩm (product_type)', 'result': [], 'columns': []})

    clean_barcode_ids = list(dict.fromkeys([str(b).strip() for b in barcode_ids if str(b).strip()]))
    if not clean_barcode_ids:
        return jsonify({'success': False, 'message': 'Danh sách mã tem không hợp lệ', 'result': [], 'columns': []})

    try:
        query = """
            SELECT
                fr_elem->>'resource_id'                    AS barcode,
                SUM((fr_elem->>'quantity')::numeric)       AS quantity,
                fr_elem->>'product_id'                     AS product_id,
                m_elem->'site'->>'name'                    AS site_name,
                m_elem->>'station'                         AS station,
                jsonb_agg(DISTINCT mr.id)                  AS target_material_id
            FROM kvmes.material_resource mr
            JOIN kvmes.feed_record fr
                ON fr.id = ANY (mr.feed_records_id)
            CROSS JOIN LATERAL jsonb_array_elements(fr.materials) AS m_elem
            CROSS JOIN LATERAL jsonb_array_elements(m_elem->'feed_resources') AS fr_elem
            WHERE mr.id = ANY(%s)
            AND mr.product_type = %s
            GROUP BY
                fr_elem->>'resource_id',
                fr_elem->>'product_id',
                m_elem->'site'->>'name',
                m_elem->>'station'
            ORDER BY
                barcode;
        """
        result, column_names = execute_pg_select_query(query, (clean_barcode_ids, product_type))
        if result:
            serialized_result = [serialize_row(list(row)) for row in result]
            return jsonify({
                'success': True,
                'result': serialized_result,
                'columns': column_names
            })
        else:
            return jsonify({
                'success': True,
                'result': [],
                'columns': column_names or ['barcode', 'quantity', 'product_id', 'site_name', 'station', 'target_material_id'],
                'message': 'Không tìm thấy tem đầu vào nào'
            })
    except Exception as e:
        logger.error(f"[FETCH_INPUT_BARCODES_ERROR] Lỗi tra cứu tem đầu vào: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Lỗi tra cứu: {str(e)}', 'result': [], 'columns': []})


@app.route('/api/workorders/fix-missing-collect-records', methods=['POST'])
@login_required
def api_fix_missing_collect_records():
    """
    Bổ sung các bản ghi collect_record bị thiếu vào kvmes.collect_record
    cho các tem đã sản xuất (có trong material_resource / batch) nhưng chưa lưu collect_record.
    Đồng thời cập nhật kvmes.batch.status = 2.
    """
    data = request.get_json() or {}
    work_order_id = str(data.get('work_order_id') or '').strip()
    target_barcodes = data.get('barcodes') or []
    username = str(data.get('username') or session.get('user_id') or '').strip()

    if not work_order_id:
        return jsonify({'success': False, 'message': 'Thiếu mã đơn điều động (work_order_id)'})

    try:
        # 1. Tìm các batch của đơn
        query_batch = """
            SELECT "number", status, records_id 
            FROM kvmes.batch 
            WHERE work_order = %s OR work_order = %s OR btrim(work_order) = btrim(%s)
            ORDER BY "number" ASC
        """
        b_rows, _ = execute_pg_select_query(query_batch, (work_order_id, work_order_id, work_order_id))
        patterns = []
        for b_num, b_stat, r_ids in (b_rows or []):
            for rid in (r_ids or []):
                patterns.append(f'%{rid}%')

        if not patterns:
            return jsonify({'success': False, 'message': 'Không tìm thấy dữ liệu batch của đơn điều động'})

        # 2. Tìm các material_resource của đơn chưa có trong collect_record
        query_mr = """
            SELECT 
                mr.oid,
                mr.id AS barcode,
                mr.product_id,
                mr.product_type,
                mr.quantity,
                mr.initial_quantity,
                mr.expiry_time,
                mr.created_at,
                mr.created_by,
                mr.info,
                mr.feed_records_id
            FROM kvmes.material_resource mr
            WHERE kvmes.immutable_array_to_string(mr.feed_records_id, ' ') LIKE ANY(%s)
              AND NOT EXISTS (
                  SELECT 1 FROM kvmes.collect_record cr
                  WHERE cr.resource_oid = mr.oid
              )
            ORDER BY mr.created_at ASC
        """
        mr_rows, mr_cols = execute_pg_select_query(query_mr, (patterns,))
        if not mr_rows:
            return jsonify({'success': False, 'message': 'Không có tem nào bị thiếu collect_record cho đơn này.'})

        missing_mrs = [dict(zip(mr_cols, r)) for r in mr_rows]
        if target_barcodes:
            clean_targets = {str(b).strip() for b in target_barcodes if str(b).strip()}
            missing_mrs = [m for m in missing_mrs if m['barcode'] in clean_targets]
            if not missing_mrs:
                return jsonify({'success': False, 'message': 'Các mã barcode được chọn không thuộc danh sách tem bị thiếu.'})

        # 3. Lấy thông tin trạm và work_date từ đơn hoặc collect_record hiện có
        query_wo = """
            SELECT station, reserved_date, information
            FROM kvmes.work_order
            WHERE id = %s OR id = %s OR btrim(id) = btrim(%s)
            LIMIT 1
        """
        wo_rows, _ = execute_pg_select_query(query_wo, (work_order_id, work_order_id, work_order_id))
        wo_station = wo_rows[0][0] if wo_rows else ''
        wo_reserved_date = wo_rows[0][1] if wo_rows else None

        # 4. Thực thi Transaction Insert vào kvmes.collect_record và update kvmes.batch
        with get_pg_connection() as conn:
            with conn.cursor() as cur:
                # Lấy MAX(sequence) hiện tại
                cur.execute("""
                    SELECT COALESCE(MAX(sequence), 0)
                    FROM kvmes.collect_record
                    WHERE work_order = %s OR work_order = %s OR btrim(work_order) = btrim(%s)
                """, (work_order_id, work_order_id, work_order_id))
                max_seq = cur.fetchone()[0] or 0

                # Lấy work_date và shift_group từ collect_record cũ nếu có
                cur.execute("""
                    SELECT work_date, COALESCE((detail->>'shift_group')::int, 2)
                    FROM kvmes.collect_record
                    WHERE work_order = %s OR work_order = %s OR btrim(work_order) = btrim(%s)
                    ORDER BY sequence ASC LIMIT 1
                """, (work_order_id, work_order_id, work_order_id))
                cr_ref = cur.fetchone()
                ref_work_date = cr_ref[0] if cr_ref else None
                ref_shift = cr_ref[1] if cr_ref else 2

                inserted_items = []
                now_ns = int(time.time() * 1e9)

                for mr in missing_mrs:
                    max_seq += 1
                    mr_oid = mr['oid']
                    barcode = mr['barcode']
                    info_raw = mr.get('info')
                    info_dict = info_raw if isinstance(info_raw, dict) else (json.loads(info_raw) if info_raw else {})

                    lot_number = info_dict.get('lot_number') or ''
                    prod_info = info_dict.get('production_info') or {}
                    station = prod_info.get('station') or wo_station or ''
                    creator = mr.get('created_by') or username or '026379'
                    created_at_ns = mr.get('created_at') or now_ns

                    # Xác định work_date
                    if ref_work_date:
                        work_date = ref_work_date
                    elif wo_reserved_date:
                        work_date = str(wo_reserved_date)[:10]
                    else:
                        ts_sec = created_at_ns / 1e9 if created_at_ns > 1e15 else created_at_ns
                        work_date = datetime.fromtimestamp(ts_sec, VN_TZ).strftime('%Y-%m-%d')

                    # Tạo detail JSON
                    qty_val = mr.get('quantity') or 0
                    try:
                        qty_str = str(int(float(qty_val)))
                    except Exception:
                        qty_str = str(qty_val)

                    detail_obj = {
                        "quantity": qty_str,
                        "batch_count": 0,
                        "operator_id": creator,
                        "shift_group": ref_shift,
                        "uploaded_by": ""
                    }
                    new_oid = str(uuid.uuid4())

                    # Insert collect_record
                    cur.execute("""
                        INSERT INTO kvmes.collect_record (
                            work_order, sequence, lot_number, station, resource_oid,
                            detail, created_at, oid, work_date
                        ) VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s, %s
                        )
                    """, (
                        work_order_id,
                        max_seq,
                        lot_number,
                        station,
                        mr_oid,
                        json.dumps(detail_obj),
                        created_at_ns,
                        new_oid,
                        work_date
                    ))

                    # Update kvmes.batch status = 2
                    feed_records = mr.get('feed_records_id') or []
                    if feed_records:
                        cur.execute("""
                            UPDATE kvmes.batch
                            SET status = 2, updated_at = %s, updated_by = %s
                            WHERE (work_order = %s OR work_order = %s OR btrim(work_order) = btrim(%s))
                              AND records_id && %s
                              AND status = 1
                        """, (now_ns, username or creator, work_order_id, work_order_id, work_order_id, feed_records))

                    inserted_items.append({
                        'barcode': barcode,
                        'sequence': max_seq,
                        'quantity': qty_str
                    })

                conn.commit()

        # Ghi log file hoạt động
        try:
            with open(API_LOG_FILE_PATH, "a", encoding="utf-8") as f:
                f.write(f"[{datetime.now(VN_TZ).strftime('%Y-%m-%d %H:%M:%S')}] User: {username or 'unknown'} - Action: FIX_MISSING_COLLECT - WO: {work_order_id} - Inserted: {len(inserted_items)} items: {[i['barcode'] for i in inserted_items]}\n")
        except Exception:
            pass

        return jsonify({
            'success': True,
            'message': f'Đã bổ sung thành công {len(inserted_items)} bản ghi collect_record cho đơn {work_order_id}!',
            'inserted_count': len(inserted_items),
            'inserted_items': inserted_items
        })

    except Exception as e:
        logger.error(f"Lỗi khi bổ sung collect_record: {e}", exc_info=True)
        return jsonify({
            'success': False,
            'message': f'Lỗi hệ thống khi bổ sung collect_record: {str(e)}'
        })


def fetch_output_barcodes_data(resource_id, work_order):
    """
    Truy vấn danh sách tem đầu ra (output barcodes) phát sinh từ tem vật liệu (resource_id)
    trong đơn điều động (work_order).
    Tối ưu hóa:
      1. Pre-filter feed_record bằng LIKE trên materials::text để lọc nhanh trước khi unnest JSONB.
      2. Tận dụng index batch_pkey và idx_collect_record_work_order.
    """
    raw_wo = str(work_order or '')
    clean_wo = raw_wo.strip()
    clean_res_id = str(resource_id or '').strip()

    if not clean_res_id or not clean_wo:
        return {
            'success': False,
            'message': 'Thiếu Resource ID hoặc MES ID',
            'result': [],
            'columns': []
        }

    start_time = time.time()
    try:
        query = """
            WITH matched_batches AS (
                SELECT DISTINCT
                    b.number AS batch_seq
                FROM kvmes.batch b
                JOIN kvmes.feed_record fr ON fr.id = ANY(b.records_id)
                CROSS JOIN LATERAL jsonb_array_elements(fr.materials) site_elem
                CROSS JOIN LATERAL jsonb_array_elements(site_elem->'feed_resources') elem
                WHERE (b.work_order = %s OR btrim(b.work_order) = %s)
                  AND fr.materials::text LIKE %s
                  AND elem->>'resource_id' = %s
            ),
            matched_collects AS (
                SELECT DISTINCT
                    cr.resource_oid,
                    cr.detail->>'quantity' AS original_quantity,
                    cr.lot_number AS cr_lot_number
                FROM kvmes.collect_record cr
                JOIN matched_batches mb ON mb.batch_seq = cr.sequence
                WHERE (cr.work_order = %s OR btrim(cr.work_order) = %s)
            )
            SELECT DISTINCT
                mr.id,
                mr.product_id,
                COALESCE(NULLIF(mc.original_quantity, '')::numeric, mr.quantity) AS quantity,
                mr.status,
                mr.created_at,
                COALESCE(mc.cr_lot_number, mr.info->>'lot_number') AS lot_number,
                mr.product_type,
                mr.created_by AS userno
            FROM kvmes.material_resource mr
            JOIN matched_collects mc ON mr.oid = mc.resource_oid
            ORDER BY mr.id;
        """
        like_pattern = f'%{clean_res_id}%'
        result, column_names = execute_pg_select_query(
            query,
            (clean_wo, clean_wo, like_pattern, clean_res_id, clean_wo, clean_wo)
        )

        if result:
            convert_columns = ["expiry_time", "updated_at", "created_at", "standing_time"]
            result = convert_timestamp(result, column_names, convert_columns)
            serialized_result = [serialize_row(list(row)) for row in result]
        else:
            serialized_result = []

        duration = round(time.time() - start_time, 3)
        return {
            'success': True,
            'result': serialized_result,
            'columns': column_names if result else ['id', 'product_id', 'quantity', 'status', 'created_at', 'lot_number', 'product_type', 'userno'],
            'count': len(serialized_result),
            'duration': duration,
            'message': 'Thành công' if serialized_result else 'Không tìm thấy tem đầu ra nào'
        }
    except Exception as e:
        duration = round(time.time() - start_time, 3)
        return {
            'success': False,
            'message': f'Lỗi truy vấn: {str(e)}',
            'duration': duration,
            'result': [],
            'columns': []
        }

@app.route('/api/barcodes/fetch-output-barcodes', methods=['GET', 'POST'])
@login_required
def get_output_barcode_by_barcode():
    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        resource_id = str(data.get('resource_id') or '').strip()
        work_order = str(data.get('work_order') or '').strip()
    else:
        resource_id = str(request.args.get('resource_id') or '').strip()
        work_order = str(request.args.get('work_order') or '').strip()

    if not resource_id:
        return jsonify({'success': False, 'message': 'Thiếu Resource ID'})
    if not work_order:
        return jsonify({'success': False, 'message': 'Thiếu MES ID'})

    data = fetch_output_barcodes_data(resource_id, work_order)
    return jsonify(data)

@app.route('/api/barcodes/check-transfer', methods=['POST'])
@login_required
def check_barcode_transfer():

    resource_id = request.json.get('resource_id')
    if not resource_id:
        return jsonify({'success': False, 'message': 'Thiếu Resource ID'})
    
    try:
        query = """
            SELECT
                mr.id AS barcode,
                lf.id AS from_location,
                lt.id AS to_location,
                mrt.created_at,
                mrt.created_by
            FROM kvmes.material_resource mr
            JOIN kvmes.material_resource_transaction mrt
                ON mr.oid = mrt.material_resource_oid
            LEFT JOIN kvmes.location lf 
                ON lf.oid = mrt.from_location_oid::INTEGER
            LEFT JOIN kvmes.location lt 
                ON lt.oid = mrt.to_location_oid::INTEGER
            WHERE mr.id = %s AND mrt.status = 'SUCCEEDED'
        """
        result, column_names = execute_pg_select_query(query, (resource_id,))
        if not result:
            return jsonify({'success': False, 'message': 'Không tìm thấy dữ liệu vận chuyển'})

        convert_columns = ["created_at"]
        result = convert_timestamp(result, column_names, convert_columns)
        row = dict(zip(column_names, result[0]))

        message = (
            f"Barcode {resource_id} đã được chuyển từ {row.get('from_location')} qua {row.get('to_location')}, "
            f"lúc {row.get('created_at')} bởi {row.get('created_by')}"
        )

        return jsonify({'success': True, 'message': message})
    except Exception as e:
        return jsonify({'success': False, 'message': f'Lỗi: {str(e)}'})

@app.route('/api/barcodes/check-extend-date-count', methods=['POST'])
@login_required
def check_barcode_extend_time():

    resource_id = request.json.get('resource_id')
    if not resource_id:
        return jsonify({'success': False, 'message': 'Thiếu Resource ID'})
    
    try:
        query = """
            SELECT 
                info->>'deferrals_count' AS count_extend_date,
                info->>'change_log' AS change_log
            FROM kvmes.material_resource
            WHERE id = %s;
        """
        result, column_names = execute_pg_select_query(query, (resource_id,))
        
        if not result:
            return jsonify({'success': False, 'message': 'Không tìm thấy barcode'})

        row = dict(zip(column_names, result[0]))
        count_extend = row.get('count_extend_date', '0')
        change_log_str = row.get('change_log', '[]')
        
        # Parse change_log JSON
        try:
            if isinstance(change_log_str, str):
                change_log = json.loads(change_log_str)
            else:
                change_log = change_log_str if change_log_str else []
        except json.JSONDecodeError:
            change_log = []
        
        # Build message
        if count_extend == "0" or not change_log:
            message = (
                f"Barcode {resource_id} chưa được gia hạn lần nào!\n"
                f"(Tối đa 2 lần)"
            )
        else:
            message_parts = [
                f"Barcode {resource_id} đã gia hạn {count_extend} lần!"
            ]
            
            # Add each extension detail
            for idx, log_entry in enumerate(change_log, start=1):
                updated_at = log_entry.get('updated_at')
                updated_by = log_entry.get('updated_by', 'N/A')
                
                # Convert timestamp to datetime
                if updated_at:
                    # Convert nanoseconds to datetime
                    formatted_time = convert_timestamp(updated_at)
                    message_parts.append(
                        f"Lần {idx} lúc {formatted_time} bởi {updated_by}"
                    )
            
            message_parts.append("(Tối đa 2 lần)")
            message = '\n'.join(message_parts)

        return jsonify({'success': True, 'message': message})
        
    except Exception as e:
        return jsonify({'success': False, 'message': f'Lỗi: {str(e)}'})

# ── Global Server Cache for Static MES Metadata (Departments & Stations) ──────
_DEPARTMENTS_CACHE = {
    'data': None,
    'timestamp': 0,
    'ttl': 600  # 10 minutes cache
}
_STATIONS_CACHE = {}  # {department_oid: {'data': [...], 'timestamp': ...}}
_STATIONS_CACHE_TTL = 600  # 10 minutes cache

@app.route('/api/departments', methods=['GET'])
@login_required
def get_department_list():
    """
    Lấy danh sách các phòng ban được chỉ định từ PostgreSQL (198.1.10.85).
    Chỉ lấy các department: P5300, P5400, P5500, P8300, P8400, P8500, P8700, P8800, P9100.
    """
    try:
        query = """
            SELECT id 
            FROM kvmes.department 
            WHERE id IN ('P5300', 'P5400', 'P5500', 'P8300', 'P8400', 'P8500', 'P8700', 'P8800', 'P9100')
            ORDER BY id;
        """
        rows, _ = execute_pg_select_query(query)
        normalized_data = [
            {
                'id': row[0],
                'departmentId': row[0],
                'departmentID': row[0]
            }
            for row in rows
        ]
        return jsonify({
            'error': False,
            'data': normalized_data
        })
    except Exception as e:
        logger.error(f"Lỗi truy vấn departments từ PostgreSQL: {e}")
        return jsonify({
            'error': True,
            'code': 'DATABASE_ERROR',
            'message': str(e)
        }), 500

@app.route('/api/departments/stations', methods=['POST'])
@login_required
def get_station_list_by_department():
    """
    Lấy danh sách trạm máy thuộc phòng ban từ PostgreSQL (198.1.10.85).
    Truy vấn bảng kvmes.station theo admin_department_id.
    """
    department_oid = request.json.get('department_oid', '').strip() if request.is_json and request.json else ''
    if not department_oid:
        return jsonify({'stations': []})
    
    try:
        query = """
            SELECT id 
            FROM kvmes.station 
            WHERE admin_department_id = %s 
            ORDER BY id;
        """
        rows, _ = execute_pg_select_query(query, (department_oid,))
        stations = [
            {
                'id': row[0],
                'ID': row[0],
                'name': row[0]
            }
            for row in rows
        ]
        return jsonify({'stations': stations})
    except Exception as e:
        logger.error(f"Lỗi truy vấn stations cho department '{department_oid}' từ PostgreSQL: {e}")
        return jsonify({
            'error': True,
            'message': f"Lỗi truy vấn cơ sở dữ liệu: {str(e)}",
            'stations': []
        }), 500

def _build_active_work_order_filter(station: str, department: str):
    """Tạo điều kiện WHERE và tham số thống nhất cho danh sách đơn điều động đang hoạt động theo MESAGE."""
    station_candidates = []
    if station:
        for cand in (
            station,
            f"KV-{station}" if not station.startswith('KV-') else None,
            f"KV-{department}-{station}" if department and not station.startswith(f"KV-{department}-") else None,
            f"{department}-{station}" if department and not station.startswith(f"{department}-") else None,
        ):
            if cand and cand not in station_candidates:
                station_candidates.append(cand)
        where_target = "wo.station = ANY(%s)"
        params = [station_candidates]
    else:
        where_target = "(wo.department_id = %s OR wo.department_id ILIKE %s)"
        params = [department, department]

    where_sql = f"""
        {where_target}
          AND wo.reserved_date >= ((NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date - 9)
          AND wo.status IN (0, 1, 2, 5)
    """
    order_sql = """
        ORDER BY
            CASE wo.status
                WHEN 1 THEN 1
                WHEN 2 THEN 2
                WHEN 0 THEN 3
                WHEN 5 THEN 4
                ELSE 5
            END,
            wo.recipe_id ASC,
            wo.reserved_date,
            wo.reserved_sequence
    """
    return station_candidates, where_sql, order_sql, tuple(params)


def _validate_recipe_config_entries(recipe_id, rpd_oid, rpd_configs_str, station, station_candidates):
    """Kiểm tra cấu hình công thức một lần cho mỗi recipe_id và trả về lỗi chung cùng lỗi trạm."""
    base_errors = []
    station_error = None
    if not rpd_oid or not rpd_configs_str:
        base_errors.append(f"Không tìm thấy cấu hình Recipe '{recipe_id}' trong recipe_process_definition")
        return base_errors, station_error

    try:
        configs = json.loads(rpd_configs_str)
        if not isinstance(configs, list) or len(configs) == 0:
            base_errors.append("Cấu hình configs của Recipe bị rỗng")
            return base_errors, station_error

        cfg0 = configs[0]
        cfg_stations = cfg0.get('stations', [])
        if cfg_stations and not any(cand in cfg_stations for cand in station_candidates):
            if not any(station in s or s in station for s in cfg_stations):
                station_error = f"Máy {station} không thuộc trạm hợp lệ của Recipe ({', '.join(cfg_stations)})"

        for step in cfg0.get('steps', []):
            for mat in step.get('materials', []):
                val = mat.get('value')
                if isinstance(val, dict) and val.get('mid') == "":
                    mat_name = mat.get('name', 'N/A')
                    mat_site = mat.get('site', '')
                    base_errors.append(f"Vật liệu {mat_name} ({mat_site}): Định lượng 'mid' bị rỗng (\"\") gây lỗi crash MES decimal")
    except Exception as parse_err:
        base_errors.append(f"Lỗi cú pháp JSON configs: {str(parse_err)}")

    return base_errors, station_error


def _evaluate_work_order_errors(wo_rows, station, department, station_candidates, cursor):
    """Kiểm tra lỗi cho danh sách work order đã tải, truy vấn và parse recipe_process_definition theo distinct recipe_id."""
    recipe_ids = list(dict.fromkeys(str(r[1] or '').strip() for r in wo_rows if r[1]))
    recipe_cache = {}
    if recipe_ids:
        cursor.execute("""
            SELECT DISTINCT ON (recipe_id)
                recipe_id,
                oid::text AS rpd_oid,
                configs::text AS rpd_configs
            FROM kvmes.recipe_process_definition
            WHERE recipe_id = ANY(%s)
            ORDER BY recipe_id, oid;
        """, (recipe_ids,))
        for r_id, rpd_oid, rpd_configs_str in cursor.fetchall():
            r_key = str(r_id or '').strip()
            recipe_cache[r_key] = _validate_recipe_config_entries(
                r_key, rpd_oid, rpd_configs_str, station, station_candidates
            )

    errors_by_wo = {}
    error_wo_ids = []
    details = []
    station_upper = station.upper()
    dept_is_p9100 = (department == 'P9100' or 'P9100' in station_upper or station_upper.startswith('KV-P9100-'))

    for r in wo_rows:
        wo_id = str(r[0]).strip()
        recipe_id = str(r[1] or '').strip()
        status_val = r[2]
        abnormality = r[5]
        wo_dept = str(r[6] or '').strip()

        errs = []
        if abnormality != 0:
            errs.append(f"Đơn điều động bị đánh dấu bất thường (abnormality={abnormality})")

        if recipe_id in recipe_cache:
            base_errors, station_error = recipe_cache[recipe_id]
        else:
            base_errors = [f"Không tìm thấy cấu hình Recipe '{recipe_id}' trong recipe_process_definition"]
            station_error = None

        if station_error and not (dept_is_p9100 or wo_dept == 'P9100'):
            errs.append(station_error)
        errs.extend(base_errors)

        if errs:
            errors_by_wo[wo_id] = errs
            if wo_id not in error_wo_ids:
                error_wo_ids.append(wo_id)
            details.append({
                'work_order_id': wo_id,
                'recipe_id': recipe_id,
                'status': status_val,
                'errors': errs
            })

    return {
        'success': True,
        'station': station,
        'has_error': len(error_wo_ids) > 0,
        'error_count': len(error_wo_ids),
        'error_work_order_ids': error_wo_ids,
        'errors_by_work_order': errors_by_wo,
        'details': details
    }


@app.route('/api/work-orders/get-active-list', methods=['POST'])
@login_required
def get_active_work_order_list():
    data = request.get_json(silent=True) or {}
    station = data.get('station', '').strip()
    department = data.get('department', '').strip()
    include_errors = bool(data.get('include_errors'))
    
    if not station and not department:
        empty_resp = {'columns': [], 'result': [], 'success': True}
        if include_errors:
            empty_resp['error_check'] = {
                'success': True,
                'station': station,
                'has_error': False,
                'error_count': 0,
                'error_work_order_ids': [],
                'errors_by_work_order': {},
                'details': []
            }
        return jsonify(empty_resp)
    
    station_candidates, where_sql, order_sql, params = _build_active_work_order_filter(station, department)

    query = f"""
        SELECT 
            TRIM(wo.id) AS id,
            wo.recipe_id,
            COALESCE(wo.information->>'product_id', '') AS product_id,
            COALESCE(wo.information->>'product_type', '') AS product_type,
            COALESCE(wo.information->'plan_quantity'->>'plan_quantity', '0') AS plan_quantity,
            wo.status,
            wo.reserved_date::text AS reserved_date,
            COALESCE((wo.information->>'abnormality')::int, 0) AS abnormality,
            COALESCE(wo.department_id, '') AS department_id
        FROM kvmes.work_order wo
        WHERE {where_sql}
        {order_sql};
    """
    
    try:
        collected_map = {}
        error_check = None
        with get_pg_connection() as conn:
            cur = conn.cursor()
            cur.execute(query, params)
            result = cur.fetchall()

            wo_ids = [str(r[0]).strip() for r in result if r[0]]
            if wo_ids:
                try:
                    cr_query = """
                        SELECT btrim(work_order), COALESCE(sum(COALESCE((detail->>'quantity')::numeric, 1)), 0)
                        FROM kvmes.collect_record
                        WHERE btrim(work_order) = ANY(%s)
                        GROUP BY btrim(work_order);
                    """
                    cur.execute(cr_query, (wo_ids,))
                    for cr in cur.fetchall():
                        wo_key = str(cr[0]).strip()
                        qty_val = cr[1]
                        collected_map[wo_key] = str(int(qty_val)) if float(qty_val).is_integer() else f"{qty_val:.2f}".rstrip('0').rstrip('.')
                except Exception as cr_err:
                    logger.warning(f"Error fetching collect quantities: {cr_err}")

            if include_errors:
                wo_rows_for_err = [(r[0], r[1], r[5], r[2], r[3], r[7], r[8]) for r in result]
                error_check = _evaluate_work_order_errors(
                    wo_rows_for_err, station, department, station_candidates, cur
                )
            cur.close()

        columns = [
            'id', 'recipe_id', 'product_id', 'product_type',
            'plan_quantity', 'collected_quantity', 'status',
            'reserved_date'
        ]
        result_rows = []
        for r in result:
            wo_id = str(r[0]).strip()
            recipe_id = str(r[1] or '').strip()
            product_id = str(r[2] or '').strip()
            product_type = str(r[3] or '').strip()
            plan_qty = str(r[4] or '0').strip()
            collected_qty = str(collected_map.get(wo_id, '0'))
            status_val = r[5]
            res_date = str(r[6] or '').strip()

            result_rows.append([
                wo_id, recipe_id, product_id, product_type,
                plan_qty, collected_qty, status_val, res_date
            ])

        # Guaranteed Python sort: status 1, 2, 0, 5, others; sub-sort by recipe_id ASC
        status_priority = {1: 1, 2: 2, 0: 3, 5: 4}
        def sort_key(row):
            prio = status_priority.get(row[6], 5)
            recipe_id = str(row[1] or '').strip().upper()
            reserved_date = str(row[7] or '').strip()
            return (prio, recipe_id, reserved_date)

        result_rows.sort(key=sort_key)

        resp_payload = {
            'columns': columns,
            'result': result_rows,
            'success': True
        }
        if include_errors:
            resp_payload['error_check'] = error_check
        return jsonify(resp_payload)
    except Exception as e:
        logger.error(f"Error getting active work orders: {e}")
        return jsonify({'columns': [], 'result': [], 'success': False, 'error': str(e)})


@app.route('/api/work-orders/check-errors', methods=['POST'])
@login_required
def check_work_orders_errors():
    data = request.get_json(silent=True) or {}
    station = data.get('station', '').strip()
    department = data.get('department', '').strip()

    if not station and not department:
        return jsonify({
            'success': True,
            'station': station,
            'has_error': False,
            'error_count': 0,
            'error_work_order_ids': [],
            'errors_by_work_order': {},
            'details': []
        })

    station_candidates, where_sql, order_sql, params = _build_active_work_order_filter(station, department)

    query = f"""
        SELECT 
            TRIM(wo.id) AS id,
            wo.recipe_id,
            wo.status,
            COALESCE(wo.information->>'product_id', '') AS product_id,
            COALESCE(wo.information->>'product_type', '') AS product_type,
            COALESCE((wo.information->>'abnormality')::int, 0) AS abnormality,
            COALESCE(wo.department_id, '') AS department_id
        FROM kvmes.work_order wo
        WHERE {where_sql}
        {order_sql};
    """

    try:
        with get_pg_connection() as conn:
            cur = conn.cursor()
            cur.execute(query, params)
            rows = cur.fetchall()
            payload = _evaluate_work_order_errors(rows, station, department, station_candidates, cur)
            cur.close()
        return jsonify(payload)
    except Exception as e:
        logger.error(f"Error checking work order errors: {e}")
        return jsonify({
            'success': False,
            'error': str(e),
            'has_error': False,
            'error_count': 0,
            'error_work_order_ids': [],
            'errors_by_work_order': {},
            'details': []
        })


@app.route('/api/stations/input-data-validation', methods=['POST'])
@login_required
def input_data_validation_by_station():
    
    recipe_id = request.json.get('recipe_id', '').strip()
    station = request.json.get('station', '').strip()
    
    if not recipe_id or not station:
        return jsonify({'success': False, 'message': 'Thiếu thông tin'})
    
    try:
        # Get recipe configs
        recipe_query = """
            SELECT oid, recipe_id, name, type, configs, product_id, product_type, limitary_hour
            FROM kvmes.recipe_process_definition
            WHERE recipe_id = %s
        """

        recipe_result, recipe_columns = execute_pg_select_query(recipe_query, (recipe_id,))
        
        if not recipe_result:
            return jsonify({'success': False, 'message': 'Không tìm thấy recipe'})
        
        # Select best recipe row matching station, or fallback to PRODUCE type
        selected_row = None
        for row in recipe_result:
            cfg = row[recipe_columns.index('configs')]
            if isinstance(cfg, str):
                try:
                    cfg_data = json.loads(cfg)
                except Exception:
                    cfg_data = []
            else:
                cfg_data = cfg

            if isinstance(cfg_data, list):
                for c in cfg_data:
                    if isinstance(c, dict) and station in c.get('stations', []):
                        selected_row = row
                        break
            elif isinstance(cfg_data, dict):
                if station in cfg_data.get('stations', []):
                    selected_row = row

            if selected_row:
                break

        if not selected_row:
            type_idx = recipe_columns.index('type')
            produce_rows = [r for r in recipe_result if r[type_idx] == 'PRODUCE']
            selected_row = produce_rows[0] if produce_rows else recipe_result[0]

        recipe_configs = selected_row[recipe_columns.index('configs')]
        
        # Parse configs to get materials from steps
        recipe_materials = []
        if recipe_configs:
            try:
                if isinstance(recipe_configs, str):
                    configs_data = json.loads(recipe_configs)
                else:
                    configs_data = recipe_configs
                
                if isinstance(configs_data, list):
                    for cfg in configs_data:
                        steps = cfg.get('steps', []) if isinstance(cfg, dict) else []
                        for step in steps:
                            materials = step.get('materials', []) if isinstance(step, dict) else []
                            for mat in materials:
                                val_obj = mat.get('value', {}) if isinstance(mat.get('value'), dict) else {}
                                mid = val_obj.get('mid')
                                unit = val_obj.get('unit', '')
                                recipe_materials.append({
                                    'name': mat.get('name', ''),
                                    'site': mat.get('site', ''),
                                    'mid': mid,
                                    'unit': unit
                                })
                elif isinstance(configs_data, dict):
                    for step in configs_data.get('steps', []):
                        for mat in step.get('materials', []):
                            val_obj = mat.get('value', {}) if isinstance(mat.get('value'), dict) else {}
                            recipe_materials.append({
                                'name': mat.get('name', ''),
                                'site': mat.get('site', ''),
                                'mid': val_obj.get('mid'),
                                'unit': val_obj.get('unit', '')
                            })
                    for mat in configs_data.get('materials', []):
                        val_obj = mat.get('value', {}) if isinstance(mat.get('value'), dict) else {}
                        recipe_materials.append({
                            'name': mat.get('name', ''),
                            'site': mat.get('site', ''),
                            'mid': val_obj.get('mid'),
                            'unit': val_obj.get('unit', '')
                        })
            except Exception as e:
                return jsonify({'success': False, 'message': f'Lỗi parse configs: {str(e)}'})
            
        # Get site_view data
        site_query = """
            SELECT station, name, content, updated_at, updated_by
            FROM kvmes.site_view
            WHERE station = %s
        """
        site_result, site_columns = execute_pg_select_query(site_query, (station,))
        
        site_materials = []
        for row in site_result:
            row_dict = dict(zip(site_columns, row))
            name = row_dict.get('name', '')
            content = row_dict.get('content', '')
            
            if content:
                try:
                    if isinstance(content, str):
                        content_data = json.loads(content)
                    else:
                        content_data = content
                    
                    slot = content_data.get('slot', {}) if isinstance(content_data, dict) else {}
                    material = slot.get('material', {}) if isinstance(slot, dict) else {}
                    material_obj = material.get('material', {}) if isinstance(material, dict) else {}
                    
                    material_id = material_obj.get('id', '')
                    resource_id = material.get('resource_id', '')
                    slot_qty = material.get('quantity')
                    
                    if material_id or resource_id:
                        site_materials.append({
                            'name': name,
                            'id': material_id,
                            'barcode': resource_id,
                            'quantity': slot_qty
                        })

                    # Support container format (e.g. for MIXER, OPENMILL, PLYBELT)
                    container = content_data.get('container', []) if isinstance(content_data, dict) else []
                    if isinstance(container, list):
                        for c_item in container:
                            if isinstance(c_item, dict):
                                c_mat = c_item.get('material', {}) if isinstance(c_item.get('material'), dict) else c_item
                                c_mat_obj = c_mat.get('material', {}) if isinstance(c_mat.get('material'), dict) else {}
                                c_mat_id = c_mat_obj.get('id', '') or c_mat.get('id', '')
                                c_res_id = c_mat.get('resource_id', '') or c_item.get('resource_id', '')
                                c_qty = c_mat.get('quantity') or c_item.get('quantity')
                                if c_mat_id or c_res_id:
                                    site_materials.append({
                                        'name': name,
                                        'id': c_mat_id,
                                        'barcode': c_res_id,
                                        'quantity': c_qty
                                    })
                except Exception as e:
                    continue

        # Query substitution mappings for recipe materials
        unique_mat_names = list({m['name'].strip().upper() for m in recipe_materials if m.get('name')})
        sub_map = {}
        if unique_mat_names:
            try:
                sub_query = """
                    SELECT UPPER(TRIM(id)), substitutions
                    FROM kvmes.substitution_mapping
                    WHERE UPPER(TRIM(id)) = ANY(%s)
                """
                sub_res, sub_cols = execute_pg_select_query(sub_query, (unique_mat_names,))
                for row in sub_res:
                    orig_id = row[0]
                    subs = row[1]
                    if isinstance(subs, str):
                        try:
                            subs = json.loads(subs)
                        except Exception:
                            subs = []
                    if isinstance(subs, list):
                        allowed_ids = set()
                        for s in subs:
                            if isinstance(s, dict) and s.get('ID'):
                                allowed_ids.add(str(s['ID']).strip().upper())
                        sub_map[orig_id] = allowed_ids
            except Exception as e:
                sub_map = {}

        # Compare and match: allow MULTIPLE barcodes per site (e.g. CONTAINER)
        comparison_result = []
        for recipe_mat in recipe_materials:
            recipe_name = recipe_mat['name']
            recipe_site = recipe_mat['site']
            recipe_mid = recipe_mat.get('mid')
            recipe_unit = recipe_mat.get('unit', '')
            
            matching_site_mats = [sm for sm in site_materials if sm['name'] == recipe_site]
            
            if matching_site_mats:
                for site_mat in matching_site_mats:
                    site_id_str = (site_mat['id'] or '').strip()
                    recipe_name_str = (recipe_name or '').strip()

                    is_exact_match = (recipe_name_str.upper() == site_id_str.upper()) if (recipe_name_str and site_id_str) else False
                    is_substitute_match = False
                    if not is_exact_match and recipe_name_str and site_id_str:
                        allowed_subs = sub_map.get(recipe_name_str.upper(), set())
                        if site_id_str.upper() in allowed_subs:
                            is_substitute_match = True

                    is_match = is_exact_match or is_substitute_match

                    comparison_result.append([
                        recipe_site,           # 0
                        recipe_name,           # 1
                        site_mat['id'],        # 2
                        site_mat['barcode'],   # 3
                        is_match,              # 4
                        None,                  # 5: expiry_time
                        site_mat.get('quantity'), # 6: quantity (site_view fallback)
                        recipe_mid,            # 7: mid (hao dùng)
                        recipe_unit,           # 8: unit
                        is_substitute_match    # 9: is_substitute
                    ])
            else:
                comparison_result.append([
                    recipe_site,    # 0
                    recipe_name,    # 1
                    None,           # 2
                    None,           # 3
                    False,          # 4
                    None,           # 5: expiry_time
                    None,           # 6: quantity
                    recipe_mid,     # 7: mid (hao dùng)
                    recipe_unit,    # 8: unit
                    False           # 9: is_substitute
                ])
        
        # Get expiry_time for each barcode
        for item in comparison_result:
            site_barcode = item[3]  # index 3 is site_barcode
            if site_barcode:
                expiry_query = """
                    SELECT expiry_time, quantity
                    FROM kvmes.material_resource
                    WHERE id = %s
                """
                expiry_result, expiry_columns = execute_pg_select_query(expiry_query, (site_barcode,))
                
                if expiry_result and len(expiry_result) > 0:
                    item[5] = expiry_result[0][0]  # expiry_time
                    mr_qty = expiry_result[0][1]   # quantity from material_resource
                    if (mr_qty is None or float(mr_qty) <= 0) and item[6] is not None:
                        try:
                            item[6] = float(item[6])
                        except (ValueError, TypeError):
                            item[6] = mr_qty
                    else:
                        item[6] = mr_qty
        
        # Convert timestamp columns (expiry_time is at index 5)
        column_names = ['site', 'recipe_name', 'site_id', 'site_barcode', 'match', 'expiry_time', 'quantity', 'mid', 'unit', 'is_substitute']
        convert_columns = ['expiry_time']
        comparison_result = convert_timestamp(comparison_result, column_names, convert_columns)
        
        # Serialize the result
        serialized_result = [serialize_row(list(row)) for row in comparison_result]
        
        # Rebuild as list of dictionaries
        final_result = []
        for row in serialized_result:
            final_result.append({
                'site': row[0],
                'recipe_name': row[1],
                'site_id': row[2],
                'site_barcode': row[3],
                'match': row[4],
                'expiry_time': row[5],
                'quantity': row[6],
                'mid': row[7],
                'unit': row[8],
                'usage': row[7],
                'hao_dung': row[7],
                'is_substitute': row[9] if len(row) > 9 else False,
                'substituted': row[9] if len(row) > 9 else False
            })
        
        return jsonify({
            'success': True,
            'result': final_result
        })
        
    except Exception as e:
        return jsonify({'success': False, 'message': f'Lỗi: {str(e)}'})
    
@app.route('/api/barcodes/get-reprint-list', methods=['POST'])
@login_required
def get_reprint_barcode_list():
    payload = request.get_json(silent=True) or {}
    from_date = (payload.get('from_date') or '').strip()
    to_date = (payload.get('to_date') or '').strip()

    if not from_date or not to_date:
        return jsonify({'result': [], 'columns': []})

    try:
        start_dt = datetime.strptime(from_date[:10], '%Y-%m-%d').replace(tzinfo=VN_TZ)
        end_dt = datetime.strptime(to_date[:10], '%Y-%m-%d').replace(tzinfo=VN_TZ)
        if end_dt <= start_dt:
            end_dt = start_dt + timedelta(days=1)
        start_ns = int(start_dt.timestamp() * 1_000_000_000)
        end_ns = int(end_dt.timestamp() * 1_000_000_000)

        query = """
            SELECT
                oid::text       AS "ID",
                id              AS "resourceID",
                quantity        AS "quantity",
                status          AS "status",
                reprint_reason  AS "reprintReason",
                created_at      AS "createdAt",
                created_by      AS "createdBy",
                product_type    AS "productType"
            FROM kvmes.material_resource
            WHERE reprint_reason IS NOT NULL
              AND reprint_reason <> 0
              AND created_at >= %s
              AND created_at < %s
            ORDER BY created_at DESC;
        """

        result, columns = execute_pg_select_query(query, (start_ns, end_ns))
        if not result:
            return jsonify({'result': [], 'columns': columns or []})

        result = convert_timestamp(result, columns, ['createdAt'])
        serialized_result = [serialize_row(list(row)) for row in result]
        return jsonify({
            'result': serialized_result,
            'columns': columns
        })

    except Exception as e:
        return jsonify({
            'error': True,
            'code': 'INTERNAL_ERROR',
            'message': str(e)
        }), 500

@app.route('/api/get-qc-data-by-date', methods=['POST'])
@login_required
def get_qc_data_by_date():

    from_date  = request.json.get('fromDate', '').strip()
    to_date    = request.json.get('toDate', '').strip()
    # product_id = request.json.get('product_id', '').strip()

    if not from_date or not to_date:
        return jsonify({'success': False, 'message': 'Vui lòng chọn khoảng ngày'})

    try:
        params = [from_date, to_date]

        query = """
            SELECT
                mr.id                           AS barcode,
                mr.product_id                   AS mstp,
                dr.code                         AS code,
                dr.is_good                      AS is_good,
                dr.created_at                   AS created_at,
                dr.created_by                   AS created_by
            FROM kvmes.defective_records dr
            JOIN kvmes.material_resource mr
                ON dr.resource_oid = mr.oid
            WHERE dr.created_at >= EXTRACT(EPOCH FROM (%s::date::timestamp AT TIME ZONE 'Asia/Ho_Chi_Minh')) * 1000000000
            AND dr.created_at <  EXTRACT(EPOCH FROM ((%s::date + INTERVAL '1 day')::timestamp AT TIME ZONE 'Asia/Ho_Chi_Minh')) * 1000000000
            ORDER BY dr.created_at DESC;
        """

        result, column_names = execute_pg_select_query(query, tuple(params))
        if result:
            convert_columns = ['created_at']
            result = convert_timestamp(result, column_names, convert_columns)
            serialized_result = [serialize_row(list(row)) for row in result]
            return jsonify({
                'success': True,
                'result': serialized_result,
                'columns': column_names
            })
        else:
            return jsonify({
                'success': True,
                'result': [],
                'columns': column_names
            })

    except Exception as e:
        return jsonify({'success': False, 'message': f'Lỗi: {str(e)}'})
    
@app.route('/api/barcodes/get-substitutions-list', methods=['POST'])
@login_required
def search_substitutions():
    
    keyword = request.json.get('keyword', '').strip()
    if not keyword:
        return jsonify({'result': [], 'columns': []})
    
    query = """
        SELECT id, substitutions, updated_at, updated_by
	    FROM kvmes.substitution_mapping
        WHERE id ILIKE %s
        LIMIT 100;
    """
    result, column_names = execute_pg_select_query(query, (f"%{keyword}%",))
    if result:
        convert_columns = ["updated_at"]
        result = convert_timestamp(result, column_names, convert_columns)
        serialized_result = [serialize_row(list(row)) for row in result]
        return jsonify({
            'success': True,
            'result': serialized_result,
            'columns': column_names
        })
    else:
        return jsonify({
            'success': True,
            'result': [],
            'columns': column_names
        })

@app.route('/api/barcodes/material-transfer', methods=['POST'])
@app.route('/api/material-transfer', methods=['POST'])
@login_required
def get_material_transfer():
    columns_default = [
        'id', 'from_location_oid', 'to_location_oid', 'status',
        'product_id', 'product_type', 'quantity', 'transaction_time',
        'created_at', 'created_by', 'material_resource_oid'
    ]
    data = request.get_json(silent=True) or {}
    keyword = (data.get('keyword') or data.get('barcode') or '').strip()
    label_data = data.get('label_data')
    plant = (data.get('plant') or data.get('branch') or 'KV2').strip().upper()
    query_exec_fn = execute_pg_kv1_select_query if plant == 'KV1' else execute_pg_select_query

    # 1. Trường hợp tra cứu qua thông tin nhận diện trên tem
    if label_data and (label_data.get('is_label') or any(label_data.get(k) for k in ('station', 'product_id', 'lot_number', 'quantity', 'barcode'))):
        mr_result, mr_columns = query_material_resource_by_label_fields(label_data, query_fn=query_exec_fn)
        if mr_result:
            id_idx = mr_columns.index('id')
            oid_idx = mr_columns.index('oid')
            resolved_bc = mr_result[0][id_idx]
            matched_oids = [r[oid_idx] for r in mr_result if r[oid_idx]]
            if matched_oids:
                query = """
                    SELECT 
                        mr.id,
                        mrt.from_location_oid,
                        mrt.to_location_oid,
                        mrt.status,
                        mr.product_id,
                        mr.product_type,
                        mr.quantity,
                        mrt.transaction_time,
                        mrt.created_at,
                        mrt.created_by,
                        mrt.material_resource_oid
                    FROM kvmes.material_resource mr
                    JOIN kvmes.material_resource_transaction mrt 
                        ON mr.oid = mrt.material_resource_oid
                    WHERE mr.oid = ANY(%s)
                    ORDER BY mrt.transaction_time DESC, mrt.created_at DESC
                    LIMIT 100;
                """
                try:
                    result, column_names = query_exec_fn(query, (matched_oids,))
                    if result:
                        convert_columns = ["transaction_time", "created_at"]
                        result = convert_timestamp(result, column_names, convert_columns)
                        serialized_result = [serialize_row(list(row), column_names) for row in result]
                        return jsonify({
                            'success': True,
                            'result': serialized_result,
                            'columns': column_names,
                            'resolved_barcode': resolved_bc
                        })
                except Exception as e:
                    logger.error(f"Error fetching material transfer by label: {e}")
            return jsonify({
                'success': True,
                'result': [],
                'columns': columns_default,
                'resolved_barcode': resolved_bc
            })
        else:
            return jsonify({
                'success': True,
                'result': [],
                'columns': columns_default,
                'resolved_barcode': None
            })

    # 2. Trường hợp tra cứu Barcode trực tiếp thông thường
    if not keyword:
        return jsonify({'success': True, 'result': [], 'columns': columns_default})
    
    # Escape SQL ILIKE pattern wildcards so literal %, _, \ are treated literally
    clean_keyword = keyword.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    
    query = """
        SELECT 
            mr.id,
            mrt.from_location_oid,
            mrt.to_location_oid,
            mrt.status,
            mr.product_id,
            mr.product_type,
            mr.quantity,
            mrt.transaction_time,
            mrt.created_at,
            mrt.created_by,
            mrt.material_resource_oid
        FROM kvmes.material_resource mr
        JOIN kvmes.material_resource_transaction mrt 
            ON mr.oid = mrt.material_resource_oid
        WHERE mr.id ILIKE %s
        ORDER BY mrt.transaction_time DESC, mrt.created_at DESC
        LIMIT 100;
    """
    try:
        result, column_names = query_exec_fn(query, (f"%{clean_keyword}%",))
        resolved_id = None

        if not result and len(keyword) >= 8:
            for cand in get_ocr_barcode_variants(keyword):
                clean_cand = cand.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
                cand_res, cand_cols = query_exec_fn(query, (f"%{clean_cand}%",))
                if cand_res:
                    result = cand_res
                    column_names = cand_cols
                    resolved_id = cand
                    break

        if result:
            convert_columns = ["transaction_time", "created_at"]
            result = convert_timestamp(result, column_names, convert_columns)
            serialized_result = [serialize_row(list(row), column_names) for row in result]
            return jsonify({
                'success': True,
                'result': serialized_result,
                'columns': column_names,
                'resolved_barcode': resolved_id
            })
        else:
            return jsonify({
                'success': True,
                'result': [],
                'columns': column_names,
                'resolved_barcode': None
            })
    except Exception as e:
        logger.error(f"Error fetching material transfer: {e}")
        return jsonify({'success': False, 'message': f'Lỗi truy vấn: {str(e)}'}), 500


@app.route('/api/material-transfer/failed', methods=['GET', 'POST'])
@login_required
def api_material_transfer_failed():
    """Lấy danh sách các giao dịch chuyển kho có trạng thái FAILED từ kvmes.material_resource_transaction (join kvmes.material_resource)."""
    columns_default = [
        'id', 'from_location_oid', 'to_location_oid', 'status',
        'product_id', 'product_type', 'quantity', 'transaction_time',
        'created_at', 'created_by', 'material_resource_oid'
    ]
    data = request.get_json(silent=True) or {}
    plant = (data.get('plant') or request.args.get('plant') or 'KV2').strip().upper()
    query_exec_fn = execute_pg_kv1_select_query if plant == 'KV1' else execute_pg_select_query
    try:
        query = """
            SELECT 
                COALESCE(mr.id, '-') AS id,
                mrt.from_location_oid,
                mrt.to_location_oid,
                mrt.status,
                COALESCE(mr.product_id, '-') AS product_id,
                COALESCE(mr.product_type, '-') AS product_type,
                COALESCE(mr.quantity, 0) AS quantity,
                mrt.transaction_time,
                mrt.created_at,
                mrt.created_by,
                mrt.material_resource_oid
            FROM kvmes.material_resource_transaction mrt
            LEFT JOIN kvmes.material_resource mr 
                ON mr.oid = mrt.material_resource_oid
            WHERE UPPER(TRIM(mrt.status)) = 'FAILED'
            ORDER BY mrt.created_at DESC;
        """
        result, column_names = query_exec_fn(query)
        if result:
            convert_columns = ["transaction_time", "created_at"]
            result = convert_timestamp(result, column_names, convert_columns)
            serialized_result = [serialize_row(list(row), column_names) for row in result]
            return jsonify({
                'success': True,
                'result': serialized_result,
                'columns': column_names or columns_default,
                'total': len(serialized_result)
            })
        else:
            return jsonify({
                'success': True,
                'result': [],
                'columns': columns_default,
                'total': 0
            })
    except Exception as e:
        logger.error(f"Error fetching failed material transfers: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Lỗi truy vấn giao dịch FAILED: {str(e)}'}), 500


@app.route('/api/material-transfer/retry-failed', methods=['POST'])
@login_required
def retry_failed_material_transfer():
    data = request.get_json(silent=True) or {}
    plant = (data.get('plant') or 'KV2').strip().upper()
    conn_getter = get_pg_kv1_connection if plant == 'KV1' else get_pg_connection
    oid = (data.get('material_resource_oid') or '').strip()
    quantity_val = data.get('quantity')
    if not oid:
        return jsonify({'success': False, 'message': 'Thiếu mã material_resource_oid'}), 400

    query_mrt = """
        UPDATE kvmes.material_resource_transaction
        SET status = 'PREPARED'
        WHERE material_resource_oid = %s AND UPPER(TRIM(status)) = 'FAILED';
    """

    if quantity_val is not None and str(quantity_val).strip() not in ('', '-'):
        try:
            clean_qty = float(str(quantity_val).replace(',', ''))
            query_mr = """
                UPDATE kvmes.material_resource
                SET initial_quantity = %s
                WHERE oid = %s;
            """
            mr_params = (clean_qty, oid)
        except (ValueError, TypeError):
            query_mr = """
                UPDATE kvmes.material_resource
                SET initial_quantity = quantity
                WHERE oid = %s;
            """
            mr_params = (oid,)
    else:
        query_mr = """
            UPDATE kvmes.material_resource
            SET initial_quantity = quantity
            WHERE oid = %s;
        """
        mr_params = (oid,)

    try:
        with get_pg_connection() as conn:
            with conn.cursor() as cur:
                # 1. Update status trong kvmes.material_resource_transaction sang PREPARED
                cur.execute(query_mrt, (oid,))
                updated_mrt_count = cur.rowcount

                # 2. Update initial_quantity = quantity trong kvmes.material_resource
                cur.execute(query_mr, mr_params)
                updated_mr_count = cur.rowcount
            conn.commit()

        logger.info(f"Updated status to PREPARED (mrt={updated_mrt_count}) and initial_quantity=quantity (mr={updated_mr_count}) for oid={oid}")
        return jsonify({
            'success': True,
            'message': f'Đã cập nhật trạng thái sang PREPARED và initial_quantity thành công',
            'updated_count': updated_mrt_count,
            'updated_mr_count': updated_mr_count,
            'material_resource_oid': oid,
            'new_status': 'PREPARED'
        })
    except Exception as e:
        logger.error(f"Error updating material transfer status for oid={oid}: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Lỗi cập nhật CSDL: {str(e)}'}), 500
    
@app.route('/api/recipes/fetch-work-orders', methods=['POST'])
@login_required
def fetch_work_order_by_recipe():
    
    recipe_id = request.json.get('recipe_id')
    if not recipe_id:
        return jsonify({'success': False, 'message': 'Thiếu Recipe ID'})
    
    try:
        if '%' in recipe_id:
            query = """
                SELECT  id AS work_order, recipe_id, status, station, 
                        reserved_date::text AS reserved_date, 
                        updated_at, updated_by, created_at, created_by,
                        information, department_id, reserved_sequence,
                        process_name, process_type
                FROM kvmes.work_order
                WHERE recipe_id LIKE %s
                ORDER BY reserved_date DESC
                LIMIT 100;
            """
        else:
            query = """
                SELECT  id AS work_order, recipe_id, status, station, 
                        reserved_date::text AS reserved_date, 
                        updated_at, updated_by, created_at, created_by,
                        information, department_id, reserved_sequence,
                        process_name, process_type
                FROM kvmes.work_order
                WHERE recipe_id = %s
                ORDER BY reserved_date DESC
                LIMIT 100;
            """
        
        result, column_names = execute_pg_select_query(query, (recipe_id, ))
        if result:       
            convert_columns = ["updated_at", "created_at"]
            result = convert_timestamp(result, column_names, convert_columns)
            serialized_result = [serialize_row(list(row)) for row in result]
            return jsonify({
                'success': True,
                'result': serialized_result,
                'columns': column_names
            })
        else:
            return jsonify({
                'success': True,
                'result': [],
                'columns': column_names, 
                'message': 'Không tìm thấy mã MES'
            })
    
    except Exception as e:
        return jsonify({'success': False, 'message': f'Lỗi: {str(e)}'})

@app.route('/api/recipes/fetch-commit-gitlab', methods=['POST'])
@login_required
def fetch_commit_gitlab():
    recipe_id = request.json.get('recipe_id', '').strip()
    product_type = request.json.get('product_type', '').strip()

    if not recipe_id or not product_type:
        return jsonify({'success': False, 'message': 'Thiếu recipe_id hoặc product_type'})

    project_id = get_gitlab_project_id(product_type)
    session['current_gitlab_project_id'] = project_id

    now = time.time()
    rec_neg_key = (project_id, recipe_id)
    yaml_neg_key = (project_id, recipe_id, product_type)
    with _recipe_cache_lock:
        rec_exp = _recipe_not_found_cache.get(rec_neg_key)
        yaml_exp = _yaml_not_found_cache.get(yaml_neg_key)
        if (rec_exp and now < rec_exp) or (yaml_exp and now < yaml_exp):
            return jsonify({'success': False, 'message': f'Không tìm thấy file YAML (hoặc lịch sử commit) cho quy cách {recipe_id} trên GitLab'})

    s = get_gitlab_session()

    variants = get_recipe_id_variants(recipe_id)
    sorted_variants = sorted(variants, key=lambda v: any(c in v for c in '*+ ?<>:'), reverse=False)
    clean_id = sorted_variants[0] if sorted_variants else recipe_id.replace('.yaml', '').strip()

    try:
        # Step 1: Fast cache + parallel HEAD only (avoid duplicate sequential searches)
        path = resolve_recipe_path(project_id, recipe_id, product_type, include_fallbacks=False)
        fallback_commits = []

        if not path:
            def _fallback_commit_search():
                found_path = None
                found_commits = []
                for v in sorted_variants:
                    try:
                        sr_resp = s.get(
                            f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/search',
                            params={'scope': 'commits', 'search': v},
                            timeout=3.5
                        )
                        if sr_resp.ok and isinstance(sr_resp.json(), list) and len(sr_resp.json()) > 0:
                            found_commits = sr_resp.json()
                            for sc in found_commits[:3]:
                                cid = sc.get('id', '')
                                if not cid:
                                    continue
                                df_resp = s.get(
                                    f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/commits/{cid}/diff',
                                    timeout=3.0
                                )
                                if df_resp.ok and isinstance(df_resp.json(), list):
                                    for d in df_resp.json():
                                        op = d.get('old_path', '')
                                        np = d.get('new_path', '')
                                        for var in variants:
                                            if var in op or var in np:
                                                found_path = op if var in op else np
                                                break
                                    if found_path:
                                        break
                            break
                    except Exception as _fcs_err:
                        logger.debug(f"Fallback commit search failed for {v}: {_fcs_err}")
                return found_path, found_commits

            def _fallback_blob_search():
                try:
                    res = s.get(
                        f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/search',
                        params={'scope': 'blobs', 'search': clean_id},
                        timeout=3.5
                    )
                    if res.ok and isinstance(res.json(), list):
                        for item in res.json():
                            item_path = item.get('path', '')
                            if any(var in item_path for var in variants):
                                return item_path, []
                except Exception as _fbs_err:
                    logger.debug(f"Fallback blob search failed for {clean_id}: {_fbs_err}")
                return None, []

            with ThreadPoolExecutor(max_workers=2) as fb_pool:
                f_cs = fb_pool.submit(_fallback_commit_search)
                f_bs = fb_pool.submit(_fallback_blob_search)
                cs_path, cs_commits = f_cs.result()
                bs_path, _ = f_bs.result()
                path = cs_path or bs_path
                fallback_commits = cs_commits
                if path:
                    with _recipe_cache_lock:
                        _recipe_path_cache[rec_neg_key] = path
                        _recipe_not_found_cache.pop(rec_neg_key, None)
                        _yaml_not_found_cache.pop(yaml_neg_key, None)
                        for v in variants:
                            _recipe_path_cache[(project_id, v)] = path

        if not path and not fallback_commits:
            exp = time.time() + _RECIPE_NOT_FOUND_TTL
            with _recipe_cache_lock:
                _recipe_not_found_cache[rec_neg_key] = exp
                _yaml_not_found_cache[yaml_neg_key] = exp
            return jsonify({'success': False, 'message': f'Không tìm thấy file YAML (hoặc lịch sử commit) cho quy cách {recipe_id} trên GitLab'})

        if not path and fallback_commits:
            path = f'yamls/{clean_id}.yaml'

        encoded_path = path.replace('/', '%2F')

        # Step 2: Fetch commit history (Blame + Commit search in parallel, reusing fallback_commits if already fetched)
        seen_commit_ids = set()
        commits = []
        c_clean_key = (project_id, recipe_id.replace('.yaml', '').strip().replace('*', '_'))

        with _recipe_commit_info_lock:
            if c_clean_key in _recipe_commits_raw_cache:
                if time.time() - _recipe_commit_info_timestamps.get(c_clean_key, 0) < _RECIPE_INFO_CACHE_TTL:
                    commits = _recipe_commits_raw_cache[c_clean_key]

        if not commits:
            def get_blame_commits():
                b_list = []
                if not path:
                    return b_list
                try:
                    blame_url = f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/files/{encoded_path}/blame'
                    blame_resp = s.get(blame_url, params={'ref': 'master'}, timeout=3)
                    if blame_resp.ok and isinstance(blame_resp.json(), list):
                        for b_entry in blame_resp.json():
                            c = b_entry.get('commit', {})
                            if c.get('id'):
                                b_list.append(c)
                except Exception as _blame_err:
                    logger.debug(f"Blame fetch failed for {path}: {_blame_err}")
                return b_list

            def get_search_commits():
                if fallback_commits:
                    return fallback_commits
                s_list = []
                for v in sorted_variants:
                    try:
                        sr_resp = s.get(
                            f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/search',
                            params={'scope': 'commits', 'search': v},
                            timeout=4
                        )
                        if sr_resp.ok and isinstance(sr_resp.json(), list) and len(sr_resp.json()) > 0:
                            s_list.extend(sr_resp.json())
                            break
                    except Exception as _sc2_err:
                        logger.debug(f"Search commits failed for {v}: {_sc2_err}")
                return s_list

            with ThreadPoolExecutor(max_workers=2) as ex:
                f_blame = ex.submit(get_blame_commits)
                f_search = ex.submit(get_search_commits)
                for c in f_blame.result() + f_search.result():
                    cid = c.get('id')
                    if cid and cid not in seen_commit_ids:
                        seen_commit_ids.add(cid)
                        commits.append(c)

        if not commits:
            return jsonify({'success': False, 'message': 'Không tìm thấy lịch sử commit nào cho quy cách này'})

        # Cache commit dates and authors for fast search_actions_commit lookup
        try:
            c_dates = []
            c_authors = []
            for sc in commits:
                dt = sc.get('authored_date') or sc.get('committed_date')
                if dt and dt not in c_dates:
                    c_dates.append(dt)
                auth = (sc.get('author_name') or '') + ' ' + (sc.get('author_email') or '')
                if auth.strip() and auth.lower() not in c_authors:
                    c_authors.append(auth.strip().lower())
            with _recipe_commit_info_lock:
                _recipe_commit_info_cache[c_clean_key] = (path, c_dates, c_authors)
                _recipe_commits_raw_cache[c_clean_key] = commits
                _recipe_commit_info_timestamps[c_clean_key] = time.time()
        except Exception:
            pass

        # Step 3: Concurrently fetch diff and pipeline info for each commit with caching
        def fetch_commit_file_diff(commit_item):
            cid = commit_item.get('id', '')
            if not cid:
                return commit_item, {}, {}
            
            diff_key = (project_id, cid)
            with _commit_diff_lock:
                if diff_key in _commit_diff_cache:
                    cached_diff, cached_pipe = _commit_diff_cache[diff_key]
                    return commit_item, cached_diff, cached_pipe

            commit_detail = {}
            last_pipe = commit_item.get('last_pipeline')
            if not last_pipe:
                detail_key = (project_id, cid)
                with _commit_detail_lock:
                    if detail_key in _commit_detail_cache:
                        commit_detail = _commit_detail_cache[detail_key]
                if not commit_detail:
                    try:
                        c_info_resp = s.get(f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/commits/{cid}', timeout=4)
                        if c_info_resp.status_code == 200:
                            commit_detail = c_info_resp.json()
                            with _commit_detail_lock:
                                _commit_detail_cache[detail_key] = commit_detail
                    except Exception:
                        pass
                last_pipe = commit_detail.get('last_pipeline') or {}

            p_status = commit_detail.get('status') or (last_pipe.get('status') if isinstance(last_pipe, dict) else None) or commit_item.get('status') or 'none'
            pipeline_info = {
                'status': p_status,
                'id': last_pipe.get('id') if isinstance(last_pipe, dict) else None,
                'web_url': last_pipe.get('web_url', '') if isinstance(last_pipe, dict) else ''
            }

            diff_data = []
            try:
                diff_url = f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/commits/{cid}/diff'
                diff_resp = s.get(diff_url, params={'per_page': 100}, timeout=4)
                if diff_resp.status_code == 200:
                    diff_data = diff_resp.json()
            except Exception:
                pass

            # Tier 1: Check commit diff endpoint
            if isinstance(diff_data, list):
                for d in diff_data:
                    new_p = d.get('new_path', '')
                    old_p = d.get('old_path', '')
                    if (new_p == path or old_p == path or
                        any(new_p.endswith('/' + v + '.yaml') or old_p.endswith('/' + v + '.yaml') or
                            new_p.endswith(v + '.yaml') or old_p.endswith(v + '.yaml') or
                            new_p.endswith('/' + v) or old_p.endswith('/' + v) for v in variants)):
                        with _commit_diff_lock:
                            _commit_diff_cache[diff_key] = (d, pipeline_info)
                        return commit_item, d, pipeline_info

            # Tier 2: Fallback for giant commits or commits where file was not on page 1
            try:
                parent_ids = commit_item.get('parent_ids')
                if parent_ids is None:
                    parent_ids = commit_detail.get('parent_ids', [])
                parent_id = parent_ids[0] if parent_ids else None
                raw_file_url = f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/files/{encoded_path}/raw'

                cur_resp = s.get(raw_file_url, params={'ref': cid}, timeout=4)
                parent_resp = s.get(raw_file_url, params={'ref': parent_id}, timeout=4) if parent_id else None

                cur_text = cur_resp.text if cur_resp and cur_resp.status_code == 200 else ''
                parent_text = parent_resp.text if parent_resp and parent_resp.status_code == 200 else ''
                parent_status = parent_resp.status_code if parent_resp else 404
                cur_status = cur_resp.status_code if cur_resp else 404

                is_new = (parent_status == 404 and cur_status == 200)
                is_deleted = (cur_status == 404)

                cur_lines = cur_text.splitlines(keepends=True)
                parent_lines = parent_text.splitlines(keepends=True)

                diff_gen = difflib.unified_diff(
                    parent_lines,
                    cur_lines,
                    fromfile=f"a/{path}",
                    tofile=f"b/{path}",
                    n=3
                )
                diff_lines = list(diff_gen)
                unified_lines = [l for l in diff_lines if not (l.startswith('---') or l.startswith('+++'))]
                diff_str = "".join(unified_lines).rstrip("\n")

                res_diff = {
                    'diff': diff_str,
                    'new_path': path,
                    'old_path': path,
                    'new_file': is_new,
                    'renamed_file': False,
                    'deleted_file': is_deleted
                }
                with _commit_diff_lock:
                    _commit_diff_cache[diff_key] = (res_diff, pipeline_info)
                return commit_item, res_diff, pipeline_info
            except Exception:
                fallback_diff = {
                    'diff': '',
                    'new_path': path,
                    'old_path': path,
                    'new_file': False,
                    'renamed_file': False,
                    'deleted_file': False
                }
                return commit_item, fallback_diff, pipeline_info

        with ThreadPoolExecutor(max_workers=min(len(commits), 15) if commits else 1) as executor:
            commit_diff_results = list(executor.map(fetch_commit_file_diff, commits))

        project_web_base = 'https://gitlabce.kenda.com.tw/tc/recipes/kitting' if project_id == 135 else (
            'https://gitlabce.kenda.com.tw/tc/recipes/green_tire' if project_id == 133 else (
                'https://gitlabce.kenda.com.tw/tc/recipes/tire' if project_id == 134 else f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}'
            )
        )

        column_names = [
            'message', 'authored_date', 'author_name', 'author_email', 
            'committed_date', 'committer_name', 'committer_email', 'id',
            'diff', 'new_path', 'old_path', 'new_file', 'renamed_file', 'deleted_file', 'web_url',
            'pipeline_status', 'pipeline_id', 'pipeline_web_url'
        ]

        result = []
        for item in commit_diff_results:
            if len(item) == 3:
                commit, file_diff, pipe_info = item
            else:
                commit, file_diff = item[0], item[1]
                pipe_info = {}
            cid = commit.get('id', '')
            commit_web_url = commit.get('web_url', '') or (f'{project_web_base}/-/commit/{cid}' if cid else '')
            row = [
                commit.get('message', ''),
                commit.get('authored_date', ''),
                commit.get('author_name', ''),
                commit.get('author_email', ''),
                commit.get('committed_date', ''),
                commit.get('committer_name', ''),
                commit.get('committer_email', ''),
                cid,
                file_diff.get('diff', ''),
                file_diff.get('new_path', path),
                file_diff.get('old_path', path),
                file_diff.get('new_file', False),
                file_diff.get('renamed_file', False),
                file_diff.get('deleted_file', False),
                commit_web_url,
                pipe_info.get('status', 'none') or 'none',
                pipe_info.get('id'),
                pipe_info.get('web_url', '') or ''
            ]
            result.append(row)

        result.sort(key=lambda row: row[column_names.index('authored_date')] or '', reverse=True)
        
        if result:
            convert_columns = ['authored_date', 'committed_date']
            new_result = []
            for row in result:
                row_list = list(row)
                for col in convert_columns:
                    if col in column_names:
                        idx = column_names.index(col)
                        row_list[idx] = convert_iso_datetime(str(row_list[idx])) if row_list[idx] else None
                new_result.append(tuple(row_list))
            
            serialized_result = [serialize_row(list(row)) for row in new_result]
            return jsonify({
                'success': True,
                'result': serialized_result,
                'columns': column_names,
                'file_path': path,
                'recipe_id': recipe_id
            })
        else:
            return jsonify({
                'success': True,
                'result': [],
                'columns': column_names,
                'message': 'Không tìm thấy commit nào'
            })

    except requests.RequestException as e:
        return jsonify({'success': False, 'message': f'Lỗi kết nối GitLab: {str(e)}'})
    except Exception as e:
        return jsonify({'success': False, 'message': f'Lỗi: {str(e)}'})


@app.route('/api/recipes/commit-gitlab/details', methods=['POST'])
@login_required
def fetch_commit_gitlab_details():

    global gitlab_private_token

    commit_id = request.json.get('commit_id', '').strip()
    if not commit_id:
        return jsonify({'success': False, 'message': 'Thiếu commit_id'})

    project_id = session.get('current_gitlab_project_id')
    if not project_id:
        return jsonify({'success': False, 'message': 'Chưa có project_id, vui lòng tải danh sách commit trước'})

    headers = {
        'PRIVATE-TOKEN': gitlab_private_token
    }

    try:
        diff_url = f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/commits/{commit_id}/diff'

        diff_response = requests.get(diff_url, headers=headers, params={'per_page': 100}, verify=False, timeout=20)
        diff_response.raise_for_status()
        diff_data = diff_response.json()

        if not diff_data:
            return jsonify({'success': False, 'message': 'Không tìm thấy diff cho commit này'})

        column_names = [
            'diff', 'new_path', 'old_path',
            'new_file', 'renamed_file', 'deleted_file'
        ]

        result = []
        for item in diff_data:
            row = [
                item.get('diff', ''),
                item.get('new_path', ''),
                item.get('old_path', ''),
                item.get('new_file', False),
                item.get('renamed_file', False),
                item.get('deleted_file', False)
            ]
            result.append(row)

        if result:
            serialized_result = [serialize_row(list(row)) for row in result]
            return jsonify({
                'success': True,
                'result': serialized_result,
                'columns': column_names
            })
        else:
            return jsonify({
                'success': True,
                'result': [],
                'columns': column_names,
                'message': 'Không có thay đổi trong commit này'
            })

    except requests.RequestException as e:
        return jsonify({'success': False, 'message': f'Lỗi kết nối GitLab: {str(e)}'})
    except Exception as e:
        return jsonify({'success': False, 'message': f'Lỗi: {str(e)}'})

@app.route('/api/recipes/fetch-yaml-content', methods=['POST'])
@login_required
def fetch_yaml_content():

    recipe_id = request.json.get('recipe_id', '').strip()
    product_type = request.json.get('product_type', '').strip()

    if not recipe_id or not product_type:
        return jsonify({'success': False, 'message': 'Thiếu recipe_id hoặc product_type'})

    project_id = get_gitlab_project_id(product_type)
    yaml_neg_key = (project_id, recipe_id, product_type)
    with _recipe_cache_lock:
        neg_exp = _yaml_not_found_cache.get(yaml_neg_key)
        if neg_exp and time.time() < neg_exp:
            return jsonify({'success': False, 'message': 'Không tìm thấy file yaml ở gitlab'})

    s = get_gitlab_session()

    try:
        path = resolve_recipe_path(project_id, recipe_id, product_type, include_fallbacks=False)
        is_historical = False
        target_ref = 'master'
        prefetched_content = None

        if not path:
            # Single parallel fallback wave: blob search + commit search + candidate path history
            variants = get_recipe_id_variants(recipe_id)
            sorted_variants = sorted(variants, key=lambda v: any(c in v for c in '*+ ?<>:'), reverse=False)
            clean_id = sorted_variants[0] if sorted_variants else recipe_id
            candidate_paths = []
            seen_cand = set()
            pt_folder = product_type.lower().replace(' ', '_').replace('-', '_') if product_type else ''
            for v in sorted_variants:
                if pt_folder:
                    for prefix in [f'yamls/{pt_folder}/KV/KV2', f'yamls/{pt_folder}/KV', f'yamls/{pt_folder}']:
                        p = f'{prefix}/{v}.yaml'
                        if p not in seen_cand:
                            candidate_paths.append(p)
                            seen_cand.add(p)
                p_root = f'yamls/{v}.yaml'
                if p_root not in seen_cand:
                    candidate_paths.append(p_root)
                    seen_cand.add(p_root)

            def _check_cand_history(cand):
                try:
                    c_resp = s.get(
                        f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/commits',
                        params={'path': cand, 'ref_name': 'master', 'per_page': 5},
                        timeout=4.5
                    )
                    if c_resp.status_code == 200 and isinstance(c_resp.json(), list):
                        enc = cand.replace('/', '%2F')
                        for c in c_resp.json():
                            cid = c.get('id')
                            if not cid:
                                continue
                            test_r = s.get(
                                f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/files/{enc}/raw',
                                params={'ref': cid},
                                timeout=4.0
                            )
                            if test_r.status_code == 200 and test_r.text.strip():
                                return cand, True, cid, test_r.text
                except Exception as _hist_err:
                    logger.debug(f"Candidate commit history failed for {cand}: {_hist_err}")
                return None

            def _check_blob_search():
                try:
                    res = s.get(
                        f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/search',
                        params={'scope': 'blobs', 'search': clean_id},
                        timeout=4.0
                    )
                    if res.ok and isinstance(res.json(), list):
                        for item in res.json():
                            item_path = item.get('path', '')
                            if any(var in item_path for var in variants):
                                return item_path, False, 'master', None
                except Exception as _bs_err:
                    logger.debug(f"YAML blob search failed for {clean_id}: {_bs_err}")
                return None

            def _check_commit_search():
                try:
                    sr_resp = s.get(
                        f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/search',
                        params={'scope': 'commits', 'search': clean_id},
                        timeout=4.0
                    )
                    if sr_resp.ok and isinstance(sr_resp.json(), list):
                        for sc in sr_resp.json()[:3]:
                            cid = sc.get('id')
                            if not cid:
                                continue
                            df_resp = s.get(
                                f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/commits/{cid}/diff',
                                timeout=3.5
                            )
                            if df_resp.ok and isinstance(df_resp.json(), list):
                                for d in df_resp.json():
                                    op = d.get('old_path', '')
                                    np = d.get('new_path', '')
                                    matched_p = op if any(var in op for var in variants) else (np if any(var in np for var in variants) else None)
                                    if matched_p:
                                        enc = matched_p.replace('/', '%2F')
                                        test_r = s.get(
                                            f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/files/{enc}/raw',
                                            params={'ref': cid},
                                            timeout=4.0
                                        )
                                        if test_r.status_code == 200 and test_r.text.strip():
                                            return matched_p, True, cid, test_r.text
                except Exception as _cs_err:
                    logger.debug(f"YAML commit search failed for {clean_id}: {_cs_err}")
                return None

            tasks = [_check_blob_search, _check_commit_search] + [
                (lambda c=cand: _check_cand_history(c)) for cand in candidate_paths
            ]
            with ThreadPoolExecutor(max_workers=min(len(tasks), 8)) as fb_pool:
                fb_futures = [fb_pool.submit(fn) for fn in tasks]
                for fut in as_completed(fb_futures):
                    res_hit = fut.result()
                    if res_hit:
                        path, is_historical, target_ref, prefetched_content = res_hit
                        if not is_historical:
                            with _recipe_cache_lock:
                                _recipe_path_cache[(project_id, recipe_id)] = path
                                _recipe_not_found_cache.pop((project_id, recipe_id), None)
                                for v in variants:
                                    _recipe_path_cache[(project_id, v)] = path
                        break

        if not path:
            exp = time.time() + _RECIPE_NOT_FOUND_TTL
            with _recipe_cache_lock:
                _yaml_not_found_cache[yaml_neg_key] = exp
                _recipe_not_found_cache[(project_id, recipe_id)] = exp
            return jsonify({'success': False, 'message': 'Không tìm thấy file yaml ở gitlab'})

        encoded_path = path.replace('/', '%2F')

        file_name = os.path.basename(path)
        last_commit_id = target_ref if is_historical else ''
        content_decoded = ''

        if prefetched_content is not None:
            content_decoded = prefetched_content
        else:
            # Try raw endpoint directly for maximum speed
            raw_url = f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/files/{encoded_path}/raw'
            raw_response = s.get(raw_url, params={'ref': target_ref}, timeout=10)
            if raw_response.status_code == 200:
                content_decoded = raw_response.text
            else:
                file_url = f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/files/{encoded_path}'
                file_response = s.get(file_url, params={'ref': target_ref}, timeout=10)
                if file_response.status_code == 200:
                    file_data = file_response.json()
                    if not file_data:
                        return jsonify({'success': False, 'message': 'Không tìm thấy nội dung file yaml'})
                    content_b64 = file_data.get('content', '')
                    if not content_b64:
                        return jsonify({'success': False, 'message': 'File yaml không có nội dung'})
                    content_decoded = base64.b64decode(content_b64).decode('utf-8')
                    file_name = file_data.get('file_name', file_name)
                    last_commit_id = file_data.get('last_commit_id', last_commit_id)
                else:
                    # If target_ref was master and failed (e.g. file was deleted), try historical commits as fallback
                    if not is_historical:
                        c_resp = s.get(
                            f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/commits',
                            params={'path': path, 'ref_name': 'master', 'per_page': 20},
                            timeout=10
                        )
                        if c_resp.status_code == 200 and isinstance(c_resp.json(), list):
                            for c in c_resp.json():
                                cid = c.get('id')
                                if not cid:
                                    continue
                                test_r = s.get(raw_url, params={'ref': cid}, timeout=6)
                                if test_r.status_code == 200 and test_r.text.strip():
                                    content_decoded = test_r.text
                                    last_commit_id = cid
                                    is_historical = True
                                    break
                    if not content_decoded:
                        return jsonify({'success': False, 'message': 'Không tìm thấy nội dung file yaml ở gitlab'})

        # Detect product_type from YAML content if present
        actual_product_type = product_type
        pt_match = re.search(r'^\s*product-type\s*:\s*([^\s#\r\n]+)', content_decoded, re.MULTILINE)
        if pt_match:
            detected_pt = pt_match.group(1).strip('\'"')
            if detected_pt:
                actual_product_type = detected_pt

        spec_data = get_technical_specifications_data()
        keys_map = spec_data.get('keys_by_product_type', {})
        
        label_keys = keys_map.get(actual_product_type)
        if label_keys is None:
            label_keys = keys_map.get(actual_product_type.upper(), [])
            if label_keys:
                actual_product_type = actual_product_type.upper()
            else:
                label_keys = []

        validation_res = validate_recipe_yaml_content(content_decoded, actual_product_type, label_keys, keys_map, payload_product_type=product_type)

        project_web_urls = {
            133: 'https://gitlabce.kenda.com.tw/tc/recipes/building',
            134: 'https://gitlabce.kenda.com.tw/tc/recipes/curing',
            135: 'https://gitlabce.kenda.com.tw/tc/recipes/kitting',
            136: 'https://gitlabce.kenda.com.tw/tc/recipes/mixing'
        }
        project_web_base = project_web_urls.get(project_id, f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}')
        web_url = f'{project_web_base}/-/blob/{target_ref}/{path}'

        return jsonify({
            'success': True,
            'content': content_decoded,
            'file_path': path,
            'file_name': file_name,
            'web_url': web_url,
            'last_commit_id': last_commit_id,
            'is_historical': is_historical,
            'product_type': actual_product_type,
            'label_config_keys': label_keys,
            'all_label_config_keys': keys_map,
            'validation': validation_res,
            'errors': validation_res.get('errors', [])
        })


    except requests.RequestException as e:
        return jsonify({'success': False, 'message': f'Lỗi kết nối GitLab: {str(e)}'})
    except Exception as e:
        return jsonify({'success': False, 'message': f'Lỗi: {str(e)}'})

def parse_yaml_metadata_from_path(item_path: str, project_id: int):
    file_name = os.path.basename(item_path)
    dir_part = os.path.dirname(item_path).replace('\\', '/')
    parts = [p for p in dir_part.split('/') if p and p.lower() != 'yamls']
    
    project_defaults = {
        136: ('MIXING', 'Mixing (BB)'),
        135: ('KITTING', 'Kitting (CBK)'),
        133: ('GREEN_TIRE', 'Building (TH)'),
        134: ('TIRE', 'Curing (EV)')
    }
    
    default_pt, proj_label = project_defaults.get(project_id, ('UNKNOWN', 'GitLab'))
    product_type = default_pt
    location = ''
    
    if project_id == 135:
        if len(parts) >= 1:
            product_type = parts[0].upper().replace('-', '_')
        if len(parts) > 1:
            location = " / ".join(parts[1:])
    elif project_id == 133:
        product_type = 'GREEN_TIRE'
        if len(parts) >= 1:
            loc_parts = [p for p in parts if p.lower() not in ['green-tire', 'green_tire']]
            location = " / ".join(loc_parts) if loc_parts else (parts[0] if parts else '')
    elif project_id in (134, 136):
        if parts:
            location = " / ".join(parts)
    else:
        if parts:
            product_type = parts[0].upper().replace('-', '_')
            if len(parts) > 1:
                location = " / ".join(parts[1:])

    if not location:
        location = proj_label

    return [file_name, product_type, location, item_path]

@app.route('/api/recipes/search-yaml-files', methods=['POST'])
@login_required
def search_recipe_yaml_files():
    keyword = (request.json.get('keyword') or request.json.get('query') or '').strip()
    project_id = request.json.get('project_id')

    if not keyword:
        return jsonify({'success': False, 'message': 'Thiếu từ khóa tìm kiếm'})

    try:
        project_id = int(project_id)
    except (TypeError, ValueError):
        project_id = 135

    s = get_gitlab_session()
    clean_keyword = keyword.replace('.yaml', '').strip()

    try:
        search_url = f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/search'
        res = s.get(search_url, params={'scope': 'blobs', 'search': clean_keyword}, timeout=15)
        
        if res.status_code in [401, 403]:
            return jsonify({'success': False, 'message': 'Lỗi xác thực GitLab Token, vui lòng kiểm tra'})

        results = []
        seen_paths = set()

        if res.ok:
            data = res.json()
            if isinstance(data, list):
                for item in data:
                    item_path = item.get('path', '')
                    if not item_path or item_path in seen_paths:
                        continue
                    if item_path.endswith(('.yaml', '.yml')):
                        seen_paths.add(item_path)
                        results.append(parse_yaml_metadata_from_path(item_path, project_id))

        # If blob search returned nothing, also try direct candidate resolution
        if not results:
            resolved = resolve_recipe_path(project_id, clean_keyword)
            if resolved and resolved not in seen_paths:
                results.append(parse_yaml_metadata_from_path(resolved, project_id))

        return jsonify({
            'success': True,
            'columns': ['Tên file', 'Phân loại', 'Khu vực / Xưởng', 'Đường dẫn'],
            'result': results,
            'project_id': project_id
        })

    except requests.RequestException as e:
        return jsonify({'success': False, 'message': f'Lỗi kết nối GitLab: {str(e)}'})
    except Exception as e:
        return jsonify({'success': False, 'message': f'Lỗi: {str(e)}'})

@app.route('/api/recipes/search-actions-commit', methods=['POST'])
@login_required
def search_actions_commit():
    recipe_id = request.json.get('recipe_id', '').strip()
    product_type = request.json.get('product_type', '').strip()

    if not recipe_id:
        return jsonify({'success': False, 'message': 'Thiếu thông tin recipe_id'})

    project_id = get_gitlab_project_id(product_type)
    s = get_gitlab_session()

    clean_recipe_id = recipe_id.replace('.yaml', '').strip()
    variants = get_recipe_id_variants(recipe_id)

    try:
        # Step 1: Concurrently fetch recent commits of actions.yaml AND resolve recipe path + commit dates
        def get_recent_actions():
            try:
                commits_url = f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/commits'
                r = s.get(commits_url, params={'path': 'actions.yaml', 'per_page': 50}, timeout=4)
                if r.status_code in [401, 403]:
                    return {'auth_error': True}
                if r.ok and isinstance(r.json(), list):
                    return {'commits': r.json()}
            except Exception as e:
                logger.warning(f"Error fetching recent actions.yaml: {e}")
            return {'commits': []}

        def get_recipe_info():
            clean_search_id = clean_recipe_id.replace('*', '_').strip()
            ckey = (project_id, clean_search_id)
            with _recipe_commit_info_lock:
                if ckey in _recipe_commit_info_cache:
                    if time.time() - _recipe_commit_info_timestamps.get(ckey, 0) < _RECIPE_INFO_CACHE_TTL:
                        return _recipe_commit_info_cache[ckey]

            r_path = resolve_recipe_path(project_id, recipe_id, product_type)
            rec_dates = []
            rec_authors = []

            # Search recipe commits for clean_id to get all commit dates and authors
            try:
                sr_resp = s.get(
                    f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/search',
                    params={'scope': 'commits', 'search': clean_search_id},
                    timeout=5
                )
                if sr_resp.ok and isinstance(sr_resp.json(), list):
                    for sc in sr_resp.json():
                        dt = sc.get('authored_date') or sc.get('committed_date')
                        if dt and dt not in rec_dates:
                            rec_dates.append(dt)
                        auth = (sc.get('author_name') or '') + ' ' + (sc.get('author_email') or '')
                        if auth.strip() and auth.lower() not in rec_authors:
                            rec_authors.append(auth.strip().lower())
            except Exception as e:
                logger.warning(f"Error searching recipe commits: {e}")

            if not rec_dates and r_path:
                try:
                    enc = r_path.replace('/', '%2F')
                    blame_res = s.get(
                        f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/files/{enc}/blame',
                        params={'ref': 'master'},
                        timeout=3
                    )
                    if blame_res.ok and isinstance(blame_res.json(), list):
                        seen_ids = set()
                        for b in blame_res.json():
                            c = b.get('commit', {})
                            cid = c.get('id')
                            if cid and cid not in seen_ids:
                                seen_ids.add(cid)
                                dt = c.get('authored_date') or c.get('committed_date')
                                if dt and dt not in rec_dates:
                                    rec_dates.append(dt)
                                auth = (c.get('author_name') or '') + ' ' + (c.get('author_email') or '')
                                if auth.strip() and auth.lower() not in rec_authors:
                                    rec_authors.append(auth.strip().lower())
                except Exception:
                    pass

            with _recipe_commit_info_lock:
                _recipe_commit_info_cache[ckey] = (r_path, rec_dates, rec_authors)
                _recipe_commit_info_timestamps[ckey] = time.time()

            return r_path, rec_dates, rec_authors

        with ThreadPoolExecutor(max_workers=2) as ex:
            f_recent = ex.submit(get_recent_actions)
            f_rec = ex.submit(get_recipe_info)
            res_recent = f_recent.result()
            recipe_file_path, rec_dates, rec_authors = f_rec.result()

        if res_recent.get('auth_error'):
            return jsonify({'success': False, 'message': 'Lỗi xác thực GitLab Token, vui lòng kiểm tra'})

        req_actual_filename = request.json.get('actual_filename', '').strip()
        # USER RULE: actual_filename trên GitLab là nguồn chuẩn nhất (ví dụ V-BU1_2S... thay vì V-BU1*2S...)
        if recipe_file_path:
            actual_filename = os.path.basename(recipe_file_path)
        elif req_actual_filename:
            clean_fn = re.sub(r'[:\/*?"<>|+ ]', '_', req_actual_filename)
            clean_fn = re.sub(r'_+', '_', clean_fn)
            actual_filename = clean_fn if clean_fn.endswith('.yaml') else f"{clean_fn}.yaml"
        else:
            sanitized = variants[1] if len(variants) > 1 else variants[0]
            actual_filename = f"{sanitized}.yaml" if not sanitized.endswith('.yaml') else sanitized

        # Build search candidate set for matching diff lines in actions.yaml
        search_candidates = set()
        clean_fn = os.path.basename(actual_filename).strip()
        stem = os.path.splitext(clean_fn)[0]
        search_candidates.add(clean_fn.lower())
        search_candidates.add(f"{stem.lower()}.yaml")
        search_candidates.add(stem.lower())

        for v in variants:
            v_clean = v.strip().lower()
            search_candidates.add(v_clean)
            search_candidates.add(f"{v_clean}.yaml")

        if req_actual_filename:
            req_clean = os.path.basename(req_actual_filename).strip().lower()
            req_stem = os.path.splitext(req_clean)[0]
            search_candidates.add(req_clean)
            search_candidates.add(req_stem)
            search_candidates.add(f"{req_stem}.yaml")

        actions_commits_map = {}
        for c in res_recent.get('commits', []):
            if c.get('id'):
                actions_commits_map[c.get('id')] = c

        # Step 2: Fetch targeted actions.yaml windows for all recipe commit dates
        if rec_dates:
            windows = []
            for dt_str in rec_dates:
                clean_iso = dt_str.split('.')[0].replace('Z', '').split('+')[0]
                try:
                    r_dt = datetime.fromisoformat(clean_iso)
                    since_dt = (r_dt - timedelta(minutes=30)).strftime('%Y-%m-%dT%H:%M:%SZ')
                    until_dt = (r_dt + timedelta(hours=2, minutes=30)).strftime('%Y-%m-%dT%H:%M:%SZ')
                    w = (since_dt, until_dt)
                    if w not in windows:
                        windows.append(w)
                except Exception:
                    pass

            if windows:
                def fetch_actions_window(w):
                    since_dt, until_dt = w
                    w_key = (project_id, since_dt, until_dt)
                    with _actions_window_lock:
                        if w_key in _actions_window_cache:
                            return _actions_window_cache[w_key]
                    try:
                        url = f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/commits'
                        params = {'path': 'actions.yaml', 'since': since_dt, 'until': until_dt, 'per_page': 100}
                        res = s.get(url, params=params, timeout=4)
                        if res.ok and isinstance(res.json(), list):
                            w_commits = res.json()
                            with _actions_window_lock:
                                _actions_window_cache[w_key] = w_commits
                            return w_commits
                    except Exception as e:
                        logger.warning(f"Error fetching window {since_dt} - {until_dt}: {e}")
                    return []

                with ThreadPoolExecutor(max_workers=min(len(windows), 4)) as executor:
                    for clist in executor.map(fetch_actions_window, windows):
                        for c in clist:
                            cid = c.get('id')
                            if cid and cid not in actions_commits_map:
                                actions_commits_map[cid] = c

        # Step 3: Concurrently fetch diffs (with caching) and scan for matches
        def get_diff_items(cid):
            ckey = (project_id, cid)
            with _actions_diff_lock:
                if ckey in _actions_diff_cache:
                    return _actions_diff_cache[ckey]
            try:
                diff_res = s.get(
                    f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/commits/{cid}/diff',
                    timeout=3
                )
                if diff_res.ok and isinstance(diff_res.json(), list):
                    items = diff_res.json()
                    with _actions_diff_lock:
                        _actions_diff_cache[ckey] = items
                    return items
            except Exception:
                pass
            return []

        def check_diff(commit_item):
            cid = commit_item.get('id')
            if not cid:
                return None
            try:
                diff_items = get_diff_items(cid)
                for d in diff_items:
                    diff_text = d.get('diff', '')
                    for line in diff_text.splitlines():
                        if line.startswith('+') and not line.startswith('+++'):
                            if any(cand in line.lower() for cand in search_candidates):
                                return (commit_item, d, 'add')
            except Exception:
                pass
            return None

        matched_commits = []
        matched_seen_ids = set()

        def get_commit_scan_priority(c):
            c_auth = ((c.get('author_name') or '') + ' ' + (c.get('author_email') or '')).lower()
            is_author_match = any(ra in c_auth for ra in rec_authors) if rec_authors else False
            return 0 if is_author_match else 1

        all_candidates = list(actions_commits_map.values())
        all_candidates.sort(key=get_commit_scan_priority)

        with ThreadPoolExecutor(max_workers=30) as executor:
            for r in executor.map(check_diff, all_candidates):
                if r:
                    cid = r[0].get('id')
                    if cid and cid not in matched_seen_ids:
                        matched_seen_ids.add(cid)
                        matched_commits.append(r)

        if not matched_commits:
            return jsonify({
                'success': False,
                'message': f'Không tìm thấy commit của {clean_recipe_id} trong lịch sử actions.yaml'
            })

        # Step 4: Concurrently fetch Merge Request, Pipeline, and actions.yaml Validation
        def fetch_pipeline(sha):
            if not sha:
                return None
            ckey = (project_id, sha)
            with _actions_pipeline_lock:
                if ckey in _actions_pipeline_cache:
                    return _actions_pipeline_cache[ckey]
            try:
                c_res = s.get(
                    f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/commits/{sha}',
                    timeout=4
                )
                if c_res.ok:
                    cdata = c_res.json()
                    last_p = cdata.get('last_pipeline')
                    status = cdata.get('status') or (last_p.get('status') if last_p else None)
                    web_url = last_p.get('web_url') if last_p else None
                    pid = last_p.get('id') if last_p else None
                    p_info = {
                        'id': pid,
                        'status': status,
                        'web_url': web_url
                    }
                    with _actions_pipeline_lock:
                        _actions_pipeline_cache[ckey] = p_info
                    return p_info
            except Exception as e:
                logger.warning(f"Error fetching pipeline for commit {sha}: {e}")
            return None

        def fetch_mr_and_pipeline_details(item):
            c_item, d_item, m_type = item
            cid = c_item.get('id')
            mr_obj = None
            mr_key = (project_id, cid)
            with _actions_mr_lock:
                if mr_key in _actions_mr_cache:
                    mr_obj = _actions_mr_cache[mr_key]
            
            if mr_obj is None:
                try:
                    mr_res = s.get(
                        f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/commits/{cid}/merge_requests',
                        timeout=4
                    )
                    if mr_res.ok:
                        mrs = mr_res.json()
                        if mrs and isinstance(mrs, list) and len(mrs) > 0:
                            mr_obj = mrs[0]
                            with _actions_mr_lock:
                                _actions_mr_cache[mr_key] = mr_obj
                except Exception as e:
                    logger.warning(f"Error fetching MR for commit {cid}: {e}")

            edit_sha = mr_obj.get('sha') if (mr_obj and mr_obj.get('sha')) else cid
            pipe_edit = fetch_pipeline(edit_sha)

            # Validate actions.yaml content at edit_sha
            val_res = {'is_valid': True, 'errors': [], 'has_indent_error': False}
            val_key = (project_id, edit_sha)
            actions_raw = ''
            with _raw_actions_lock:
                if val_key in _raw_actions_cache:
                    actions_raw = _raw_actions_cache[val_key]
            
            if not actions_raw:
                try:
                    ar_res = s.get(
                        f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}/repository/files/actions.yaml/raw',
                        params={'ref': edit_sha},
                        timeout=4
                    )
                    if ar_res.ok:
                        actions_raw = ar_res.text
                        with _raw_actions_lock:
                            _raw_actions_cache[val_key] = actions_raw
                except Exception:
                    actions_raw = ''

            if actions_raw:
                val_res = validate_actions_yaml_content(actions_raw, clean_recipe_id, actual_filename, m_type)

            return (c_item, d_item, m_type, mr_obj, pipe_edit, val_res)

        with ThreadPoolExecutor(max_workers=10) as executor:
            full_matches = list(executor.map(fetch_mr_and_pipeline_details, matched_commits))

        def get_commit_datetime_sort_key(item):
            c_item = item[0]
            return c_item.get('authored_date') or c_item.get('committed_date') or ''

        full_matches.sort(key=get_commit_datetime_sort_key, reverse=True)

        project_web_base = 'https://gitlabce.kenda.com.tw/tc/recipes/kitting' if project_id == 135 else f'https://gitlabce.kenda.com.tw/api/v4/projects/{project_id}'

        matches_data = []
        for matched_commit, matched_diff, match_type, mr_info, pipe_edit, val_info in full_matches:
            edit_sha = mr_info.get('sha') if (mr_info and mr_info.get('sha')) else matched_commit.get('id', '')
            edit_short = edit_sha[:8] if edit_sha else ''
            author_name = (mr_info.get('author', {}).get('name') if (mr_info and mr_info.get('author')) else matched_commit.get('author_name', ''))
            author_username = (mr_info.get('author', {}).get('username') if (mr_info and mr_info.get('author')) else '')
            source_branch = mr_info.get('source_branch', '') if mr_info else ''
            target_branch = mr_info.get('target_branch', 'master') if mr_info else 'master'

            matches_data.append({
                'match_type': match_type,
                'validation': val_info,
                'commit_edit': {
                    'id': edit_sha,
                    'short_id': edit_short,
                    'title': mr_info.get('title') if mr_info else matched_commit.get('title', ''),
                    'message': matched_commit.get('message', ''),
                    'source_branch': source_branch,
                    'target_branch': target_branch,
                    'author_name': author_name,
                    'author_username': author_username,
                    'authored_date': convert_iso_datetime(matched_commit.get('authored_date', '')) if matched_commit.get('authored_date') else '',
                    'web_url': f"{project_web_base}/-/commit/{edit_sha}" if edit_sha else '',
                    'pipeline': pipe_edit
                },
                'merge_request': {
                    'id': mr_info.get('id'),
                    'iid': mr_info.get('iid'),
                    'title': mr_info.get('title', ''),
                    'state': mr_info.get('state', ''),
                    'web_url': mr_info.get('web_url', ''),
                    'created_at': convert_iso_datetime(mr_info.get('created_at', '')) if mr_info.get('created_at') else '',
                    'updated_at': convert_iso_datetime(mr_info.get('updated_at', '')) if mr_info.get('updated_at') else '',
                } if mr_info else None,
                'diff': matched_diff.get('diff', '') if matched_diff else '',
                'diff_file': matched_diff.get('new_path', 'actions.yaml') if matched_diff else 'actions.yaml'
            })

        primary = matches_data[0]
        result_data = {
            'recipe_id': clean_recipe_id,
            'actual_filename': actual_filename or f'{clean_recipe_id}.yaml',
            'recipe_file_path': recipe_file_path or '',
            'search_candidates': list(search_candidates),
            'project_id': project_id,
            'match_type': primary['match_type'],
            'commit_edit': primary['commit_edit'],
            'merge_request': primary['merge_request'],
            'diff': primary['diff'],
            'diff_file': primary['diff_file'],
            'validation': primary['validation'],
            'total_matches_found': len(matches_data),
            'matches': matches_data
        }

        return jsonify({
            'success': True,
            'result': result_data
        })

    except requests.RequestException as e:
        return jsonify({'success': False, 'message': f'Lỗi kết nối GitLab: {str(e)}'})
    except Exception as e:
        return jsonify({'success': False, 'message': f'Lỗi: {str(e)}'})


@app.route('/api/technical-specifications/fetch', methods=['GET', 'POST'])
@login_required
def fetch_technical_specifications():
    force = request.json.get('force', False) if request.is_json and request.json else False
    data = get_technical_specifications_data(force_refresh=force)
    
    if data.get('auth_error') and not data.get('product_types'):
        return jsonify({
            'success': False,
            'error_type': 'auth',
            'message': 'Lỗi gitlab token, vui lòng kiểm tra'
        }), 200

    return jsonify({
        'success': True,
        'product_types': data.get('product_types', []),
        'config_map': data.get('config_map', {}),
        'keys_by_product_type': data.get('keys_by_product_type', {}),
        'resource_map': data.get('resource_map', {}),
        'limitary_hours': data.get('limitary_hours', {}),
        'expdays': data.get('expdays', {}),
        'columns': ['key', 'VN', 'CN', 'TW', 'EN', 'ID']
    })
    
@app.route('/api/barcodes/fetch-original-info', methods=['POST'])
@login_required
def fetch_original_info_by_barcode():

    data = request.get_json() or {}

    resource_id = data.get('resource_id')
    if not resource_id:
        return jsonify({'success': False, 'message': 'Thiếu Resource ID'})
    product_type = data.get('product_type')

    try:
        if product_type:
            query = """
                SELECT
                    mr.id                       AS barcode,
                    cr.detail->>'quantity'      AS quantity,
                    cr.work_date::text          AS work_date,
                    cr.detail->>'shift_group'   AS shift_group,
                    cr.lot_number,
                    cr.station                  AS station,
                    cr.created_at,
                    cr.detail->>'operator_id'   AS created_by
                FROM kvmes.material_resource mr
                JOIN kvmes.collect_record cr 
                    ON cr.resource_oid = mr.oid
                LEFT JOIN kvmes.work_order wo 
                    ON wo.id = TRIM(cr.work_order)::character(20)
                WHERE mr.id = %s
                  AND mr.product_type = %s
                ORDER BY
                    wo.reserved_date DESC NULLS LAST,
                    cr.sequence ASC;
            """
            result, column_names = execute_pg_select_query(query, (resource_id, product_type))
        else:
            query = """
                SELECT
                    mr.id                       AS barcode,
                    cr.detail->>'quantity'      AS quantity,
                    cr.work_date::text          AS work_date,
                    cr.detail->>'shift_group'   AS shift_group,
                    cr.lot_number,
                    cr.station                  AS station,
                    cr.created_at,
                    cr.detail->>'operator_id'   AS created_by
                FROM kvmes.material_resource mr
                JOIN kvmes.collect_record cr 
                    ON cr.resource_oid = mr.oid
                LEFT JOIN kvmes.work_order wo 
                    ON wo.id = TRIM(cr.work_order)::character(20)
                WHERE mr.id = %s
                ORDER BY
                    wo.reserved_date DESC NULLS LAST,
                    cr.sequence ASC;
            """
            result, column_names = execute_pg_select_query(query, (resource_id,))
        if not result:
            default_cols = ['barcode', 'quantity', 'work_date', 'shift_group', 'lot_number', 'station', 'created_at', 'created_by']
            return jsonify({
                'success': True,
                'result': [],
                'columns': column_names if 'column_names' in locals() and column_names else default_cols,
                'message': 'Không tìm thấy thông tin gốc'
            })

        convert_columns = ["created_at"]
        result = convert_timestamp(result, column_names, convert_columns)
        serialized_result = [serialize_row(row) for row in result]

        return jsonify({
            'success': True,
            'result': serialized_result,
            'columns': column_names
        })

    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'Lỗi: {str(e)}'
        })
    
@app.route('/api/mesync/get-mesync-inbox-events', methods=['POST'])
@login_required
def get_mesync_inbox_events():

    keyword = request.json.get('keyword', '').strip()
    if not keyword:
        return jsonify({'result': [], 'columns': []})

    query = """
        SELECT event_type, payload, status, retry_count, 
            next_retry_at, created_at, last_error
        FROM kvmes.mesync_inbox_events
        WHERE payload::text ILIKE %s
        ORDER BY created_at desc
        LIMIT 200;
    """

    result, column_names = execute_pg_select_query(query, (f"%{keyword}%",))
    if result:
        convert_columns = ["next_retry_at", "created_at"]
        
        new_result = []
        for row in result:
            row_list = list(row)
            for col in convert_columns:
                if col in column_names:
                    idx = column_names.index(col)
                    row_list[idx] = convert_iso_datetime(str(row_list[idx])) if row_list[idx] else None
            new_result.append(tuple(row_list))
        
        serialized_result = [serialize_row(list(row)) for row in new_result]
        return jsonify({
            'success': True,
            'result': serialized_result,
            'columns': column_names
        })
    else:
        return jsonify({
            'success': True,
            'result': [],
            'columns': column_names
        })

@app.route('/api/barcodes/get-station-configuration-list', methods=['POST'])
@login_required
def get_station_configuration_list():
    station = request.json.get('station', '').strip()
    
    if not station:
        return jsonify({
            'success': True,
            'result': [],
            'columns': ['Trạm', 'Loại', 'updated_at', 'updated_by', 'created_at', 'created_by']
        })
    
    query = """
        SELECT 
            name AS "Trạm", 
            CASE (attributes->>'sub_type')
                WHEN '1' THEN 'SLOT'
                WHEN '2' THEN 'CONTAINER'
                ELSE attributes->>'sub_type'
            END AS "Loại", 
            updated_at, 
            updated_by, 
            created_at, 
            created_by
        FROM kvmes.site
        WHERE station = %s
        ORDER BY name ASC;
    """
    result, column_names = execute_pg_select_query(query, (station, ))
    if result:
        convert_columns = ["updated_at", "created_at"]
        result = convert_timestamp(result, column_names, convert_columns)
        serialized_result = [serialize_row(list(row)) for row in result]
        return jsonify({
            'success': True,
            'result': serialized_result,
            'columns': column_names
        })
    else:
        return jsonify({
            'success': True,
            'result': [],
            'columns': column_names or ['Trạm', 'Loại', 'updated_at', 'updated_by', 'created_at', 'created_by']
        })

@app.route('/api/barcodes/get-prdeba', methods=['POST'])
@login_required
def get_prdeba():

    resource_id = request.json.get('resource_id', '').strip()
    product_type = request.json.get('product_type', '').strip()
    if not resource_id:
        return jsonify({'success': False, 'message': 'Thiếu Resource ID'})
    if not product_type:
        return jsonify({'success': False, 'message': 'Thiếu Product Type'})

    try:
        query = """
            SELECT
                m_elem->>'station'                 AS machno,
                cr.work_order                      AS mesid,
                mr.product_id                      AS partno,
                wo.information->'plan_quantity'->>'plan_quantity' AS preqty,
                fr_elem->>'resource_id'            AS barcode,
                fr_elem->>'product_id'             AS itnbr,
                fr_elem->>'quantity'               AS mqty,
                mr_res.quantity                    AS qty,
                m_elem->'site'->>'name'            AS purseq,
                to_char(to_timestamp(mr.created_at / 1000000000.0) AT TIME ZONE 'Asia/Ho_Chi_Minh', 'HH24:MI:SS') AS intime,
                to_char(to_timestamp(mr.created_at / 1000000000.0) AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYYMMDD') AS indat,
                mr.created_by                      AS usrno
            FROM kvmes.material_resource mr
            JOIN kvmes.feed_record fr
                ON fr.id = ANY (mr.feed_records_id)
            CROSS JOIN LATERAL jsonb_array_elements(fr.materials) AS m_elem
            CROSS JOIN LATERAL jsonb_array_elements(m_elem->'feed_resources') AS fr_elem
            LEFT JOIN kvmes.collect_record cr
                ON cr.resource_oid = mr.oid
                AND cr.station = m_elem->>'station'
            LEFT JOIN kvmes.work_order wo
                ON TRIM(wo.id) = TRIM(cr.work_order)
            LEFT JOIN kvmes.material_resource mr_res
                ON mr_res.id = fr_elem->>'resource_id'
            WHERE mr.id = %s
                AND mr.product_type = %s
        """
        result, column_names = execute_pg_select_query(query, (resource_id, product_type))
        serialized_result = [serialize_row(list(row)) for row in result] if result else []
        return jsonify({'success': True, 'result': serialized_result, 'columns': column_names})

    except Exception as e:
        return jsonify({'success': False, 'message': f'Lỗi: {str(e)}'})


@app.route('/api/barcodes/get-prdebb', methods=['POST'])
@login_required
def get_prdebb():

    resource_id = request.json.get('resource_id', '').strip()
    product_type = request.json.get('product_type', '').strip()
    if not resource_id:
        return jsonify({'success': False, 'message': 'Thiếu Resource ID'})
    if not product_type:
        return jsonify({'success': False, 'message': 'Thiếu Product Type'})

    try:
        query = """
            SELECT
                mr.info->'production_info'->>'station'   AS machno,
                cr.work_order                            AS mesid,
                mr.id                                    AS barcode,
                mr.product_id                            AS partno,
                mr.quantity                              AS qty,
                to_char(to_timestamp(mr.created_at / 1000000000.0) AT TIME ZONE 'Asia/Ho_Chi_Minh', 'HH24:MI:SS') AS intime,
                to_char(to_timestamp(mr.created_at / 1000000000.0) AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYYMMDD') AS indat,
                mr.updated_by                            AS usrno
            FROM kvmes.material_resource mr
            LEFT JOIN kvmes.collect_record cr
                ON cr.resource_oid = mr.oid
                AND cr.station = mr.info->'production_info'->>'station'
            WHERE mr.id = %s
                AND mr.product_type = %s
        """
        result, column_names = execute_pg_select_query(query, (resource_id, product_type))
        serialized_result = [serialize_row(list(row)) for row in result] if result else []
        return jsonify({'success': True, 'result': serialized_result, 'columns': column_names})

    except Exception as e:
        return jsonify({'success': False, 'message': f'Lỗi: {str(e)}'})


@app.route('/api/barcodes/get-prdebc', methods=['POST'])
@login_required
def get_prdebc():

    resource_id = request.json.get('resource_id', '').strip()
    product_type = request.json.get('product_type', '').strip()
    if not resource_id:
        return jsonify({'success': False, 'message': 'Thiếu Resource ID'})
    if not product_type:
        return jsonify({'success': False, 'message': 'Thiếu Product Type'})

    try:
        query = """
            SELECT
                m_elem->>'station'                 AS machno,
                cr.work_order                      AS mesid,
                mr.id                              AS barcode,
                mr.product_id                      AS partno,
                mr.quantity                        AS qty,
                fr_elem->>'resource_id'            AS bacode,
                fr_elem->>'product_id'             AS itnbr,
                fr_elem->>'quantity'               AS mqty,
                to_char(to_timestamp(mr.created_at / 1000000000.0) AT TIME ZONE 'Asia/Ho_Chi_Minh', 'HH24:MI:SS') AS intime,
                to_char(to_timestamp(mr.created_at / 1000000000.0) AT TIME ZONE 'Asia/Ho_Chi_Minh', 'YYYYMMDD') AS indat,
                mr.created_by                      AS usrno
            FROM kvmes.material_resource mr
            JOIN kvmes.feed_record fr
                ON fr.id = ANY (mr.feed_records_id)
            CROSS JOIN LATERAL jsonb_array_elements(fr.materials) AS m_elem
            CROSS JOIN LATERAL jsonb_array_elements(m_elem->'feed_resources') AS fr_elem
            LEFT JOIN kvmes.collect_record cr
                ON cr.resource_oid = mr.oid
                AND cr.station = m_elem->>'station'
            LEFT JOIN kvmes.work_order wo
                ON TRIM(wo.id) = TRIM(cr.work_order)
            WHERE mr.id = %s
                AND mr.product_type = %s
        """
        result, column_names = execute_pg_select_query(query, (resource_id, product_type))
        serialized_result = [serialize_row(list(row)) for row in result] if result else []
        return jsonify({'success': True, 'result': serialized_result, 'columns': column_names})

    except Exception as e:
        return jsonify({'success': False, 'message': f'Lỗi: {str(e)}'})


def build_reprint_label_pdf_buffer(raw_barcode: str, env: str = None):
    """
    Sinh buffer PDF in lại tem chuẩn MES cho barcode chỉ định.
    Hỗ trợ định tuyến database động KV1 (198.1.1.92) hoặc KV2 (198.1.10.85).
    Trả về: (pdf_io: io.BytesIO, final_barcode: str)
    """
    barcode = str(raw_barcode or '').strip()
    if not barcode:
        raise ValueError('Thiếu Barcode')

    target_env = (env or get_current_db_env() or 'KV2').strip().upper()
    if target_env not in ('KV1', 'KV2'):
        target_env = 'KV2'

    query_mr = """
        SELECT
            mr.id,
            mr.oid,
            mr.product_id,
            mr.product_type,
            mr.quantity,
            mr.created_at,
            mr.expiry_time,
            mr.station,
            mr.info,
            cr.sequence,
            cr.work_order,
            cr.detail->>'quantity' AS cr_quantity,
            mr.initial_quantity
        FROM kvmes.material_resource mr
        LEFT JOIN kvmes.collect_record cr ON cr.resource_oid = mr.oid
        LEFT JOIN kvmes.work_order wo ON wo.id = TRIM(cr.work_order)::character(20)
        WHERE mr.id = %s
        ORDER BY wo.reserved_date DESC NULLS LAST, cr.sequence ASC, cr.created_at DESC NULLS LAST
        LIMIT 1;
    """
    def _run_pg_query(sql, params):
        conn_fn = get_pg_kv1_connection if target_env == 'KV1' else get_pg_prod_connection
        with conn_fn() as conn:
            cursor = conn.cursor()
            cursor.execute(sql, params)
            rows = cursor.fetchall()
            cursor.close()
            return rows

    result = _run_pg_query(query_mr, (barcode,))
    if not result and str(barcode).strip() != barcode:
        result = _run_pg_query(query_mr, (str(barcode).strip(),))
    if not result:
        raise LookupError(f'Không tìm thấy dữ liệu tem cho barcode: {barcode} trên hệ thống {target_env}')

    row = result[0]
    (mr_id, mr_oid, product_id, product_type, quantity,
     created_at, expiry_time, station, info, cr_seq, cr_wo,
     cr_quantity, mr_initial_quantity) = row

    info_dict = info if isinstance(info, dict) else {}
    prod_info = info_dict.get('production_info') or {}

    # 1. Station
    final_station = (station or '').strip() or prod_info.get('station', '') or ''
    next_station = prod_info.get('next_station', '') or 'next_station'

    # 2. Lot number
    lot_number = info_dict.get('lot_number', '') or ''

    # 3. Production time
    prod_time_str = ''
    if created_at:
        try:
            prod_time_str = datetime.fromtimestamp(int(created_at) / 1e9, tz=VN_TZ).strftime('%Y-%m-%d %H:%M:%S')
        except Exception:
            pass
    if not prod_time_str and prod_info.get('production_time'):
        raw_pt = prod_info['production_time']
        try:
            dt = datetime.fromisoformat(str(raw_pt).replace('Z', '+00:00'))
            prod_time_str = dt.astimezone(VN_TZ).strftime('%Y-%m-%d %H:%M:%S')
        except Exception:
            prod_time_str = str(raw_pt)[:19].replace('T', ' ')

    # 4. Expiry time
    exp_time_str = ''
    if expiry_time:
        try:
            exp_time_str = datetime.fromtimestamp(int(expiry_time) / 1e9, tz=VN_TZ).strftime('%Y-%m-%d %H:%M:%S')
        except Exception:
            pass

    # 5. Quantity: Lấy quantity từ collect_record (cr.detail->>'quantity') theo chuẩn api/barcodes/fetch-original-info
    clean_qty = ''
    target_qty = cr_quantity if (cr_quantity is not None and str(cr_quantity).strip() != '') else None
    if target_qty is None:
        target_qty = mr_initial_quantity
    if target_qty is None:
        target_qty = quantity

    if target_qty is not None and str(target_qty).strip() != '':
        try:
            clean_qty = f"{float(target_qty):g}"
        except Exception:
            clean_qty = str(target_qty).strip()

    # 6. Sequence
    sequence = cr_seq if cr_seq is not None else ''

    # 7. Recipe ID & Specs (truy vấn đúng DB theo target_env KV1/KV2)
    recipe_id = prod_info.get('recipe_id') or ''
    if not recipe_id and cr_wo:
        wo_res = _run_pg_query(
            "SELECT recipe_id FROM kvmes.work_order WHERE btrim(id) = btrim(%s) LIMIT 1;",
            (str(cr_wo).strip(),)
        )
        if wo_res and wo_res[0] and wo_res[0][0]:
            recipe_id = wo_res[0][0]

    recipe_notes = None
    recipe_ptype = None
    if recipe_id:
        rec_res = _run_pg_query(
            "SELECT note, product_type FROM kvmes.recipe WHERE id = %s LIMIT 1;",
            (recipe_id,)
        )
        if rec_res and rec_res[0]:
            recipe_notes = rec_res[0][0]
            recipe_ptype = rec_res[0][1]

    if not recipe_notes and product_id:
        rec_res = _run_pg_query(
            "SELECT note, product_type FROM kvmes.recipe WHERE product_id = %s ORDER BY released_at DESC LIMIT 1;",
            (product_id,)
        )
        if rec_res and rec_res[0]:
            recipe_notes = rec_res[0][0]
            recipe_ptype = rec_res[0][1]

    final_product_type = str(product_type or '').strip().upper() or str(recipe_ptype or '').strip().upper()

    from tools.label_printer import parse_recipe_specs, generate_label_pdf
    specs = parse_recipe_specs(recipe_notes, product_type=final_product_type)

    label_data = {
        "station": final_station,
        "next_station": next_station,
        "product_id": product_id or '',
        "lot_number": lot_number,
        "production_time": prod_time_str,
        "expiry_time": exp_time_str,
        "quantity": clean_qty,
        "sequence": sequence,
        "barcode": mr_id or barcode,
        "recipe_id": recipe_id,
        "specs": specs
    }

    pdf_io = generate_label_pdf(label_data)
    return pdf_io, (mr_id or barcode)


def send_cups_print_job(printer_name: str, pdf_bytes: bytes, job_name: str = "reprint_label.pdf", user_name: str = "kdmes", env: str = None) -> dict:
    """
    Gửi lệnh in trực tiếp tới hàng đợi CUPS 2.4.7:
      - KV1: https://198.1.1.92:631/printers/{printer_name} (Basic Auth root:kenda)
      - KV2: https://198.1.10.85:631/printers/{printer_name} (Basic Auth root:kenda)
    sử dụng chuẩn Internet Printing Protocol (IPP 2.0 RFC 8011).
    """
    try:
        import struct
        import urllib3
        import requests
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

        clean_printer = str(printer_name or '').strip()
        if not clean_printer:
            return {'success': False, 'message': 'Tên máy in CUPS không hợp lệ'}

        target_env = (env or get_current_db_env() or 'KV2').strip().upper()
        if target_env not in ('KV1', 'KV2'):
            target_env = 'KV2'
        cups_host = "198.1.1.92" if target_env == 'KV1' else "198.1.10.85"

        # 1. IPP Header: Version 2.0 (0x0200), Operation Print-Job (0x0002), Request-ID 1 (0x00000001)
        # Operation attributes tag: 0x01
        payload = bytearray(b'\x02\x00\x00\x02\x00\x00\x00\x01\x01')

        def add_attr(tag: int, name: str, value: str):
            payload.append(tag)
            payload.extend(struct.pack('>H', len(name)))
            payload.extend(name.encode('utf-8'))
            val_bytes = value.encode('utf-8')
            payload.extend(struct.pack('>H', len(val_bytes)))
            payload.extend(val_bytes)

        add_attr(0x47, 'attributes-charset', 'utf-8')
        add_attr(0x48, 'attributes-natural-language', 'en')
        printer_uri = f"ipp://{cups_host}:631/printers/{clean_printer}"
        add_attr(0x45, 'printer-uri', printer_uri)
        add_attr(0x42, 'requesting-user-name', user_name or 'kdmes')
        add_attr(0x42, 'job-name', job_name or 'reprint_label.pdf')
        add_attr(0x49, 'document-format', 'application/pdf')

        # End of attributes tag: 0x03
        payload.append(0x03)
        # Gắn dữ liệu file PDF
        payload.extend(pdf_bytes)

        url = f"https://{cups_host}:631/printers/{clean_printer}"
        resp = requests.post(
            url,
            headers={'Content-Type': 'application/ipp'},
            data=bytes(payload),
            auth=('root', 'kenda'),
            verify=False,
            timeout=10
        )

        if resp.status_code != 200:
            return {
                'success': False,
                'message': f"Máy chủ CUPS trả về HTTP {resp.status_code}: {resp.text[:120]}"
            }

        resp_data = resp.content
        if len(resp_data) < 8:
            return {'success': False, 'message': 'Phản hồi IPP từ CUPS không hợp lệ (độ dài quá ngắn)'}

        version, status_code, request_id = struct.unpack('>HHI', resp_data[:8])
        if status_code not in (0x0000, 0x0001):
            status_msg = ''
            try:
                pos_err = 8
                while pos_err < len(resp_data):
                    t = resp_data[pos_err]
                    pos_err += 1
                    if t in (0x01, 0x02, 0x03, 0x04, 0x05):
                        if t == 0x03:
                            break
                        continue
                    if pos_err + 2 > len(resp_data):
                        break
                    n_len = struct.unpack('>H', resp_data[pos_err:pos_err+2])[0]
                    pos_err += 2
                    attr_n = resp_data[pos_err:pos_err+n_len].decode('utf-8', errors='ignore')
                    pos_err += n_len
                    if pos_err + 2 > len(resp_data):
                        break
                    v_len = struct.unpack('>H', resp_data[pos_err:pos_err+2])[0]
                    pos_err += 2
                    attr_v = resp_data[pos_err:pos_err+v_len].decode('utf-8', errors='ignore')
                    pos_err += v_len
                    if attr_n in ('status-message', 'detailed-status-message') and attr_v:
                        status_msg = attr_v
                        break
            except Exception:
                pass
            err_detail = f" ({status_msg})" if status_msg else ""
            return {
                'success': False,
                'message': f"CUPS từ chối lệnh in với mã IPP: 0x{status_code:04x}{err_detail}"
            }

        job_id = None
        pos = 8
        while pos < len(resp_data):
            tag = resp_data[pos]
            pos += 1
            if tag in (0x01, 0x02, 0x03, 0x04, 0x05):
                if tag == 0x03:
                    break
                continue
            if pos + 2 > len(resp_data):
                break
            name_len = struct.unpack('>H', resp_data[pos:pos+2])[0]
            pos += 2
            name = resp_data[pos:pos+name_len].decode('utf-8', errors='ignore')
            pos += name_len
            if pos + 2 > len(resp_data):
                break
            val_len = struct.unpack('>H', resp_data[pos:pos+2])[0]
            pos += 2
            raw_val = resp_data[pos:pos+val_len]
            pos += val_len

            if name == 'job-id' and tag == 0x21 and val_len == 4:
                job_id = struct.unpack('>i', raw_val)[0]
                break

        return {
            'success': True,
            'job_id': job_id,
            'status': 'successful-ok',
            'printer_name': clean_printer
        }
    except requests.exceptions.Timeout:
        return {'success': False, 'message': 'Kết nối tới máy chủ CUPS (198.1.10.85:631) bị timeout'}
    except requests.exceptions.ConnectionError:
        return {'success': False, 'message': 'Không thể kết nối tới máy chủ CUPS (198.1.10.85:631)'}
    except Exception as e:
        return {'success': False, 'message': f'Lỗi khi gửi lệnh in IPP: {str(e)}'}


@app.route('/api/barcodes/reprint-label-pdf', methods=['POST', 'GET'])
@login_required
def api_reprint_label_pdf():
    """Xuất file PDF in lại tem chuẩn MES (Code 39, Arial, 2L-00-014, Dynamic Specs)."""
    try:
        data = request.get_json(silent=True) or {}
        raw_barcode = str(data.get('barcode') or data.get('id') or request.args.get('barcode') or '').strip()
        if not raw_barcode:
            return jsonify({'success': False, 'message': 'Thiếu Barcode'}), 400

        target_env = str(data.get('env') or request.args.get('env') or request.headers.get('X-DB-Env') or get_current_db_env() or 'KV2').strip().upper()
        if target_env not in ('KV1', 'KV2'):
            target_env = 'KV2'
        pdf_io, final_barcode = build_reprint_label_pdf_buffer(raw_barcode, env=target_env)

        # Ghi log in lại tem vào \\198.1.10.2\Vitinh\Thu\QUAN TRONG KHONG XOA\reprint_label_log.txt
        client_ip = get_client_ip()
        client_username = str(data.get('username') or request.args.get('username') or session.get('username') or 'Unknown').strip()
        append_reprint_label_log(client_ip, final_barcode, username=client_username, note='Thành công')

        return send_file(
            pdf_io,
            mimetype='application/pdf',
            as_attachment=True,
            download_name=f'Tem_{final_barcode}.pdf'
        )
    except LookupError as le:
        return jsonify({'success': False, 'message': str(le)}), 404
    except ValueError as ve:
        return jsonify({'success': False, 'message': str(ve)}), 400
    except Exception as e:
        logger.error(f"Lỗi api_reprint_label_pdf: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Lỗi tạo file PDF tem: {str(e)}'}), 500


def resolve_reprint_log_target(explicit_target=None) -> str:
    """Xác định DB lưu log in lại tem: 'kv1_106' (198.1.1.106) hoặc 'erp_1033' (198.1.10.33)."""
    if explicit_target in ('kv1_106', 'erp_1033'):
        return explicit_target
    try:
        from flask import has_request_context
        if has_request_context():
            header_tgt = (request.headers.get('X-Reprint-Log-Target') or '').strip()
            if header_tgt in ('kv1_106', 'erp_1033'):
                return header_tgt
            data = request.get_json(silent=True)
            if isinstance(data, dict):
                body_tgt = str(data.get('log_target') or '').strip()
                if body_tgt in ('kv1_106', 'erp_1033'):
                    return body_tgt
            q_tgt = (request.args.get('log_target') or '').strip()
            if q_tgt in ('kv1_106', 'erp_1033'):
                return q_tgt
            referer = request.referrer or request.headers.get('Referer') or ''
            if '198.1.1.106' in referer:
                return 'kv1_106'
            if '198.1.9.245:8011' in referer:
                return 'erp_1033'
            cookie_tgt = (request.cookies.get('kdmes_reprint_log_target') or '').strip()
            if cookie_tgt in ('kv1_106', 'erp_1033'):
                return cookie_tgt
    except Exception:
        pass
    return 'erp_1033'


def append_reprint_label_log(ip: str, barcode: str, username: str = None, note: str = "Thành công", log_target: str = None):
    """Ghi log in lại tem vào InLaiTemKD_Log trên 198.1.1.106/Log_InLaiTem_MESKD (link 1.106:8011) hoặc 198.1.10.33/erp."""
    try:
        resolved_target = resolve_reprint_log_target(log_target)
        now_str = datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        clean_barcode = str(barcode or '').strip()
        clean_user = str(username or 'Unknown').strip()
        clean_ip = str(ip or 'Unknown').strip()
        clean_note = str(note or 'Thành công').replace('\r', ' ').replace('\n', ' ').strip()
        if len(clean_note) > 1000:
            clean_note = clean_note[:997] + '...'

        insert_sql = """
            INSERT INTO [dbo].[InLaiTemKD_Log] ([barcode], [username], [ip], [intime], [note])
            VALUES (?, ?, ?, ?, ?);
        """
        conn_factory = get_kv1_log_mssql_connection if resolved_target == 'kv1_106' else None
        execute_mssql_dml_query(insert_sql, (clean_barcode, clean_user, clean_ip, now_str, clean_note), conn_factory=conn_factory)
    except Exception as e:
        logger.error(f"[REPRINT_LABEL_LOG_ERROR] Lỗi khi ghi log In lại tem vào SQL Server: {e}", exc_info=True)


@app.route('/api/reprint-label-log/get-log', methods=['GET', 'POST'])
@login_required
def api_reprint_label_log_get_log():
    """Truy vấn lịch sử In lại tem từ cả 2 DB: 198.1.1.106 (KV1) và 198.1.10.33 (KV2)."""
    try:
        data = request.get_json(silent=True) or {}
        filter_keyword = str(data.get('barcode') or data.get('keyword') or request.args.get('barcode') or '').strip().lower()

        query = """
            SELECT 
                [id],
                [barcode],
                [username],
                [ip],
                CONVERT(VARCHAR(19), [intime], 120) AS intime,
                [note]
            FROM [dbo].[InLaiTemKD_Log]
            ORDER BY [id] DESC;
        """

        def _query_log_source(location_label, conn_factory):
            rows, _ = execute_mssql_select_query(query, conn_factory=conn_factory)
            out = []
            for r in (rows or []):
                rec_id = r[0]
                b_code = str(r[1] or '')
                u_name = str(r[2] or '')
                c_ip = str(r[3] or '')
                i_time = str(r[4] or '')
                c_note = str(r[5] or 'Thành công')

                if filter_keyword:
                    combined = f"{rec_id} {location_label} {b_code} {c_note} {u_name} {c_ip}".lower()
                    if filter_keyword not in combined:
                        continue

                out.append({
                    'id': rec_id,
                    'line_no': rec_id,
                    'location': location_label,
                    'timestamp': i_time,
                    'ip': c_ip,
                    'username': u_name,
                    'barcode': b_code,
                    'note': c_note
                })
            return out

        sources = [('KV1', get_kv1_log_mssql_connection), ('KV2', None)]
        records = []
        source_errors = []
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = {executor.submit(_query_log_source, loc, cf): loc for loc, cf in sources}
            for fut in as_completed(futures):
                loc = futures[fut]
                try:
                    records.extend(fut.result())
                except Exception as src_err:
                    logger.warning(f"[REPRINT_LABEL_LOG_LOG_WARN] Lỗi đọc log từ {loc}: {src_err}")
                    source_errors.append(f"{loc}: {src_err}")

        if len(source_errors) == len(sources):
            raise RuntimeError("; ".join(source_errors))

        records.sort(key=lambda rec: (rec.get('timestamp') or '', int(rec.get('id') or 0)), reverse=True)

        return jsonify({
            'success': True,
            'total': len(records),
            'records': records,
            'columns': ['Thời gian in (UTC+7)', 'Location', 'IP', 'Người in', 'Barcode', 'Ghi chú']
        })
    except Exception as e:
        logger.error(f"[REPRINT_LABEL_LOG_LOG_ERROR] Lỗi truy vấn bảng InLaiTemKD_Log: {e}", exc_info=True)
        return jsonify({
            'success': False,
            'message': f"Lỗi đọc dữ liệu nhật ký in tem: {str(e)}",
            'records': [],
            'total': 0
        }), 500


def check_reprint_account_permission(username: str):
    """Không áp dụng giới hạn phân quyền khi in lại tem."""
    uname = str(username or '').strip()
    return True, uname or 'Unknown', 200


@app.route('/api/barcodes/print-label-cups', methods=['POST'])
@login_required
def api_print_label_cups():
    """Gửi lệnh in trực tiếp đến máy in CUPS 2.4.7 qua IPP 2.0 (Ghi nhận log cả Thành công và Thất bại)."""
    client_ip = get_client_ip()
    raw_barcode = ''
    client_username = ''
    try:
        data = request.get_json(silent=True) or {}
        raw_barcode = str(data.get('barcode') or data.get('id') or '').strip()
        printer_name = str(data.get('printer_name') or '').strip()
        client_username = str(data.get('username') or request.args.get('username') or session.get('username') or '').strip()

        if not raw_barcode:
            append_reprint_label_log(client_ip, 'Unknown', username=client_username or 'Unknown', note="Thất bại, Thiếu mã Barcode để in tem")
            return jsonify({'success': False, 'message': 'Thiếu mã Barcode để in tem'}), 400
        if not printer_name:
            append_reprint_label_log(client_ip, raw_barcode, username=client_username or 'Unknown', note="Thất bại, Thiếu tên máy in CUPS")
            return jsonify({'success': False, 'message': 'Thiếu tên máy in CUPS'}), 400

        target_env = str(data.get('env') or request.args.get('env') or request.headers.get('X-DB-Env') or get_current_db_env() or 'KV2').strip().upper()
        if target_env not in ('KV1', 'KV2'):
            target_env = 'KV2'

        pdf_io, final_barcode = build_reprint_label_pdf_buffer(raw_barcode, env=target_env)
        pdf_bytes = pdf_io.getvalue()

        user_name = client_username if client_username else (session.get('username') or 'kdmes')
        result = send_cups_print_job(printer_name, pdf_bytes, job_name=f"Tem_{final_barcode}.pdf", user_name=user_name, env=target_env)

        if not result.get('success'):
            err_msg = result.get('message', 'Lỗi gửi lệnh in tới CUPS')
            append_reprint_label_log(client_ip, final_barcode, username=client_username, note=f"Thất bại, {err_msg}")
            return jsonify({
                'success': False,
                'message': err_msg,
                'printer_name': printer_name
            }), 502

        # Ghi log in lại tem khi lệnh in CUPS thành công
        append_reprint_label_log(client_ip, final_barcode, username=client_username, note="Thành công")

        return jsonify({
            'success': True,
            'message': f"Đã gửi lệnh in tem {final_barcode} tới máy in {printer_name} thành công!",
            'printer_name': printer_name,
            'job_id': result.get('job_id'),
            'status': result.get('status')
        })
    except LookupError as le:
        err_msg = str(le)
        append_reprint_label_log(client_ip, raw_barcode or 'Unknown', username=client_username or 'Unknown', note=f"Thất bại, {err_msg}")
        return jsonify({'success': False, 'message': err_msg}), 404
    except ValueError as ve:
        err_msg = str(ve)
        append_reprint_label_log(client_ip, raw_barcode or 'Unknown', username=client_username or 'Unknown', note=f"Thất bại, {err_msg}")
        return jsonify({'success': False, 'message': err_msg}), 400
    except Exception as e:
        err_msg = str(e)
        logger.error(f"Lỗi api_print_label_cups: {e}", exc_info=True)
        append_reprint_label_log(client_ip, raw_barcode or 'Unknown', username=client_username or 'Unknown', note=f"Thất bại, {err_msg}")
        return jsonify({'success': False, 'message': f"Lỗi xử lý in CUPS: {err_msg}"}), 500


_p8300_printers_cache = {
    'timestamp': 0,
    'data': []
}

@app.route('/api/printers/p8300', methods=['GET'])
def api_get_p8300_printers():
    """Lấy danh sách máy in PCR từ SQL Server 10.33 [P8300].[dbo].[P8300_Printer]."""
    now = time.time()
    if _p8300_printers_cache['data'] and (now - _p8300_printers_cache['timestamp'] < 60):
        return jsonify({
            'success': True,
            'printers': _p8300_printers_cache['data'],
            'count': len(_p8300_printers_cache['data']),
            'cached': True
        })

    try:
        query = """
            SELECT DISTINCT printername, description, ptype, factory
            FROM [P8300].[dbo].[P8300_Printer]
            WHERE ptype != 'G' AND factory = 'PCR'
            ORDER BY description, printername
        """
        rows, cols = execute_mssql_select_query(query)
        printers = [dict(zip(cols, r)) for r in rows]
        _p8300_printers_cache['data'] = printers
        _p8300_printers_cache['timestamp'] = now
        return jsonify({
            'success': True,
            'printers': printers,
            'count': len(printers),
            'cached': False
        })
    except Exception as e:
        logger.error(f"Lỗi api_get_p8300_printers: {e}", exc_info=True)
        if _p8300_printers_cache['data']:
            return jsonify({
                'success': True,
                'printers': _p8300_printers_cache['data'],
                'count': len(_p8300_printers_cache['data']),
                'cached': True,
                'stale': True
            })
        return jsonify({'success': False, 'message': str(e), 'printers': []}), 500


def _format_epoch_nanos_to_iso(nanos):
    if not nanos:
        return ''
    try:
        dt = datetime.fromtimestamp(nanos / 1_000_000_000, tz=timezone.utc)
        return dt.strftime('%Y-%m-%dT%H:%M:%S.000Z')
    except Exception:
        return str(nanos)

def _format_dt_to_iso(dt_val):
    if not dt_val:
        return ''
    if isinstance(dt_val, str):
        return dt_val
    try:
        if dt_val.tzinfo:
            dt_utc = dt_val.astimezone(timezone.utc)
        else:
            dt_utc = dt_val.replace(tzinfo=timezone.utc)
        return dt_utc.strftime('%Y-%m-%dT%H:%M:%S.000Z')
    except Exception:
        return str(dt_val)

def _format_date_str(dt_val):
    if not dt_val:
        return ''
    if isinstance(dt_val, str):
        return dt_val[:10]
    try:
        return dt_val.strftime('%Y-%m-%d')
    except Exception:
        return str(dt_val)[:10]

def _format_stock_qty(qty):
    if qty is None or qty == '':
        return ''
    try:
        f_qty = float(qty)
        if f_qty.is_integer():
            return str(int(f_qty))
        return f"{f_qty:g}"
    except Exception:
        return str(qty)

def _execute_material_where_used(resource_id: str, product_id: str = '') -> list:
    """Tra cứu các thành phẩm/vật liệu cấp trên đã sử dụng nguyên liệu này (Where-Used / Trace Forward).
    Tối ưu hóa siêu tốc qua B-tree created_at + array overlap (&&) và GIN index materials,
    tốc độ truy vấn < 200ms thay vì bị bẫy Parallel Index Scan Backward 1.1 phút."""
    if not resource_id:
        return []

    # 1. Tìm các feed_record đã tiêu hao nguyên liệu này (tận dụng GIN index materials)
    json_pattern = json.dumps([{"feed_resources": [{"resource_id": resource_id}]}])
    sql_feed_search = """
        SELECT id, operator_id, time 
        FROM kvmes.feed_record 
        WHERE materials @> %s::jsonb
        ORDER BY time DESC
        LIMIT 50;
    """
    rows_feed, _ = execute_pg_select_query(sql_feed_search, (json_pattern,))
    if not rows_feed:
        return []

    feed_ids = [r[0] for r in rows_feed]
    feed_map = {r[0]: {'operator_id': r[1], 'time': r[2]} for r in rows_feed}
    feed_times = [r[2] for r in rows_feed if r[2]]

    p_rows = []
    # 2. Tra cứu trực tiếp trong material_resource
    # Nhận diện dòng chảy sản phẩm MES:
    # - Các bán thành phẩm (I: Inner Liner, P: Carcass Ply, S: Sidewall, T: Tread, W/W0/WO: Bead, B: Belt, N: Cap Ply, R: Squeeze, D: Ply)
    #   đều được cấp vào công đoạn thành hình lốp mộc -> Parent product_type = 'GREEN_TIRE'
    # - Lốp mộc (75... GREEN_TIRE) được đưa vào công đoạn lưu hóa -> Parent product_type = 'TIRE'
    expected_parent_type = None
    res_upper = resource_id.upper()
    if res_upper.startswith(('I', 'P', 'S', 'T', 'W', 'B', 'N', 'R', 'D')):
        expected_parent_type = 'GREEN_TIRE'
    elif res_upper.startswith('75'):
        expected_parent_type = 'TIRE'

    # Chiến lược 1: Dùng B-tree created_at kết hợp array overlap (&&) và lọc theo product_type.
    # Chỉ áp dụng khi khung giờ thu hẹp (<= 48h) giúp quét chính xác khoảng thời gian lốp được sản xuất, tốc độ < 50ms.
    if feed_times:
        timestamps = [t.timestamp() for t in feed_times]
        min_ts = min(timestamps)
        max_ts = max(timestamps)
        # Chỉ quét bằng created_at BETWEEN nếu khoảng thời gian hẹp (<= 48h) để tránh PostgreSQL bị bẫy quét bảng lớn
        if (max_ts - min_ts) <= 172800:
            t_start = int((min_ts - 14400) * 1e9)
            t_end = int((max_ts + 172800) * 1e9)

            if expected_parent_type:
                sql_parent_fast = """
                    SELECT id, product_id, product_type, quantity, status, expiry_time, standing_time, info, created_at, created_by, feed_records_id, oid
                    FROM kvmes.material_resource
                    WHERE created_at BETWEEN %s AND %s
                      AND product_type = %s
                      AND feed_records_id && %s::text[]
                    ORDER BY created_at DESC
                    LIMIT 50;
                """
                p_rows, _ = execute_pg_select_query(sql_parent_fast, (t_start, t_end, expected_parent_type, feed_ids))

            if not p_rows:
                sql_parent_fast_fallback = """
                    SELECT id, product_id, product_type, quantity, status, expiry_time, standing_time, info, created_at, created_by, feed_records_id, oid
                    FROM kvmes.material_resource
                    WHERE created_at BETWEEN %s AND %s
                      AND feed_records_id && %s::text[]
                    ORDER BY created_at DESC
                    LIMIT 50;
                """
                p_rows, _ = execute_pg_select_query(sql_parent_fast_fallback, (t_start, t_end, feed_ids))

    # Chiến lược 2 (Fallback an toàn): Dùng MATERIALIZED CTE với GIN trgm để tránh PostgreSQL bị bẫy Parallel Index Scan Backward 1.1 phút
    if not p_rows and feed_ids:
        patterns = [f'%{fid}%' for fid in feed_ids[:10]]
        if expected_parent_type:
            sql_parent_fallback = """
                WITH matched AS MATERIALIZED (
                    SELECT id, product_id, product_type, quantity, status, expiry_time, standing_time, info, created_at, created_by, feed_records_id, oid
                    FROM kvmes.material_resource
                    WHERE product_type = %s
                      AND kvmes.immutable_array_to_string(feed_records_id, ' ') LIKE ANY(%s)
                )
                SELECT * FROM matched
                ORDER BY created_at DESC
                LIMIT 50;
            """
            p_rows, _ = execute_pg_select_query(sql_parent_fallback, (expected_parent_type, patterns))

        if not p_rows:
            sql_parent_fallback_any = """
                WITH matched AS MATERIALIZED (
                    SELECT id, product_id, product_type, quantity, status, expiry_time, standing_time, info, created_at, created_by, feed_records_id, oid
                    FROM kvmes.material_resource
                    WHERE kvmes.immutable_array_to_string(feed_records_id, ' ') LIKE ANY(%s)
                )
                SELECT * FROM matched
                ORDER BY created_at DESC
                LIMIT 50;
            """
            p_rows, _ = execute_pg_select_query(sql_parent_fallback_any, (patterns,))

    if not p_rows:
        return []

    # Gom các oid cần bổ sung thông tin từ collect_record để batch query 1 lần duy nhất
    oids_to_lookup = []
    for p_row in p_rows:
        p_oid = p_row[11]
        p_info_raw = p_row[7]
        p_info = json.loads(p_info_raw) if isinstance(p_info_raw, str) else (p_info_raw or {})
        prod_info = p_info.get('production_info', {}) if isinstance(p_info, dict) else {}
        lot_number = str(p_info.get('lot_number') or '')
        station_id = str(prod_info.get('station') or '')
        if (not station_id or not lot_number) and p_oid:
            oids_to_lookup.append(p_oid)

    cr_map = {}
    if oids_to_lookup:
        sql_cr_batch = """
            SELECT resource_oid, station, lot_number, detail 
            FROM kvmes.collect_record 
            WHERE resource_oid = ANY(%s);
        """
        cr_rows, _ = execute_pg_select_query(sql_cr_batch, (oids_to_lookup,))
        for cr_r in (cr_rows or []):
            cr_oid, cr_st, cr_lot, cr_detail = cr_r
            if cr_oid not in cr_map:
                cr_map[cr_oid] = {
                    'station': str(cr_st or ''),
                    'lot_number': str(cr_lot or ''),
                    'operator_id': cr_detail.get('operator_id') if isinstance(cr_detail, dict) else ''
                }

    results = []
    seen_keys = set()

    for p_row in p_rows:
        p_id, p_pid, p_ptype, p_qty, p_st, p_exp, p_std, p_info_raw, p_cat, p_cby, p_fids, p_oid = p_row

        # Bỏ qua nếu là chính bản thân nguyên liệu đang tra cứu ở cùng công đoạn
        if p_id == resource_id and product_id and p_pid == product_id:
            continue

        key = (p_id, p_pid)
        if key in seen_keys:
            continue
        seen_keys.add(key)

        p_info = json.loads(p_info_raw) if isinstance(p_info_raw, str) else (p_info_raw or {})
        prod_info = p_info.get('production_info', {}) if isinstance(p_info, dict) else {}
        lot_number = str(p_info.get('lot_number') or '')
        station_id = str(prod_info.get('station') or '')

        # Tìm feed_record khớp để lấy thời gian cấp liệu và người thao tác
        matched_fid = None
        if isinstance(p_fids, list):
            for fid in p_fids:
                if fid in feed_map:
                    matched_fid = fid
                    break
        f_info = feed_map.get(matched_fid, {}) if matched_fid else (feed_map.get(feed_ids[0], {}) if feed_ids else {})
        f_time = f_info.get('time')
        prod_time_str = _format_dt_to_iso(f_time) if f_time else _format_epoch_nanos_to_iso(p_cat)
        prod_date_str = _format_date_str(f_time) if f_time else prod_time_str[:10]
        prod_staff = f_info.get('operator_id') or p_cby or ''

        # Bổ sung thông tin từ batch collect_record nếu thiếu
        if p_oid in cr_map:
            cr_data = cr_map[p_oid]
            if not station_id and cr_data.get('station'):
                station_id = cr_data['station']
            if not lot_number and cr_data.get('lot_number'):
                lot_number = cr_data['lot_number']
            if not prod_staff and cr_data.get('operator_id'):
                prod_staff = cr_data['operator_id']

        bound_users = [prod_staff] if prod_staff else []
        stock_qty = _format_stock_qty(p_qty)
        exp_time_val = _format_epoch_nanos_to_iso(p_exp)

        res_obj = {
            "abnormality": 0,
            "boundResourceUserIds": bound_users,
            "boundResourceUserIDs": bound_users,
            "carrierId": "",
            "causesOfAbnormalities": 0,
            "expiryTime": exp_time_val or '',
            "lotNumber": lot_number,
            "productId": p_pid or '',
            "productID": p_pid or '',
            "productType": p_ptype or '',
            "productionDate": prod_date_str,
            "productionId": lot_number,
            "productionQuantity": stock_qty or '1',
            "productionStaff": prod_staff,
            "productionTime": prod_time_str,
            "quantity": stock_qty or '1',
            "resourceId": p_id,
            "resourceID": p_id,
            "stationId": station_id,
            "stationID": station_id,
            "status": p_st,
            "stockQuantity": stock_qty or '1'
        }
        results.append(res_obj)

    return results

@app.route('/api/mes/material-where-used', methods=['GET', 'POST'])
@app.route('/api/mes/material-usage-history', methods=['GET', 'POST'])
@login_required
def get_mes_material_where_used():
    """API tra cứu nơi sử dụng nguyên liệu (Where-Used / Trace Forward),
    tìm các bán thành phẩm hoặc thành phẩm đầu ra đã tiêu hao nguyên liệu này."""
    if request.method == 'POST':
        payload = request.get_json(silent=True) or {}
        resource_id = str(payload.get('resource_id') or payload.get('resourceID') or '').strip()
        product_id = str(payload.get('product_id') or payload.get('productID') or '').strip()
    else:
        resource_id = str(request.args.get('resource_id') or request.args.get('resourceID') or '').strip()
        product_id = str(request.args.get('product_id') or request.args.get('productID') or '').strip()

    if not resource_id:
        return jsonify({'success': False, 'message': 'Thiếu Resource ID', 'data': []}), 400

    try:
        results = _execute_material_where_used(resource_id, product_id)
        return jsonify({
            'success': True,
            'data': results
        })
    except Exception as e:
        logger.error(f"get_mes_material_where_used error ({resource_id}): {e}", exc_info=True)
        return jsonify({
            'success': False,
            'message': f"Lỗi tra cứu Where-Used: {str(e)}",
            'data': []
        }), 500

@app.route('/api/mes/material-history', methods=['POST'])
@login_required
def get_mes_material_history():
    payload = request.get_json(silent=True) or {}
    resource_id = str(payload.get('resource_id') or payload.get('resourceID') or '').strip()
    product_id = str(payload.get('product_id') or payload.get('productID') or '').strip()
    try:
        query_type = int(payload.get('type', 0))
    except (ValueError, TypeError):
        query_type = 0

    if not resource_id:
        return jsonify({'success': False, 'message': 'Thiếu Resource ID', 'data': []}), 400

    try:
        if query_type == 0:
            # 1. Tra cứu feed_records_id của barcode trong kvmes.material_resource
            if product_id:
                sql_mr = """
                    SELECT feed_records_id
                    FROM kvmes.material_resource
                    WHERE id = %s AND product_id = %s
                    ORDER BY updated_at DESC
                    LIMIT 1;
                """
                rows_mr, _ = execute_pg_select_query(sql_mr, (resource_id, product_id))
            else:
                rows_mr = []

            if not rows_mr:
                sql_mr_fallback = """
                    SELECT feed_records_id
                    FROM kvmes.material_resource
                    WHERE id = %s
                    ORDER BY updated_at DESC
                    LIMIT 1;
                """
                rows_mr, _ = execute_pg_select_query(sql_mr_fallback, (resource_id,))

            if not rows_mr or not rows_mr[0] or not rows_mr[0][0]:
                return jsonify({'success': True, 'data': []})

            feed_ids = rows_mr[0][0]
            if isinstance(feed_ids, str):
                feed_ids = [f.strip() for f in feed_ids.strip('{}').split(',') if f.strip()]
            elif not isinstance(feed_ids, (list, tuple)):
                feed_ids = list(feed_ids)

            if not feed_ids:
                return jsonify({'success': True, 'data': []})

            # 2. Truy vấn bảng kvmes.feed_record qua Primary Key (id)
            sql_feed = """
                SELECT id, operator_id, materials, time
                FROM kvmes.feed_record
                WHERE id = ANY(%s)
                ORDER BY time DESC;
            """
            rows_feed, _ = execute_pg_select_query(sql_feed, (feed_ids,))
            if not rows_feed:
                return jsonify({'success': True, 'data': []})

            child_feed_items = []
            child_res_ids = set()

            for f_row in rows_feed:
                f_id, f_op, f_mats_raw, f_time = f_row
                if not f_mats_raw:
                    continue
                f_mats = json.loads(f_mats_raw) if isinstance(f_mats_raw, str) else f_mats_raw
                if not isinstance(f_mats, list):
                    continue

                for m_site in f_mats:
                    if not isinstance(m_site, dict):
                        continue
                    site_station = m_site.get('station', '')
                    feed_res_list = m_site.get('feed_resources', [])

                    for res in feed_res_list:
                        if not isinstance(res, dict):
                            continue
                        c_rid = str(res.get('resource_id') or '').strip()
                        if not c_rid:
                            continue
                        child_res_ids.add(c_rid)
                        child_feed_items.append({
                            'feed_id': f_id,
                            'feed_op': f_op,
                            'feed_time': f_time,
                            'site_station': site_station,
                            'resource_id': c_rid,
                            'product_id': str(res.get('product_id') or '').strip(),
                            'product_type': str(res.get('product_type') or '').strip(),
                            'quantity': str(res.get('quantity') if res.get('quantity') is not None else ''),
                            'status': res.get('status', 1),
                            'expiry_time': str(res.get('expiry_time') or ''),
                            'bound_user': str(res.get('bound_resource_user_id') or f_op or '')
                        })

            if not child_feed_items:
                return jsonify({'success': True, 'data': []})

            # 3. Batch query chi tiết từng child barcode trong kvmes.material_resource qua index (id)
            sql_children = """
                SELECT id, product_id, product_type, quantity, status, expiry_time, standing_time, info, created_at, created_by
                FROM kvmes.material_resource
                WHERE id = ANY(%s);
            """
            rows_children, _ = execute_pg_select_query(sql_children, (list(child_res_ids),))

            child_mr_map = {}
            for c_row in rows_children:
                c_id, c_pid, c_ptype, c_qty, c_st, c_exp, c_std, c_info_raw, c_cat, c_cby = c_row
                c_info = json.loads(c_info_raw) if isinstance(c_info_raw, str) else (c_info_raw or {})
                key = (c_id, c_pid) if c_pid else c_id
                child_mr_map[key] = {
                    'id': c_id,
                    'product_id': c_pid,
                    'product_type': c_ptype,
                    'stock_quantity': _format_stock_qty(c_qty),
                    'status': c_st,
                    'expiry_time': c_exp,
                    'info': c_info,
                    'created_at': c_cat,
                    'created_by': c_cby
                }
                if c_id not in child_mr_map:
                    child_mr_map[c_id] = child_mr_map[key]

            # 4. Ghép kết quả theo đúng chuẩn MaterialHistory
            results = []
            for item in child_feed_items:
                c_rid = item['resource_id']
                c_pid = item['product_id']
                mr_info = child_mr_map.get((c_rid, c_pid)) or child_mr_map.get(c_rid) or {}
                raw_info = mr_info.get('info', {})
                prod_info = raw_info.get('production_info', {}) if isinstance(raw_info, dict) else {}

                lot_number = str(raw_info.get('lot_number') or '')
                station_id = str(prod_info.get('station') or item.get('site_station') or '')
                prod_staff = item.get('bound_user') or mr_info.get('created_by') or ''
                bound_users = [prod_staff] if prod_staff else []

                f_time = item.get('feed_time')
                prod_time_str = _format_dt_to_iso(f_time)
                prod_date_str = _format_date_str(f_time)

                exp_time_val = item.get('expiry_time')
                if not exp_time_val and mr_info.get('expiry_time'):
                    exp_time_val = _format_epoch_nanos_to_iso(mr_info.get('expiry_time'))

                stock_qty = mr_info.get('stock_quantity') or item.get('quantity')

                res_obj = {
                    "abnormality": 0,
                    "boundResourceUserIds": bound_users,
                    "boundResourceUserIDs": bound_users,
                    "carrierId": "",
                    "causesOfAbnormalities": 0,
                    "expiryTime": exp_time_val or '',
                    "lotNumber": lot_number,
                    "productId": c_pid or mr_info.get('product_id') or '',
                    "productID": c_pid or mr_info.get('product_id') or '',
                    "productType": item.get('product_type') or mr_info.get('product_type') or '',
                    "productionDate": prod_date_str,
                    "productionId": lot_number,
                    "productionQuantity": stock_qty,
                    "productionStaff": prod_staff,
                    "productionTime": prod_time_str,
                    "quantity": item.get('quantity') or '',
                    "resourceId": c_rid,
                    "resourceID": c_rid,
                    "stationId": station_id,
                    "stationID": station_id,
                    "status": item.get('status', 1),
                    "stockQuantity": stock_qty
                }
                results.append(res_obj)

            return jsonify({
                'success': True,
                'data': results
            })

        else:
            # TYPE 1: Tra cứu nguồn gốc ngược (Where this barcode was used)
            results = _execute_material_where_used(resource_id, product_id)
            return jsonify({
                'success': True,
                'data': results
            })

    except Exception as e:
        logger.error(f"get_mes_material_history error: {e}", exc_info=True)
        return jsonify({
            'success': False,
            'message': f"Lỗi tra cứu lịch sử vật liệu: {str(e)}",
            'data': []
        }), 500

@app.route('/api/manual-data-insertion/work-order/fetch-collect-records', methods=['POST'])
@login_required
def manual_data_insertion_fetch_collect_records():

    work_order_id = request.json.get('work_order_id', '').strip()
    if not work_order_id:
        return jsonify({'success': False, 'message': 'Thiếu Work Order ID'})

    try:
        # Work order info
        wo_query = """
            SELECT id, recipe_id, process_name, process_type, department_id, status,
                   station, reserved_date::text AS reserved_date, reserved_sequence,
                   information, updated_at, updated_by, created_at, created_by
            FROM kvmes.work_order
            WHERE id = %s
        """
        wo_result, wo_cols = execute_pg_select_query(wo_query, (work_order_id,))
        if not wo_result:
            return jsonify({'success': False, 'message': f'Không tìm thấy work order: {work_order_id}'})

        wo_row = dict(zip(wo_cols, wo_result[0]))

        import json as _json
        information = wo_row.get('information', {})

        if isinstance(information, str):
            information = _json.loads(information)

        product_id = information.get('product_id', '')
        if not product_id:
            parts = wo_row.get('recipe_id', '').split('-')
            product_id = parts[2] if len(parts) >= 3 else wo_row.get('recipe_id', '')

        # Toàn bộ collect_record
        cr_query = """
            SELECT work_order, sequence, lot_number, station, resource_oid,
                   detail, created_at, oid, work_date
            FROM kvmes.collect_record
            WHERE TRIM(work_order) = TRIM(%s)
            ORDER BY sequence ASC
        """
        cr_result, cr_cols = execute_pg_select_query(cr_query, (work_order_id,))

        cr_rows = []
        if cr_result:
            for row in cr_result:
                d = dict(zip(cr_cols, row))
                cr_rows.append({
                    'sequence':     d.get('sequence'),
                    'lot_number':   d.get('lot_number', ''),
                    'station':      d.get('station', ''),
                    'resource_oid': str(d.get('resource_oid', '')),
                    'work_date':    str(d.get('work_date', '')),
                    'created_at':   d.get('created_at'),
                })

        # Distinct lot_numbers để group
        lot_numbers = sorted(set(r['lot_number'] for r in cr_rows if r['lot_number']))

        return jsonify({
            'success':       True,
            'work_order':    wo_row,
            'recipe_id':     wo_row.get('recipe_id', ''),
            'product_id':    product_id,
            'reserved_date': wo_row.get('reserved_date', ''),
            'collect_records': cr_rows,
            'lot_numbers':   lot_numbers,
            'total':         len(cr_rows),
        })

    except Exception as e:
        return jsonify({'success': False, 'message': f'Lỗi: {str(e)}'})

@app.route('/api/manual-data-insertion/collect-record/material-resource-existed', methods=['POST'])
@login_required
def manual_data_insertion_check_material_resource_existed():

    data = request.get_json() or {}
    resource_ids = data.get('resource_ids', [])

    if not resource_ids:
        return jsonify({'success': True, 'existed_oids': []})

    resource_ids = [str(x).strip() for x in resource_ids if x is not None and str(x).strip()]
    resource_ids = list(dict.fromkeys(resource_ids))

    if not resource_ids:
        return jsonify({'success': True, 'existed_oids': []})

    try:
        query = """
            SELECT oid
            FROM kvmes.material_resource
            WHERE oid = ANY(%s)
        """
        result, column_names = execute_pg_select_query(query, (resource_ids,))
        existed_oids = [str(row[0]) for row in result] if result else []

        return jsonify({'success': True, 'existed_oids': existed_oids})

    except Exception as e:
        return jsonify({'success': False, 'message': f'Lỗi: {str(e)}'})
    
@app.route('/api/manual-data-insertion/prepare-insert-data', methods=['POST'])
@login_required
def manual_data_insertion_prepare():

    data          = request.get_json() or {}
    work_order_id = data.get('work_order_id', '').strip()
    recipe_id     = data.get('recipe_id', '').strip()  
    selected_oids = data.get('selected_oids', [])   # danh sách resource_oid user chọn
    selected_seqs = data.get('selected_seqs', [])   # danh sách sequence tương ứng
    product_id    = data.get('product_id', '').strip()
    reserved_date = data.get('reserved_date', '').strip()

    if not work_order_id or not selected_oids:
        return jsonify({'success': False, 'message': 'Thiếu thông tin đầu vào'})

    try:
        from datetime import datetime, timedelta
        import json as _json

        seq_list = [int(s) for s in selected_seqs if s is not None]
        if not seq_list:
            return jsonify({'success': False, 'message': 'Không có sequence nào được chọn'})

        seq_min = min(seq_list)
        seq_max = max(seq_list)

        # collect_record chỉ lấy các dòng được chọn (theo resource_oid)
        cr_query = """
            SELECT work_order, sequence, lot_number, station, resource_oid,
                   detail, created_at, oid, work_date
            FROM kvmes.collect_record
            WHERE TRIM(work_order) = TRIM(%s)
              AND sequence = ANY(%s)
            ORDER BY sequence ASC
        """
        cr_result, cr_cols = execute_pg_select_query(cr_query, (work_order_id, seq_list))

        # batch — lấy theo khoảng number chứa các sequence đã chọn
        batch_query = """
            SELECT work_order, "number", status,
                   updated_at, updated_by, records_id, records
            FROM kvmes.batch
            WHERE TRIM(work_order) = TRIM(%s)
              AND "number" = ANY(%s)
            ORDER BY "number" ASC
        """
        batch_result, batch_cols = execute_pg_select_query(batch_query, (work_order_id, seq_list))

        # feed_record
        fr_query = """
            SELECT fr.* FROM kvmes.feed_record fr
            WHERE fr.id IN (
                SELECT UNNEST(records_id)
                FROM kvmes.batch
                WHERE TRIM(work_order) = TRIM(%s)
                  AND "number" = ANY(%s)
            )
        """
        fr_result, fr_cols = execute_pg_select_query(fr_query, (work_order_id, seq_list))

        # material_resource (GREEN_TIRE)
        rd = datetime.strptime(reserved_date, '%Y-%m-%d')
        date_from = (rd - timedelta(days=500)).strftime('%Y-%m-%d') + ' 00:00:00'
        date_to   = (rd + timedelta(days=500)).strftime('%Y-%m-%d') + ' 23:59:59'

        mr_query = """
            SELECT oid, id, product_id, product_type, quantity, status, expiry_time,
                   info, warehouse_id, warehouse_location, updated_at, updated_by,
                   created_at, created_by, station, feed_records_id, batch_count, reprint_reason,
                   collected, erp_tire_barcode_synced, standing_time, initial_quantity
            FROM kvmes.material_resource mr
            WHERE mr.product_id LIKE %s AND mr.id like '7%'
              AND LENGTH(mr.id) < 20
              AND mr.product_type = 'GREEN_TIRE'
              AND NOT EXISTS (
                  SELECT 1 FROM kvmes.material_resource mr2
                  WHERE mr2.id = mr.id AND mr2.product_type = 'TIRE'
              )
              AND to_timestamp(mr.created_at / 1000000000.0) AT TIME ZONE 'Asia/Ho_Chi_Minh'
                  BETWEEN %s AND %s
        """
        mr_result, mr_cols = execute_pg_select_query(
            mr_query, (f'%{product_id}%', date_from, date_to)
        )

        cr_count = len(cr_result) if cr_result else 0
        mr_slice = mr_result[:cr_count] if mr_result else []

        # batch map: sequence → feed_record id
        batch_map = {}
        if batch_result:
            for brow in batch_result:
                bdict = dict(zip(batch_cols, brow))
                rids  = bdict.get('records_id') or []
                batch_map[int(bdict['number'])] = rids[0] if rids else None

        # Build insert rows
        insert_rows = []
        for i, cr_row in enumerate(cr_result or []):
            cr_dict  = dict(zip(cr_cols, cr_row))
            mr_dict  = dict(zip(mr_cols, mr_slice[i])) if i < len(mr_slice) else {}
            sequence = int(cr_dict.get('sequence', 0))
            fr_id    = batch_map.get(sequence)

            production_time = cr_dict.get('created_at')

            info = {
                "unit": "",
                "grade": "",
                "remark": "",
                "purchase": {
                    "item_no": "",
                    "order_no": "",
                    "delivery_count": ""
                },
                "change_log": None,
                "lot_number": str(cr_dict.get('lot_number') or ""),
                "min_dosage": "0",
                "hold_reason": 0,
                "inspections": None,
                "deferrals_count": 0,
                "production_info": {
                    "station": str(cr_dict.get('station') or ""),
                    "recipe_id": recipe_id,
                    "next_station": "",
                    "process_name": "Tire-building",
                    "process_type": "PRODUCE",
                    "production_time": production_time
                },
                "planned_quantity": "0",
                "additional_fields": None
            }

            insert_rows.append({
                '_sequence':              sequence,
                'oid':                    str(cr_dict.get('resource_oid', '')),
                'id':                     str(mr_dict.get('id', '')),
                'product_id':             product_id,
                'product_type':           'TIRE',
                'quantity':               1.0,
                'status':                 3,
                'expiry_time':            mr_dict.get('expiry_time'),
                'info':                   info,
                'warehouse_id':           ' ',
                'warehouse_location':     ' ',
                'updated_at':             mr_dict.get('updated_at'),
                'updated_by':             'p8500',
                'created_at':             mr_dict.get('created_at'),
                'created_by':             mr_dict.get('created_by'),
                'station':                str(cr_dict.get('station', '')),
                'feed_records_id':        f'{{{fr_id}}}' if fr_id else '{}',
                'batch_count':            0,
                'reprint_reason':         0,
                'collected':              True,
                'erp_tire_barcode_synced': False,
                'standing_time':          mr_dict.get('standing_time'),
                'initial_quantity':       1,
            })

        return jsonify({
            'success':       True,
            'insert_rows':   insert_rows,
            'product_id':    product_id,
            'reserved_date': reserved_date,
            'cr_count':      cr_count,
            'mr_count':      len(mr_result) if mr_result else 0,
        })

    except Exception as e:
        return jsonify({'success': False, 'message': f'Lỗi: {str(e)}'})

@app.route('/api/manual-data-insertion/insert-material', methods=['POST'])
@login_required
def manual_data_insertion_execute():

    data        = request.get_json() or {}

    default_cols_order = [
            'oid', 'id', 'product_id', 'product_type', 'quantity', 'status',
            'expiry_time', 'info', 'warehouse_id', 'warehouse_location',
            'updated_at', 'updated_by', 'created_at', 'created_by', 'station',
            'feed_records_id', 'batch_count', 'reprint_reason', 'collected',
            'erp_tire_barcode_synced', 'standing_time', 'initial_quantity']
    
    insert_rows = data.get('insert_rows', [])

    if isinstance(insert_rows, dict):
        insert_rows = [insert_rows]

    if not isinstance(insert_rows, list) or not insert_rows:
        return jsonify({
            'success': False,
            'message': 'Không có dữ liệu để insert'
        })

    normalized_rows = []

    for original_row in insert_rows:

        if not isinstance(original_row, dict):
            continue

        row = dict(original_row)

        is_special_bead_wire = bool(
            row.get('_special_bead_wire')
        )

        if (
            is_special_bead_wire
            and str(row.get('id') or '').startswith('7')
            and float(row.get('quantity') or 0) > 1
        ):
            if not row.get('oid'):
                row['oid'] = str(uuid.uuid4())

        info_val = row.get('info')

        if isinstance(info_val, dict):
            row['info'] = json.dumps(
                info_val,
                ensure_ascii=False
            )

        normalized_rows.append(row)

    if not normalized_rows:
        return jsonify({
            'success': False,
            'message': 'Không có dòng dữ liệu hợp lệ để insert'
        })

    cols_order = [
        c
        for c in default_cols_order
        if any(c in row for row in normalized_rows)
    ]

    if not cols_order:
        return jsonify({
            'success': False,
            'message': 'Không xác định được column để insert'
        })

    placeholders = ', '.join(['%s'] * len(cols_order))
    insert_sql = f"""
        INSERT INTO kvmes.material_resource ({', '.join(cols_order)})
        VALUES ({placeholders})
    """

    try:
        inserted = 0
        errors   = []
        with get_pg_connection() as conn:
            with conn.cursor() as cursor:
                for i, row in enumerate(normalized_rows):
                    vals = tuple(row.get(c) for c in cols_order)
                    try:
                        cursor.execute(insert_sql, vals)
                        inserted += 1
                    except Exception as row_err:
                        errors.append({'row': i + 1, 'error': str(row_err)})
                        conn.rollback()
            conn.commit()

        return jsonify({
            'success':  True,
            'inserted': inserted,
            'errors':   errors,
            'message':  f'Insert thành công {inserted}/{len(normalized_rows)} dòng'
        })

    except Exception as e:
        return jsonify({'success': False, 'message': f'Lỗi kết nối DB: {str(e)}'})
    
@app.route('/api/manual-data-insertion/update-feed-record-material', methods=['POST'])
@login_required
def manual_data_insertion_update():

    data = request.get_json() or {}

    work_order_id = data.get('work_order_id', '').strip()
    updates = data.get('updates', [])

    if not work_order_id:
        return jsonify({
            'success': False,
            'message': 'Thiếu Work Order ID'
        })

    if not updates:
        return jsonify({
            'success': False,
            'message': 'Không có dữ liệu cần update'
        })

    try:
        import json as _json

        updated = 0
        errors = []

        with get_pg_connection() as conn:
            cursor = conn.cursor()

            for item in updates:
                sequence = item.get('sequence')
                new_resource_id = str(item.get('new_resource_id') or '').strip()
                station = str(item.get('station') or '').strip()

                if sequence is None:
                    errors.append({'sequence': sequence, 'error': 'Thiếu sequence'})
                    continue

                if not new_resource_id:
                    errors.append({'sequence': sequence, 'error': 'Thiếu new_resource_id'})
                    continue

                try:
                    sequence = int(sequence)

                    find_sql = """
                        SELECT fr.id, fr.materials
                        FROM kvmes.feed_record fr
                        WHERE fr.id IN (
                            SELECT UNNEST(records_id)
                            FROM kvmes.batch
                            WHERE TRIM(work_order) = TRIM(%s)
                              AND "number" = %s
                        )
                    """

                    cursor.execute(find_sql, (work_order_id, sequence))
                    feed_rows = cursor.fetchall()

                    if not feed_rows:
                        errors.append({'sequence': sequence, 'error': 'Không tìm thấy feed_record'})
                        continue

                    sequence_updated = False

                    for feed_id, materials in feed_rows:
                        if materials is None:
                            continue

                        if isinstance(materials, str):
                            materials = _json.loads(materials)

                        if not isinstance(materials, list):
                            continue

                        changed = False

                        for material in materials:
                            if not isinstance(material, dict):
                                continue

                            material_station = str(material.get('station') or '').strip()
                            if station and material_station != station:
                                continue

                            feed_resources = material.get('feed_resources', [])
                            if not isinstance(feed_resources, list):
                                continue

                            for feed_resource in feed_resources:
                                if not isinstance(feed_resource, dict):
                                    continue

                                if feed_resource.get('product_type') != 'GREEN_TIRE':
                                    continue

                                old_resource_id = feed_resource.get('resource_id')
                                if not old_resource_id:
                                    continue

                                feed_resource['resource_id'] = new_resource_id
                                changed = True

                        if changed:
                            update_sql = """
                                UPDATE kvmes.feed_record
                                SET materials = %s
                                WHERE id = %s
                            """
                            cursor.execute(update_sql, (_json.dumps(materials, ensure_ascii=False), feed_id))
                            updated += 1
                            sequence_updated = True

                    if not sequence_updated:
                        errors.append({'sequence': sequence, 'error': 'Không tìm thấy GREEN_TIRE phù hợp để update'})

                except Exception as row_err:
                    errors.append({'sequence': sequence, 'error': str(row_err)})

            conn.commit()

        return jsonify({
            'success': True,
            'updated': updated,
            'errors': errors,
            'message': (
                f'Update thành công '
                f'{updated}/{len(updates)} feed_record'
            )
        })

    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'Lỗi update: {str(e)}'
        })

@app.route('/api/manual-data-insertion/update-green-tire-quantity', methods=['POST'])
@login_required
def manual_data_insertion_update_green_tire_quantity():
    API_NAME = 'update-green-tire-quantity'
    try:
        data = request.get_json() or {}
        ids = data.get('ids', [])
        if not ids:
            return jsonify({
                'success': False,
                'api': API_NAME,
                'message': f'{API_NAME} lỗi: Không có ID nào được gửi lên'
            })

        ids = [
            str(x).strip()
            for x in ids
            if x is not None and str(x).strip()
        ]

        ids = list(dict.fromkeys(ids))
        if not ids:
            return jsonify({
                'success': False,
                'api': API_NAME,
                'message': f'{API_NAME} lỗi: Danh sách ID rỗng sau khi xử lý'
            })

        mr_query = """
            SELECT *
            FROM kvmes.material_resource
            WHERE id = ANY(%s)
              AND product_type = 'GREEN_TIRE'
        """

        mr_result, mr_cols = execute_pg_select_query(
            mr_query,
            (ids,)
        )

        found_count = len(mr_result) if mr_result else 0
        requested_count = len(ids)

        if found_count != requested_count:
            found_ids = set()
            if mr_result:
                id_index = mr_cols.index('id')
                for row in mr_result:
                    found_ids.add(str(row[id_index]).strip())

            missing_ids = [
                x for x in ids
                if x not in found_ids
            ]

            return jsonify({
                'success': False,
                'api': API_NAME,
                'message': (
                    f'{API_NAME} lỗi: '
                    f'Số lượng GREEN_TIRE không khớp. '
                    f'Yêu cầu {requested_count} ID, '
                    f'nhưng tìm thấy {found_count} dòng.'
                ),
                'requested_count': requested_count,
                'found_count': found_count,
                'missing_ids': missing_ids
            })

        update_query = """
            UPDATE kvmes.material_resource
            SET quantity = 0
            WHERE id = ANY(%s)
              AND product_type = 'GREEN_TIRE'
        """

        try:
            update_result = execute_pg_update_query(
                update_query,
                (ids,)
            )
        except Exception as update_error:

            return jsonify({
                'success': False,
                'api': API_NAME,
                'message': (
                    f'{API_NAME} lỗi khi UPDATE quantity = 0: '
                    f'{str(update_error)}'
                ),
                'requested_count': requested_count,
                'found_count': found_count
            })

        return jsonify({
            'success': True,
            'api': API_NAME,
            'message': (
                f'{API_NAME} thành công. '
                f'Đã update quantity = 0 cho '
                f'{found_count} GREEN_TIRE.'
            ),
            'requested_count': requested_count,
            'found_count': found_count,
            'updated_count': found_count,
            'ids': ids
        })

    except Exception as e:

        return jsonify({
            'success': False,
            'api': API_NAME,
            'message': f'{API_NAME} lỗi: {str(e)}'
        })

@app.route('/api/manual-data-insertion/check-work-orders-bulk', methods=['POST'])
@login_required
def manual_data_insertion_check_work_orders_bulk():

    data = request.get_json() or {}
    work_order_ids = data.get('work_order_ids', [])

    if not work_order_ids:
        return jsonify({'success': False, 'message': 'Danh sách Work Order rỗng'})

    work_order_ids = [str(x).strip() for x in work_order_ids if x is not None and str(x).strip()]
    work_order_ids = list(dict.fromkeys(work_order_ids))

    if not work_order_ids:
        return jsonify({'success': False, 'message': 'Danh sách Work Order rỗng sau khi xử lý'})

    columns = ['work_order', 'cr_count', 'mr_count']
    result = []

    query = """
        WITH params AS (
            SELECT TRIM(x) AS work_order
            FROM unnest(%s::text[]) AS x
        ),

        cr_counts AS (
            SELECT
                TRIM(cr.work_order) AS work_order,
                COUNT(*) AS collect_record_count
            FROM kvmes.collect_record cr
            JOIN params p
                ON TRIM(cr.work_order) = p.work_order
            GROUP BY TRIM(cr.work_order)
        ),

        batch_data AS (
            SELECT
                TRIM(b.work_order) AS work_order,
                b.records_id
            FROM kvmes.batch b
            JOIN params p
                ON TRIM(b.work_order) = p.work_order
        ),

        batch_counts AS (
            SELECT
                work_order,
                COUNT(*) AS batch_count
            FROM batch_data
            GROUP BY work_order
        ),

        feed_counts AS (
            SELECT
                bd.work_order,
                COUNT(*) AS feed_record_count
            FROM batch_data bd
            CROSS JOIN LATERAL unnest(bd.records_id) AS fr_id
            JOIN kvmes.feed_record fr
                ON fr.id = fr_id
            GROUP BY bd.work_order
        ),

        mr_counts AS (
            SELECT
                TRIM(cr.work_order) AS work_order,
                COUNT(*) AS material_resource_count
            FROM kvmes.collect_record cr
            JOIN params p
                ON TRIM(cr.work_order) = p.work_order
            JOIN kvmes.material_resource mr
                ON mr.oid = cr.resource_oid
            GROUP BY TRIM(cr.work_order)
        )

        SELECT
            p.work_order,
            COALESCE(cr.collect_record_count, 0) AS collect_record_count,
            COALESCE(bc.batch_count, 0) AS batch_count,
            COALESCE(fc.feed_record_count, 0) AS feed_record_count,
            COALESCE(mc.material_resource_count, 0) AS material_resource_count
        FROM params p
        LEFT JOIN cr_counts cr
            ON cr.work_order = p.work_order
        LEFT JOIN batch_counts bc
            ON bc.work_order = p.work_order
        LEFT JOIN feed_counts fc
            ON fc.work_order = p.work_order
        LEFT JOIN mr_counts mc
            ON mc.work_order = p.work_order
        ORDER BY p.work_order;
    """


    wo_result, wo_cols = execute_pg_select_query(query, (work_order_ids,))

    result = []
    total_collect_record = 0
    total_batch = 0
    total_feed_record = 0
    total_material_resource = 0

    for row_data in wo_result:
        row = dict(zip(wo_cols, row_data))

        wo_id = row['work_order']

        cr_count = row['collect_record_count'] or 0
        batch_count = row['batch_count'] or 0
        feed_count = row['feed_record_count'] or 0
        mr_count = row['material_resource_count'] or 0

        total_collect_record += cr_count
        total_batch += batch_count
        total_feed_record += feed_count
        total_material_resource += mr_count

        if cr_count != mr_count:
            result.append([
                wo_id,
                cr_count,
                mr_count
            ])

    return jsonify({
        'success': True,
        'result': result,
        'columns': columns,
        'summary': {
            'collect_record': total_collect_record,
            'batch': total_batch,
            'feed_record': total_feed_record,
            'material_resource': total_material_resource
        }
    })

@app.route('/api/manual-data-insertion/prepare-material-resource', methods=['POST'])
@login_required
def manual_data_insertion_prepare_material_resource():

    data = request.get_json() or {}
    raw_input = data.get('raw_input', '').strip()

    id_val = str(data.get('id') or '').strip()
    product_id_val = str(data.get('product_id') or '').strip()
    station_val = str(data.get('station') or '').strip()
    quantity_val = data.get('quantity')
    lot_number_val = str(data.get('lot_number') or '').strip()
    created_at_val = str(data.get('created_at') or '').strip()
    expiry_time_val = str(data.get('expiry_time') or '').strip()
    created_by_val = str(data.get('created_by') or '').strip()


    special_bead_wire = bool(data.get('special_bead_wire'))

    try:
        special_qty = float(quantity_val)
    except (ValueError, TypeError):
        special_qty = 0.0

    is_special_bead_wire = (
        id_val.startswith('7') and
        special_qty > 1
    )

    if special_bead_wire or is_special_bead_wire:
        if (
            not id_val or
            not product_id_val or
            quantity_val is None or
            str(quantity_val).strip() == '' or
            not created_at_val or
            not expiry_time_val
        ):
            return jsonify({
                'success': False,
                'message': (
                    'Trường hợp BEAD_WIRE yêu cầu: '
                    'id, product_id, quantity, created_at, expiry_time'
                )
            })
        
        if not id_val.startswith('7'):
            return jsonify({
                'success': False,
                'message': 'BEAD_WIRE special case yêu cầu ID phải bắt đầu bằng 7'
            })

        if special_qty <= 1:
            return jsonify({
                'success': False,
                'message': 'BEAD_WIRE special case yêu cầu quantity > 1'
            })

        tz_vn = pytz.timezone('Asia/Ho_Chi_Minh')
        def parse_special_datetime(dt_str):
            if not dt_str:
                return None

            s = str(dt_str).strip()
            if s.isdigit():
                if len(s) >= 19:
                    return int(s)
                elif len(s) >= 13:
                    return int(s) * 1_000_000
                elif len(s) >= 10:
                    return int(s) * 1_000_000_000

            fmts = [
                '%Y-%m-%d %H:%M:%S',
                '%Y-%m-%d %H:%M:%S.%f',
                '%Y-%m-%d %H:%M',
                '%Y/%m/%d %H:%M:%S',
                '%Y/%m/%d %H:%M:%S.%f',
                '%Y/%m/%d %H:%M',
                '%Y-%m-%dT%H:%M:%S',
                '%Y-%m-%dT%H:%M:%S.%f',
                '%Y-%m-%dT%H:%M:%SZ',
                '%Y-%m-%d',
                '%Y/%m/%d'
            ]

            for fmt in fmts:
                try:
                    return datetime.strptime(s, fmt)
                except ValueError:
                    continue

            return None

        parsed_created = parse_special_datetime(created_at_val)

        if isinstance(parsed_created, int):
            created_at_ns = parsed_created

        elif isinstance(parsed_created, datetime):
            created_dt_vn = (
                tz_vn.localize(parsed_created)
                if parsed_created.tzinfo is None
                else parsed_created.astimezone(tz_vn)
            )

            created_at_ns = (
                int(created_dt_vn.timestamp()) * 1_000_000_000
                + created_dt_vn.microsecond * 1000
            )

        else:
            return jsonify({
                'success': False,
                'message': f'Định dạng created_at không hợp lệ: {created_at_val}'
            })

        parsed_expiry = parse_special_datetime(expiry_time_val)

        if isinstance(parsed_expiry, int):
            expiry_time_ns = parsed_expiry

        elif isinstance(parsed_expiry, datetime):
            expiry_dt_vn = (
                tz_vn.localize(parsed_expiry)
                if parsed_expiry.tzinfo is None
                else parsed_expiry.astimezone(tz_vn)
            )

            expiry_time_ns = (
                int(expiry_dt_vn.timestamp()) * 1_000_000_000
                + expiry_dt_vn.microsecond * 1000
            )

        else:
            return jsonify({
                'success': False,
                'message': f'Định dạng expiry_time không hợp lệ: {expiry_time_val}'
            })

        info_dict = {
            "unit": "",
            "grade": "B",
            "remark": "",
            "purchase": {
                "item_no": "05",
                "order_no": "V603081",
                "delivery_count": "01"
            }
        }

        generated_oid = str(uuid.uuid4())

        preview_row = {
            'oid': generated_oid,
            'id': id_val,
            'product_id': product_id_val,
            'product_type': 'BEAD_WIRE',
            'quantity': special_qty,
            'status': 1,
            'expiry_time': expiry_time_ns,
            'info': info_dict,
            'warehouse_id': ' ',
            'warehouse_location': ' ',
            'updated_at': created_at_ns,
            'updated_by': '鄧氏化',
            'created_at': created_at_ns,
            'created_by': '鄧氏化',
            'station': ' ',
            'feed_records_id': '{}',
            'batch_count': 0,
            'reprint_reason': 0,
            'collected': False,
            'erp_tire_barcode_synced': False,

            'staning_time': 0,
            'initial_quantity': special_qty
        }

        return jsonify({
            'success': True,
            'preview_row': preview_row,
            'work_order': None,
            'recipe_id': None,
            'special_bead_wire': True,
            'message': (
                f'Chuẩn bị preview BEAD_WIRE thành công cho ID = {id_val}'
            )
        })
    
    if raw_input and (not id_val or not product_id_val or not station_val):
        parts = []
        if ',' in raw_input:
            parts = [p.strip() for p in raw_input.split(',')]
        elif '\t' in raw_input:
            parts = [p.strip() for p in raw_input.split('\t')]
        elif ';' in raw_input:
            parts = [p.strip() for p in raw_input.split(';')]
        elif '|' in raw_input:
            parts = [p.strip() for p in raw_input.split('|')]
        else:
            parts = [p.strip() for p in raw_input.split()]
            if len(parts) == 10:
                parts = [
                    parts[0], parts[1], parts[2], parts[3], parts[4],
                    f"{parts[5]} {parts[6]}",
                    f"{parts[7]} {parts[8]}",
                    parts[9]
                ]
        if len(parts) >= 8:
            id_val = parts[0]
            product_id_val = parts[1]
            station_val = parts[2]
            quantity_val = parts[3]
            lot_number_val = parts[4]
            created_at_val = parts[5]
            expiry_time_val = parts[6]
            created_by_val = parts[7]

    if not id_val or not product_id_val or not station_val or quantity_val is None or quantity_val == '' or not lot_number_val or not created_at_val or not expiry_time_val or not created_by_val:
        return jsonify({
            'success': False,
            'message': 'Vui lòng nhập đầy đủ: id, product_id, station, quantity, lot_number, created_at, expiry_time, created_by'
        })

    try:
        # Xử lý trước giá trị quantity dưới dạng số để so sánh
        try:
            qty_num = float(quantity_val)
        except (ValueError, TypeError):
            qty_num = 0.0

        # Bước 1: Query work_order
        wo_query = """
            SELECT id, recipe_id
            FROM kvmes.work_order wo
            WHERE wo.recipe_id LIKE %s
              AND wo.station LIKE %s
              AND (wo.reserved_date::date = '2026-08-23'::date OR wo.reserved_date::text LIKE '2026-08-24%')
            ORDER BY wo.updated_at DESC;
        """
        wo_result, wo_cols = execute_pg_select_query(wo_query, (f"%{product_id_val}%", f"%{station_val}%"))
        if not wo_result:
            return jsonify({
                'success': False,
                'message': f'Không tìm thấy Work Order phù hợp với recipe_id LIKE "%{product_id_val}%", station LIKE "%{station_val}%" và reserved_date = "2026-08-24"'
            })

        selected_wo_row = None

        if len(wo_result) > 1:
            for row_data in wo_result:
                r_dict = dict(zip(wo_cols, row_data))
                candidate_wo_id = r_dict.get('id')
                if not candidate_wo_id:
                    continue

                check_mr_query = """
                    SELECT COUNT(*) FROM kvmes.material_resource
                    WHERE oid IN (
                        SELECT resource_oid 
                        FROM kvmes.collect_record 
                        WHERE TRIM(work_order) = TRIM(%s)
                        ORDER BY "sequence" ASC
                    )
                """
                mr_check_result, _ = execute_pg_select_query(check_mr_query, (candidate_wo_id,))
                mr_count = mr_check_result[0][0] if mr_check_result and mr_check_result[0] else 0

                check_cr_query = """
                    SELECT COUNT(*)
                    FROM kvmes.collect_record
                    where TRIM(work_order) = TRIM(%s);
                """
                cr_check_result, _ = execute_pg_select_query(check_cr_query, (candidate_wo_id,))
                cr_count = cr_check_result[0][0] if cr_check_result and cr_check_result[0] else 0

                if cr_count != mr_count:
                    selected_wo_row = r_dict
                    break

            if not selected_wo_row:
                return jsonify({
                    'success': False,
                    'message': f'Tìm thấy {len(wo_result)} Work Order nhưng tất cả đều đã có đủ dữ liệu trong bảng material_resource'
                })
        else:
            selected_wo_row = dict(zip(wo_cols, wo_result[0]))

        recipe_id = selected_wo_row.get('recipe_id')
        work_order_id = selected_wo_row.get('id')

        if not recipe_id or not work_order_id:
            return jsonify({
                'success': False,
                'message': 'Không lấy được recipe_id hoặc id từ kết quả truy vấn work_order'
            })

        # Bước 2: Query recipe_process_definition
        rpd_query = """
            SELECT oid, recipe_id, name, type, configs, product_id, product_type, limitary_hour
            FROM kvmes.recipe_process_definition
            WHERE recipe_id = %s
            LIMIT 1;
        """
        rpd_result, rpd_cols = execute_pg_select_query(rpd_query, (recipe_id,))
        if not rpd_result:
            return jsonify({
                'success': False,
                'message': f'Không tìm thấy recipe_process_definition cho recipe_id = "{recipe_id}"'
            })

        rpd_row = dict(zip(rpd_cols, rpd_result[0]))
        rpd_recipe_id = rpd_row.get('recipe_id') or recipe_id
        rpd_name = rpd_row.get('name') or ''
        rpd_type = rpd_row.get('type') or ''
        rpd_product_type = rpd_row.get('product_type') or ''

        # Bước 3: Query collect_record
        cr_query = """
            SELECT work_order, sequence, lot_number, station, resource_oid, detail, 
                   created_at, oid, work_date
            FROM kvmes.collect_record
            WHERE TRIM(work_order) = TRIM(%s)
              AND (detail->>'quantity')::numeric = %s
              AND resource_oid NOT IN (
                  SELECT oid 
                  FROM kvmes.material_resource 
                  WHERE oid IN (
                      SELECT resource_oid 
                      FROM kvmes.collect_record 
                      WHERE TRIM(work_order) = TRIM(%s)
                  )
              )
            ORDER BY "sequence" ASC
            LIMIT 1;
        """
        cr_params = (work_order_id, qty_num, work_order_id)
        cr_result, cr_cols = execute_pg_select_query(cr_query, cr_params)
        if not cr_result:
            return jsonify({
                'success': False,
                'message': f'Không tìm thấy collect_record cho work_order = "{work_order_id}"'
            })

        cr_row = dict(zip(cr_cols, cr_result[0]))
        resource_oid = str(cr_row.get('resource_oid') or '')
        if not resource_oid:
            return jsonify({
                'success': False,
                'message': f'collect_record không có resource_oid cho work_order = "{work_order_id}"'
            })

        # Bước 4: Query batch
        batch_query = """
            SELECT work_order, "number", status, updated_at, updated_by, records_id, records
            FROM kvmes.batch
            WHERE TRIM(work_order) = TRIM(%s)
            ORDER BY "number" ASC;
        """
        batch_result, batch_cols = execute_pg_select_query(batch_query, (work_order_id,))

        # Bước 5: Query feed_record
        fr_query = """
            SELECT fr.* FROM kvmes.feed_record fr
            WHERE fr.id IN (
                SELECT UNNEST(b.records_id)
                FROM kvmes.batch b
                WHERE TRIM(b.work_order) = TRIM(%s)
                ORDER BY "number" ASC
            )
            LIMIT 1;
        """
        fr_result, fr_cols = execute_pg_select_query(fr_query, (work_order_id,))
        feed_record_id = ""
        if fr_result:
            fr_row = dict(zip(fr_cols, fr_result[0]))
            feed_record_id = str(fr_row.get('id') or '')

        # Xử lý thời gian và định dạng nano second (19 số)
        tz_vn = pytz.timezone('Asia/Ho_Chi_Minh')

        def parse_input_datetime(dt_str):
            if not dt_str:
                return None
            s = str(dt_str).strip()
            if s.isdigit():
                if len(s) >= 19:
                    return int(s)
                elif len(s) >= 13:
                    return int(s) * 1_000_000
                elif len(s) >= 10:
                    return int(s) * 1_000_000_000

            fmts = [
                '%Y-%m-%d %H:%M:%S',
                '%Y-%m-%d %H:%M:%S.%f',
                '%Y-%m-%d %H:%M',
                '%Y/%m/%d %H:%M:%S',
                '%Y/%m/%d %H:%M:%S.%f',
                '%Y/%m/%d %H:%M',
                '%Y-%m-%dT%H:%M:%S',
                '%Y-%m-%dT%H:%M:%S.%f',
                '%Y-%m-%dT%H:%M:%SZ',
                '%Y-%m-%d',
                '%Y/%m/%d'
            ]
            for fmt in fmts:
                try:
                    return datetime.strptime(s, fmt)
                except ValueError:
                    continue
            return None

        parsed_expiry = parse_input_datetime(expiry_time_val)
        if isinstance(parsed_expiry, int):
            expiry_time_ns = parsed_expiry
        elif isinstance(parsed_expiry, datetime):
            dt_vn = tz_vn.localize(parsed_expiry) if parsed_expiry.tzinfo is None else parsed_expiry.astimezone(tz_vn)
            expiry_time_ns = int(dt_vn.timestamp()) * 1_000_000_000 + (dt_vn.microsecond * 1000)
        else:
            return jsonify({'success': False, 'message': f'Định dạng expiry_time không hợp lệ: {expiry_time_val}'})

        parsed_created = parse_input_datetime(created_at_val)
        if isinstance(parsed_created, int):
            created_at_ns = parsed_created
            created_dt_vn = datetime.fromtimestamp(created_at_ns / 1_000_000_000.0, tz=tz_vn)
        elif isinstance(parsed_created, datetime):
            created_dt_vn = tz_vn.localize(parsed_created) if parsed_created.tzinfo is None else parsed_created.astimezone(tz_vn)
            created_at_ns = int(created_dt_vn.timestamp()) * 1_000_000_000 + (created_dt_vn.microsecond * 1000)
        else:
            return jsonify({'success': False, 'message': f'Định dạng created_at không hợp lệ: {created_at_val}'})

        created_dt_utc = created_dt_vn.astimezone(timezone.utc)
        production_time_str = created_dt_utc.strftime('%Y-%m-%dT%H:%M:%S') + f'.{created_dt_vn.microsecond:06d}000Z'

        # Xây dựng JSON cho cột info
        info_dict = {
            "unit": "",
            "grade": "",
            "remark": "",
            "purchase": {
                "item_no": "",
                "order_no": "",
                "delivery_count": ""
            },
            "change_log": None,
            "lot_number": lot_number_val,
            "min_dosage": "0",
            "hold_reason": 0,
            "inspections": None,
            "deferrals_count": 0,
            "production_info": {
                "station": station_val,
                "recipe_id": rpd_recipe_id,
                "next_station": "",
                "process_name": rpd_name,
                "process_type": rpd_type,
                "production_time": production_time_str
            },
            "planned_quantity": "0",
            "additional_fields": None,
            "is_special_approved": False,
            "inspection_serial_number": ""
        }

        try:
            qty_num = float(quantity_val)
        except (ValueError, TypeError):
            qty_num = 0.0

        feed_records_id_param = f"{{{feed_record_id}}}" if feed_record_id else "{}"

        preview_row = {
            'oid': resource_oid,
            'id': id_val,
            'product_id': product_id_val,
            'product_type': rpd_product_type,
            'quantity': qty_num,
            'status': 1,
            'expiry_time': expiry_time_ns,
            'info': info_dict,
            'warehouse_id': ' ',
            'warehouse_location': ' ',
            'updated_at': created_at_ns,
            'updated_by': created_by_val,
            'created_at': created_at_ns,
            'created_by': created_by_val,
            'station': ' ',
            'feed_records_id': feed_records_id_param,
            'batch_count': 0,
            'reprint_reason': 0,
            'collected': True,
            'erp_tire_barcode_synced': False,
            'standing_time': created_at_ns,
            'initial_quantity': 0
        }

        return jsonify({
            'success': True,
            'preview_row': preview_row,
            'work_order': work_order_id,
            'recipe_id': rpd_recipe_id,
            'message': f'Chuẩn bị dữ liệu preview thành công cho ID = {id_val}'
        })

    except Exception as e:
        return jsonify({'success': False, 'message': f'Lỗi thực thi: {str(e)}'})

@app.route('/api/manual-data-insertion/insert-material-resource', methods=['POST'])
@login_required
def manual_data_insertion_insert_material_resource():

    data = request.get_json() or {}

    cols_order = [
        'oid', 'id', 'product_id', 'product_type', 'quantity', 'status',
        'expiry_time', 'info', 'warehouse_id', 'warehouse_location',
        'updated_at', 'updated_by', 'created_at', 'created_by', 'station',
        'feed_records_id', 'batch_count', 'reprint_reason', 'collected',
        'erp_tire_barcode_synced', 'standing_time', 'initial_quantity'
    ]

    insert_row = data.get('insert_row')

    if insert_row and isinstance(insert_row, dict):
        row = dict(insert_row)
        info_val = row.get('info')
        if isinstance(info_val, dict):
            row['info'] = json.dumps(info_val, ensure_ascii=False)

        vals = tuple(row.get(c) for c in cols_order)
        id_val = str(row.get('id') or '')
    else:
        # Nếu gọi trực tiếp thì chạy prepare trước
        prep_res = manual_data_insertion_prepare_material_resource()
        if hasattr(prep_res, 'get_json'):
            prep_data = prep_res.get_json()
        else:
            prep_data = prep_res[0].get_json() if isinstance(prep_res, tuple) else {}

        if not prep_data.get('success'):
            return prep_res

        row = dict(prep_data.get('preview_row') or {})
        info_val = row.get('info')
        if isinstance(info_val, dict):
            row['info'] = json.dumps(info_val, ensure_ascii=False)

        vals = tuple(row.get(c) for c in cols_order)
        id_val = str(row.get('id') or '')

    insert_sql = f"""
        INSERT INTO kvmes.material_resource ({', '.join(cols_order)})
        VALUES ({', '.join(['%s'] * len(cols_order))})
    """

    try:
        with get_pg_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(insert_sql, vals)
            conn.commit()

        return jsonify({
            'success': True,
            'message': f'Insert thành công material_resource với ID = {id_val}',
            'inserted_id': id_val
        })

    except Exception as e:
        return jsonify({'success': False, 'message': f'Lỗi khi Insert vào kvmes.material_resource: {str(e)}'})

# ==============================================================================
# OCR IMAGE-TO-TEXT ENGINE (RAPIDOCR / PADDLEOCR ONNX AI ENGINE)
# ==============================================================================
import sys
_current_dir = os.path.dirname(os.path.abspath(__file__))
_ocr_libs_dir = os.path.join(_current_dir, 'ocr_libs')

import io
from PIL import Image
import numpy as np

_rapid_ocr_engine = None
_ocr_init_error = None
_ocr_warmed = False
_ocr_lock = threading.Lock()
_OCR_THREADS = min(4, max(2, (os.cpu_count() or 4) // 2))
_OCR_ENGINE_KWARGS = {
    'det_model_path': None,
    'det_limit_type': 'max',
    'det_limit_side_len': 640,
    'use_angle_cls': False,
    'intra_op_num_threads': _OCR_THREADS,
    'inter_op_num_threads': 1,
}

def _prepare_ocr_dll_paths():
    if not os.path.exists(_ocr_libs_dir):
        return False
    if _ocr_libs_dir not in sys.path:
        sys.path.append(_ocr_libs_dir)
    if hasattr(os, 'add_dll_directory'):
        for _sub in ['', 'onnxruntime', os.path.join('onnxruntime', 'capi'), 'cv2', 'numpy.libs', 'shapely.libs', 'PIL']:
            _dll_p = os.path.join(_ocr_libs_dir, _sub) if _sub else _ocr_libs_dir
            if os.path.isdir(_dll_p):
                try:
                    os.add_dll_directory(_dll_p)
                except OSError as _dll_err:
                    logger.debug(f"Skip DLL dir {_dll_p}: {_dll_err}")
    _extra_paths = [_ocr_libs_dir, os.path.join(_ocr_libs_dir, 'onnxruntime', 'capi')]
    os.environ["PATH"] = os.pathsep.join(_extra_paths) + os.pathsep + os.environ.get("PATH", "")
    return True

def get_rapid_ocr_engine():
    global _rapid_ocr_engine, _ocr_init_error
    if _rapid_ocr_engine is not None:
        return _rapid_ocr_engine, None
    with _ocr_lock:
        if _rapid_ocr_engine is not None:
            return _rapid_ocr_engine, None
        try:
            from rapidocr_onnxruntime import RapidOCR
            _rapid_ocr_engine = RapidOCR(**_OCR_ENGINE_KWARGS)
            print("[INFO] RapidOCR Engine initialized successfully from system packages.")
            return _rapid_ocr_engine, None
        except Exception as _sys_err:
            if _prepare_ocr_dll_paths():
                try:
                    from rapidocr_onnxruntime import RapidOCR
                    _rapid_ocr_engine = RapidOCR(**_OCR_ENGINE_KWARGS)
                    print("[INFO] RapidOCR Engine initialized successfully from bundled ocr_libs.")
                    return _rapid_ocr_engine, None
                except Exception as _ocr_init_err:
                    _rapid_ocr_engine = None
                    import traceback
                    _ocr_init_error = f"{type(_ocr_init_err).__name__}: {_ocr_init_err}\n{traceback.format_exc()}"
                    print(f"[WARN] RapidOCR initialization warning: {_ocr_init_error}")
                    return None, _ocr_init_error
            _rapid_ocr_engine = None
            _ocr_init_error = str(_sys_err)
            return None, _ocr_init_error

def _warmup_rapid_ocr():
    global _ocr_warmed
    engine, err = get_rapid_ocr_engine()
    if engine is None:
        return None, err
    if _ocr_warmed:
        return engine, None
    with _ocr_lock:
        if not _ocr_warmed:
            try:
                engine(np.zeros((480, 640, 3), dtype=np.uint8), use_det=True, use_cls=False, use_rec=False)
                if hasattr(engine, 'text_rec'):
                    try:
                        engine.text_rec([np.zeros((48, 320, 3), dtype=np.uint8)] * 6)
                    except Exception as _rec_err:
                        logger.debug(f"text_rec warmup fallback: {_rec_err}")
                        engine(np.zeros((48, 320, 3), dtype=np.uint8), use_det=False, use_cls=False, use_rec=True)
                else:
                    engine(np.zeros((48, 320, 3), dtype=np.uint8), use_det=False, use_cls=False, use_rec=True)
                _ocr_warmed = True
                print("[INFO] RapidOCR det & rec warmed up successfully.")
            except Exception as _w_err:
                print(f"[WARN] RapidOCR warmup warning: {_w_err}")
    return engine, None

# Làm ấm OCR sau 5s để không tranh CPU khi worker IIS mới khởi chạy các API thường, nhưng sẵn sàng trước khi user quét ảnh
_ocr_warmup_timer = threading.Timer(5.0, _warmup_rapid_ocr)
_ocr_warmup_timer.daemon = True
_ocr_warmup_timer.name = "OCR-Delayed-Warmup"
_ocr_warmup_timer.start()

def strip_accents(text):
    if not text:
        return ""
    import unicodedata
    nfkd = unicodedata.normalize('NFKD', str(text))
    return ''.join([c for c in nfkd if not unicodedata.combining(c)]).lower()

def clean_label_datetime_str(d_str):
    if not d_str:
        return d_str
    s = str(d_str)
    m = re.search(r'(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:\s+|T|(?=\d{2}:))(\d{1,2}):(\d{1,2})[:\s]*(\d{1,2})', s)
    if not m:
        m = re.search(r'(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\s*(\d{2}):?(\d{2}):?(\d{2})', s)
    if m:
        y, mo, d, h, mi, sec = map(int, m.groups())
        if 1 <= mo <= 12 and 1 <= d <= 31 and 0 <= h <= 23 and 0 <= mi <= 59 and 0 <= sec <= 59:
            return f"{y:04d}-{mo:02d}-{d:02d} {h:02d}:{mi:02d}:{sec:02d}"
    return s.strip()

def parse_headerless_label(lines_list):
    """
    Trích xuất thuộc tính tem khi người dùng chụp/crop chỉ phần giá trị (không có tên header như Mã máy, Số lượng, ...).
    Nhận diện dựa trên pattern ngữ nghĩa:
    - station: KV-P... hoặc KV-...
    - next_station: next_station
    - date/datetime: YYYY-MM-DD
    - lot_number: 203-1015, 103-1016 (3-4 số, gạch nối, 3-4 số)
    - quantity: số nguyên/thực đứng riêng
    - product_id: mã quy cách chữ và số (BU1*2S..., P255SH...)
    """
    hl_fields = {}
    dates = []
    for line_str in (lines_list or []):
        txt = str(line_str).strip()
        if not txt:
            continue
        # 1. Next station
        if re.search(r'next[_\s]*station', txt, re.I):
            hl_fields['next_station'] = txt
            continue
        # 2. Station (KV-P... hoặc KV-...)
        if re.match(r'^KV[-_]P?[0-9]', txt, re.I):
            clean_st = txt
            clean_st = re.sub(r'CARCA8SPLY', 'CARCASSPLY', clean_st, flags=re.I)
            clean_st = re.sub(r'CARCA8S', 'CARCASS', clean_st, flags=re.I)
            clean_st = re.sub(r'8TEEL', 'STEEL', clean_st, flags=re.I)
            clean_st = re.sub(r'8ELT', 'BELT', clean_st, flags=re.I)
            hl_fields['station'] = clean_st
            continue
        # 3. Date / Datetime (YYYY-MM-DD ...)
        if re.search(r'\d{4}[-/.]\d{1,2}[-/.]\d{1,2}', txt):
            dates.append(txt)
            continue
        # 4. Lot number (3-4 số gạch ngang 3-4 số)
        if re.match(r'^\d{3,4}[-_/]\d{3,4}$', txt):
            hl_fields['lot_number'] = txt
            continue
        # 5. Quantity (Số lượng đứng một mình)
        if re.match(r'^\d{1,6}(?:\.\d+)?$', txt):
            num_val = float(txt)
            # Tránh nhầm lẫn với số năm như 2026
            if not (2020 <= num_val <= 2035 and '.' not in txt):
                hl_fields['quantity'] = txt
                continue
        # 6. Product ID (Mã quy cách)
        if re.match(r'^[A-Za-z0-9\-_*\/]{5,30}$', txt) and not re.match(r'^\d+$', txt):
            if 'product_id' not in hl_fields:
                hl_fields['product_id'] = txt

    if len(dates) >= 2:
        dates.sort()
        hl_fields['production_time'] = clean_label_datetime_str(dates[0])
        hl_fields['expiry_time'] = clean_label_datetime_str(dates[1])
    elif len(dates) == 1:
        hl_fields['production_time'] = clean_label_datetime_str(dates[0])

    match_cnt = sum(1 for k in ['product_id', 'station', 'lot_number', 'quantity', 'production_time'] if k in hl_fields)
    hl_fields['is_label'] = (match_cnt >= 2)
    return hl_fields


_FORM_CODE_RE = re.compile(r'^\d[A-Za-z]-\d{2}-\d{3}$')


def _is_valid_label_field_value(field_key, val):
    """Kiểm tra nhanh giá trị OCR có hợp lệ về mặt ngữ nghĩa cho từng trường tem."""
    s = str(val or '').strip()
    if not s:
        return False
    low = s.lower()
    if field_key in ('station', 'product_id', 'lot_number', 'barcode') and _FORM_CODE_RE.match(s):
        return False
    if field_key == 'station':
        if 'next_station' in low or 'next station' in low:
            return False
        if re.match(r'^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}', s):
            return False
        return len(s) >= 3
    if field_key == 'product_id':
        if 'next_station' in low or 'next station' in low:
            return False
        if re.match(r'^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}', s):
            return False
        return len(s) >= 3
    if field_key == 'lot_number':
        if 'next_station' in low or 'next station' in low:
            return False
        if re.match(r'^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}', s):
            return False
        return len(s) >= 3
    if field_key in ('production_time', 'expiry_time'):
        return bool(re.search(r'(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{4})', s))
    if field_key == 'quantity':
        return bool(re.match(r'^\d+(?:\.\d+)?$', s))
    if field_key == 'barcode':
        return bool(re.match(r'^[VvEeOo][A-Za-z0-9\-_]{10,25}$', s))
    return True


def _finalize_label_fields(fields):
    if fields.get('production_time'):
        fields['production_time'] = clean_label_datetime_str(fields['production_time'])
    if fields.get('expiry_time'):
        fields['expiry_time'] = clean_label_datetime_str(fields['expiry_time'])
    if fields.get('barcode'):
        clean_b = re.sub(r'[^A-Za-z0-9]', '', fields['barcode']).upper()
        if clean_b.startswith('O') and len(clean_b) >= 12 and clean_b[1] in 'DdBb':
            clean_b = 'V' + clean_b[1:]
        fields['barcode'] = clean_b
    return fields


def _extract_fields_from_box_block(block_boxes, label_definitions):
    fields = {}
    if not block_boxes:
        return fields

    heights = sorted(b.get('height', 15.0) for b in block_boxes if b.get('height', 0) > 0)
    med_h = heights[len(heights) // 2] if heights else 15.0
    avg_h = max(12.0, med_h)

    slopes = sorted(b['slope'] for b in block_boxes if b.get('slope') is not None)
    block_slope = slopes[len(slopes) // 2] if slopes else 0.0
    block_slope = max(-0.35, min(0.35, block_slope))

    y_tol = max(18.0, avg_h * 1.25)
    x_overlap_tol = max(15.0, avg_h * 0.5)

    for field_key, keywords, exclude_keywords in label_definitions:
        if field_key in fields:
            continue
        matched_lbl = None
        for b in block_boxes:
            if any(k in b['norm'] for k in keywords):
                if not any(ex in b['norm'] for ex in exclude_keywords):
                    matched_lbl = b
                    break
        if not matched_lbl:
            continue

        if field_key == 'barcode':
            bc_cands = [
                b for b in block_boxes
                if b != matched_lbl and b['center_y'] >= matched_lbl['min_y'] - 15
                and _is_valid_label_field_value('barcode', b['raw_text'])
            ]
            if bc_cands:
                bc_cands.sort(key=lambda b: (b['center_y'], b['min_x']))
                fields['barcode'] = bc_cands[0]['raw_text']
            continue

        lbl_cx = matched_lbl.get('center_x', (matched_lbl['min_x'] + matched_lbl['max_x']) / 2.0)
        cands = []
        for b in block_boxes:
            if b == matched_lbl:
                continue
            if b['min_x'] > matched_lbl['max_x'] - x_overlap_tol:
                b_cx = b.get('center_x', (b['min_x'] + b['max_x']) / 2.0)
                expected_y = matched_lbl['center_y'] + block_slope * (b_cx - lbl_cx)
                dy = abs(b['center_y'] - expected_y)
                if dy <= y_tol and _is_valid_label_field_value(field_key, b['raw_text']):
                    cands.append((dy, b['min_x'] - matched_lbl['max_x'], b))
        if cands:
            cands.sort(key=lambda x: (x[0], x[1]))
            fields[field_key] = cands[0][2]['raw_text']

    if 'barcode' not in fields:
        mes_boxes = [
            b for b in block_boxes
            if re.match(r'^[VvEe][A-Za-z0-9\-_]{14,25}$', b['raw_text'])
            and _is_valid_label_field_value('barcode', b['raw_text'])
        ]
        if mes_boxes:
            fields['barcode'] = mes_boxes[0]['raw_text']

    return fields


def extract_label_info(boxes_with_text, lines, full_text, final_lines=None):
    LABEL_DEFINITIONS = [
        ('station', ['mamay', 'station', 'machno'], ['mamaytieptheo', 'nextstation', 'tieptheo']),
        ('next_station', ['mamaytieptheo', 'nextstation'], []),
        ('product_id', ['masanpham', 'productid', 'partno'], []),
        ('lot_number', ['losanxuat', 'lotnumber', 'solo', 'batch'], []),
        ('production_time', ['ngaysanxuat', 'mfgdate', 'ngaysx'], []),
        ('expiry_time', ['ngayhethan', 'expdate', 'handung'], []),
        ('quantity', ['soluong', 'solurong', 'quantity', 'qty'], []),
        ('barcode', ['mavach', 'barcode'], [])
    ]

    fields = {}
    clean_boxes = []

    # 1. Thuật toán phân tích vị trí không gian 2D (Spatial Layout Analysis) có bù độ nghiêng:
    # Giúp miễn nhiễm với góc nghiêng khi chụp ảnh tem và tách được nhiều tem xếp chồng trên cùng ảnh.
    if boxes_with_text and len(boxes_with_text) >= 4:
        for b in boxes_with_text:
            raw_t = b.get('text', '').strip()
            if not raw_t:
                continue
            norm_t = re.sub(r'[^a-z0-9]', '', strip_accents(raw_t).lower())
            clean_boxes.append({**b, 'norm': norm_t, 'raw_text': raw_t})

        heights = sorted(b.get('height', 15.0) for b in clean_boxes if b.get('height', 0) > 0)
        avg_h = max(12.0, heights[len(heights) // 2] if heights else 15.0)
        sep_thresh = max(80.0, avg_h * 4.0)

        station_anchors = [
            b for b in clean_boxes
            if any(k in b['norm'] for k in ('mamay', 'station', 'machno'))
            and not any(ex in b['norm'] for ex in ('mamaytieptheo', 'nextstation', 'tieptheo'))
        ]
        station_anchors.sort(key=lambda b: b['min_y'])

        dedup_anchors = []
        for anc in station_anchors:
            if not dedup_anchors or (anc['min_y'] - dedup_anchors[-1]['min_y']) > sep_thresh:
                dedup_anchors.append(anc)

        if len(dedup_anchors) >= 2:
            margin_y = avg_h * 1.5
            valid_blocks = []
            for idx, anc in enumerate(dedup_anchors):
                y_start = float('-inf') if idx == 0 else (anc['min_y'] - margin_y)
                y_end = float('inf') if idx == len(dedup_anchors) - 1 else (dedup_anchors[idx + 1]['min_y'] - margin_y)
                blk_boxes = [b for b in clean_boxes if y_start <= b['center_y'] < y_end]
                blk_fields = _extract_fields_from_box_block(blk_boxes, LABEL_DEFINITIONS)
                match_cnt = sum(1 for k in ['product_id', 'station', 'lot_number', 'quantity', 'production_time', 'barcode'] if k in blk_fields)
                blk_fields['is_label'] = (match_cnt >= 2 or 'barcode' in blk_fields)
                _finalize_label_fields(blk_fields)
                if blk_fields['is_label']:
                    valid_blocks.append(blk_fields)

            if len(valid_blocks) >= 2:
                primary = dict(valid_blocks[0])
                primary['labels'] = valid_blocks
                return primary
            if len(valid_blocks) == 1:
                fields = valid_blocks[0]
        else:
            fields = _extract_fields_from_box_block(clean_boxes, LABEL_DEFINITIONS)

    # 2. Quét dựa trên các dòng văn bản đã ghép (Fallback hoặc bổ sung cho tem đơn)
    for line_boxes in lines:
        line_boxes.sort(key=lambda b: b['min_x'])
        texts = [b['text'].strip() for b in line_boxes if b['text'].strip()]
        if not texts:
            continue

        first_box_norm = re.sub(r'[^a-z0-9]', '', strip_accents(texts[0]))
        val_text = ' '.join(texts[1:]).strip() if len(texts) > 1 else ''

        if not val_text:
            m = re.split(r'[:|\t]', texts[0], maxsplit=1)
            if len(m) > 1:
                first_box_norm = re.sub(r'[^a-z0-9]', '', strip_accents(m[0]))
                val_text = m[1].strip()

        if not val_text:
            continue

        if ('mamaytieptheo' in first_box_norm or 'nextstation' in first_box_norm) and 'next_station' not in fields:
            fields['next_station'] = val_text
        elif ('mamay' in first_box_norm or 'station' in first_box_norm or 'machno' in first_box_norm) and 'station' not in fields:
            if _is_valid_label_field_value('station', val_text):
                fields['station'] = val_text
        elif ('masanpham' in first_box_norm or 'productid' in first_box_norm or 'quycach' in first_box_norm or 'partno' in first_box_norm) and 'product_id' not in fields:
            if _is_valid_label_field_value('product_id', val_text):
                fields['product_id'] = val_text
        elif ('losanxuat' in first_box_norm or 'lotnumber' in first_box_norm or 'solo' in first_box_norm or 'batch' in first_box_norm) and 'lot_number' not in fields:
            if _is_valid_label_field_value('lot_number', val_text):
                fields['lot_number'] = val_text
        elif ('ngaysanxuat' in first_box_norm or 'mfgdate' in first_box_norm or 'ngaysx' in first_box_norm) and 'production_time' not in fields:
            if _is_valid_label_field_value('production_time', val_text):
                fields['production_time'] = val_text
        elif ('ngayhethan' in first_box_norm or 'expdate' in first_box_norm or 'handung' in first_box_norm) and 'expiry_time' not in fields:
            if _is_valid_label_field_value('expiry_time', val_text):
                fields['expiry_time'] = val_text
        elif ('soluong' in first_box_norm or 'solurong' in first_box_norm or 'quantity' in first_box_norm or 'qty' in first_box_norm) and 'quantity' not in fields:
            if _is_valid_label_field_value('quantity', val_text):
                fields['quantity'] = val_text
        elif ('mavach' in first_box_norm or 'barcode' in first_box_norm) and 'barcode' not in fields:
            if _is_valid_label_field_value('barcode', val_text):
                fields['barcode'] = val_text

    norm_full = strip_accents(full_text)
    if 'product_id' not in fields:
        m = re.search(r'(?:ma\s*san\s*pham|masanpham|product\s*id|part\s*no)[:\s]+([A-Za-z0-9\-_*+\/]+)', norm_full)
        if m and _is_valid_label_field_value('product_id', m.group(1)):
            fields['product_id'] = m.group(1).upper()

    if 'station' not in fields:
        m = re.search(r'(?<!tiep theo\s)(?<!next_)(?<!next\s)(?:ma\s*may|mach\s*no|(?<!next_)station)[:\s]+([A-Za-z0-9\-_ ]+)', norm_full)
        if m and _is_valid_label_field_value('station', m.group(1).strip()):
            fields['station'] = m.group(1).strip()

    if 'lot_number' not in fields:
        m = re.search(r'(?:lo\s*san\s*xuat|losanxuat|so\s*lo|lot\s*no)[:\s]+([A-Za-z0-9\-_]+)', norm_full)
        if m and _is_valid_label_field_value('lot_number', m.group(1).strip()):
            fields['lot_number'] = m.group(1).strip()

    if 'quantity' not in fields:
        m = re.search(r'(?:so\s*lu?r?ong|soluong|solurong|quantity|qty)[:\s]+(\d+(?:\.\d+)?)', norm_full)
        if m and _is_valid_label_field_value('quantity', m.group(1).strip()):
            fields['quantity'] = m.group(1).strip()

    if 'production_time' not in fields:
        m = re.search(r'(?:ngay\s*san\s*xuat|ngaysanxuat|mfg\s*date|ngaysx)[:\s]*([0-9\-\/: ]+)', norm_full)
        if m and _is_valid_label_field_value('production_time', m.group(1).strip()):
            fields['production_time'] = m.group(1).strip()

    if 'expiry_time' not in fields:
        m = re.search(r'(?:ngay\s*het\s*han|ngayhethan|exp\s*date|handung)[:\s]*([0-9\-\/: ]+)', norm_full)
        if m and _is_valid_label_field_value('expiry_time', m.group(1).strip()):
            fields['expiry_time'] = m.group(1).strip()

    if 'barcode' not in fields:
        m = re.search(r'(?:ma\s*vach|mavach|barcode)[:\s]*([A-Za-z0-9\-_]+)', norm_full)
        if m and _is_valid_label_field_value('barcode', m.group(1).strip()):
            fields['barcode'] = m.group(1).strip()

    match_count = sum(1 for k in ['product_id', 'station', 'lot_number', 'quantity', 'production_time', 'barcode'] if k in fields)
    if match_count >= 2 or 'barcode' in fields:
        fields['is_label'] = True
    else:
        # Fallback cho tem chụp/crop không có tên header (chỉ có các dòng giá trị)
        cand_lines = list(final_lines) if final_lines else [b['text'] for b in boxes_with_text if b.get('text')]
        hl_fields = parse_headerless_label(cand_lines)
        if hl_fields.get('is_label'):
            for k, v in hl_fields.items():
                if v and (k not in fields or not fields[k]):
                    fields[k] = v
            fields['is_label'] = True
        else:
            fields['is_label'] = False

    return _finalize_label_fields(fields)

def clean_and_merge_ocr_results(result):
    """
    Sắp xếp các bounding boxes theo dòng ngang và tự động ghép / khử trùng lặp ký tự
    giữa các mảnh text bị đứt đoạn trên cùng một dòng tem / mã barcode.
    Giữ lại chữ cái Unicode (Tiếng Việt), chữ số, khoảng trắng và các ký tự: -, *, _, /, :, .
    """
    if not result:
        return "", [], 0.0, {'is_label': False}

    boxes_with_text = []
    for item in result:
        if not item or len(item) < 2:
            continue
        box = item[0]
        text = str(item[1]).strip()
        score = float(item[2]) if len(item) > 2 else 1.0
        if not text:
            continue

        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        center_x = (min_x + max_x) / 2.0
        center_y = (min_y + max_y) / 2.0
        box_h = max_y - min_y
        dx = (box[1][0] - box[0][0]) if len(box) >= 2 else 0.0
        slope = ((box[1][1] - box[0][1]) / dx) if (len(box) >= 2 and dx > max(20.0, box_h * 1.2)) else None
        boxes_with_text.append({
            'min_x': min_x, 'max_x': max_x,
            'min_y': min_y, 'max_y': max_y,
            'center_x': center_x, 'center_y': center_y,
            'height': box_h, 'slope': slope,
            'text': text, 'score': score
        })

    if not boxes_with_text:
        return "", [], 0.0, {'is_label': False}

    avg_h = sum(b['height'] for b in boxes_with_text) / len(boxes_with_text)
    line_thresh = max(15.0, avg_h * 0.6)

    # Nhóm các box theo dòng ngang (Y-axis grouping)
    boxes_with_text.sort(key=lambda b: b['center_y'])
    lines = []
    current_line = [boxes_with_text[0]]
    for b in boxes_with_text[1:]:
        line_avg_y = sum(x['center_y'] for x in current_line) / len(current_line)
        if abs(b['center_y'] - line_avg_y) <= line_thresh:
            current_line.append(b)
        else:
            lines.append(current_line)
            current_line = [b]
    if current_line:
        lines.append(current_line)

    final_lines = []
    all_scores = [b['score'] for b in boxes_with_text]
    for line_boxes in lines:
        # Sắp xếp từ trái qua phải (X-axis)
        line_boxes.sort(key=lambda b: b['min_x'])

        merged_line = ""
        prev_box = None
        for b in line_boxes:
            txt = b['text']
            if not merged_line:
                merged_line = txt
            else:
                # Khử trùng lặp ký tự giữa 2 box kề nhau (ví dụ 'E3T' và 'T7S7...' -> 'E3T7S7...')
                overlap_len = 0
                max_check = min(len(merged_line), len(txt), 4)
                for k in range(max_check, 0, -1):
                    if merged_line[-k:] == txt[:k]:
                        overlap_len = k
                        break

                if overlap_len > 0:
                    merged_line += txt[overlap_len:]
                else:
                    gap = b['min_x'] - (prev_box['max_x'] if prev_box else b['min_x'])
                    if gap > 4:
                        merged_line += " " + txt
                    else:
                        merged_line += txt
            prev_box = b

        # Giữ lại chữ cái Unicode (Tiếng Việt), chữ số, khoảng trắng và các ký tự: -, *, +, _, /, :, .
        cleaned_line = re.sub(r'[^\w\s\-*+\/:\.]', '', merged_line, flags=re.UNICODE)
        cleaned_line = re.sub(r'[ \t]+', ' ', cleaned_line).strip()
        if cleaned_line:
            final_lines.append(cleaned_line)

    full_text = '\n'.join(final_lines)
    avg_conf = sum(all_scores) / len(all_scores) if all_scores else 0.0
    label_data = extract_label_info(boxes_with_text, lines, full_text, final_lines)
    return full_text, final_lines, round(avg_conf, 3), label_data

@app.route('/api/ocr/warmup', methods=['GET'])
def ocr_warmup():
    engine, err = _warmup_rapid_ocr()
    if engine is not None:
        return jsonify({'success': True, 'warmed': bool(_ocr_warmed)}), 200
    return jsonify({'success': False, 'error': err}), 500

def _extract_ocr_barcodes(lines, direct_barcodes=None, fallback_bc=None):
    """Thu thập toàn bộ mã barcode (material_resource id) riêng biệt từ decode quang học & các dòng OCR."""
    found = []
    seen = set()

    def _add(val):
        clean = re.sub(r'[^A-Za-z0-9]', '', str(val or '')).upper()
        if len(clean) >= 8 and clean not in seen:
            seen.add(clean)
            found.append(clean)

    for db_bc in (direct_barcodes or []):
        _add(db_bc)

    for line in (lines or []):
        for tok in re.split(r'[\s,;:|]+', str(line or '')):
            if not tok:
                continue
            # Tách thêm trường hợp 2 tem dính liền nhau qua hậu tố 'kg' (vd: 'VDB...0.000kgVDB...0.000kg')
            for sub_tok in re.split(r'(?i)(?<=\dkg)', tok):
                if not sub_tok:
                    continue
                upper_tok = re.sub(r'[^A-Za-z0-9.]', '', sub_tok).upper()
                if upper_tok.startswith('O') and len(upper_tok) >= 12 and upper_tok[1] in ('D', 'B'):
                    upper_tok = 'V' + upper_tok[1:]

                # Ưu tiên tách chính xác chuẩn barcode vật tư MES dài 21 ký tự (vd: VDB.../EDB...) khi bị dính liền trọng lượng '0.000kg' / '12.500kg'
                m_fixed = re.match(r'^([VE]DB[A-Z0-9]{18})(?:\d+\.\d+.*|\d+\s*KG.*)?$', upper_tok)
                if m_fixed:
                    _add(m_fixed.group(1))
                    continue

                # Tránh regex tham lam '\d+\.\d+' ăn mất chữ số cuối của barcode khi trọng lượng '0.000kg' dính sát
                trimmed = re.sub(r'0\.\d+\s*(?:KG|G|M|PCS)?.*$', '', upper_tok, flags=re.IGNORECASE)
                if trimmed == upper_tok:
                    trimmed = re.sub(r'\d+\.\d+.*$', '', upper_tok)
                trimmed = re.sub(r'\s*\d+\s*kg\b.*$', '', trimmed, flags=re.IGNORECASE)
                clean = re.sub(r'[^A-Za-z0-9]', '', trimmed).upper()
                if clean.startswith('O') and len(clean) >= 12 and clean[1] in ('D', 'B'):
                    clean = 'V' + clean[1:]
                if re.match(r'^(?:[VE]DB[A-Z0-9]{15,22}|V[A-Z0-9]{14,24})$', clean) and clean not in seen:
                    seen.add(clean)
                    found.append(clean)

    if fallback_bc:
        _add(fallback_bc)
    return found

_optional_ocr_modules = {}

def _get_optional_ocr_module(name):
    if name in _optional_ocr_modules:
        return _optional_ocr_modules[name]
    import importlib
    try:
        mod = importlib.import_module(name)
    except Exception as _imp_err:
        logger.debug(f"Optional OCR decoder '{name}' unavailable: {_imp_err}")
        mod = None
    _optional_ocr_modules[name] = mod
    return mod

def _decode_direct_barcodes(pil_img):
    """Giải mã trực tiếp barcode 1D/2D bằng zxingcpp hoặc pyzbar (dùng Pillow/NumPy, không lặp ImportError)."""
    direct_bcs = []
    zxingcpp = _get_optional_ocr_module('zxingcpp')
    pyzbar_mod = _get_optional_ocr_module('pyzbar.pyzbar') if zxingcpp is None else None
    if zxingcpp is None and pyzbar_mod is None:
        return direct_bcs

    gray = np.array(pil_img.convert('L'))
    if zxingcpp is not None:
        try:
            for target_mat in (gray, np.pad(gray, 20, mode='constant', constant_values=255)):
                for r in zxingcpp.read_barcodes(target_mat):
                    t = (r.text or '').strip()
                    if len(t) >= 8 and t not in direct_bcs:
                        direct_bcs.append(t)
                if direct_bcs:
                    return direct_bcs
        except Exception as _zx_err:
            logger.debug(f"zxingcpp decode skip: {_zx_err}")

    if pyzbar_mod is not None:
        try:
            for b in pyzbar_mod.decode(gray):
                b_str = b.data.decode('utf-8', errors='ignore').strip()
                if len(b_str) >= 8 and b_str not in direct_bcs:
                    direct_bcs.append(b_str)
        except Exception as _pzb_err:
            logger.debug(f"pyzbar decode skip: {_pzb_err}")

    return direct_bcs

@app.route('/api/ocr/recognize', methods=['POST'])
def ocr_recognize():
    t0 = time.perf_counter()
    engine, init_err = get_rapid_ocr_engine()
    if engine is None:
        return jsonify({
            'success': False,
            'engine_available': False,
            'init_error': init_err,
            'message': f'AI OCR Engine chưa được khởi tạo: {init_err}'
        }), 200

    image_bytes = None
    if 'file' in request.files:
        image_bytes = request.files['file'].read()
    elif 'image' in request.files:
        image_bytes = request.files['image'].read()
    elif request.is_json:
        data = request.get_json() or {}
        b64_str = data.get('image', '')
        if ',' in b64_str:
            b64_str = b64_str.split(',', 1)[1]
        try:
            image_bytes = base64.b64decode(b64_str)
        except Exception:
            image_bytes = None
    elif request.data:
        image_bytes = request.data

    if not image_bytes:
        return jsonify({'success': False, 'error': True, 'message': 'Không tìm thấy dữ liệu hình ảnh'}), 400

    try:
        img = Image.open(io.BytesIO(image_bytes))
        if img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info):
            bg = Image.new('RGB', img.size, (255, 255, 255))
            if img.mode != 'RGBA':
                img = img.convert('RGBA')
            bg.paste(img, mask=img.split()[3])
            img = bg
        elif img.mode != 'RGB':
            img = img.convert('RGB')

        # Giải mã barcode trên ảnh gốc trước khi thu nhỏ (nếu độ phân giải lớn)
        orig_direct_bcs = _decode_direct_barcodes(img) if max(img.width, img.height) > 1024 else []

        # Giới hạn cạnh dài tối đa 1024px để tối ưu thời gian chuẩn bị ảnh và nhận diện
        if max(img.width, img.height) > 1024:
            img.thumbnail((1024, 1024), Image.Resampling.BILINEAR)

        def score_label_candidate(l_data, direct_bcs=None, found_bcs=None):
            score = len(found_bcs or []) * 10
            if direct_bcs:
                score += len(direct_bcs) * 10
            if not l_data:
                return score
            if l_data.get('barcode') and len(l_data['barcode']) >= 12 and l_data['barcode'][0].upper() == 'V':
                score += 10
            elif l_data.get('barcode') and len(l_data['barcode']) >= 8:
                score += 4
            pt = l_data.get('production_time')
            if pt and re.search(r'\d{4}[-/.]\d{1,2}[-/.]\d{1,2}', str(pt)):
                score += 4
            et = l_data.get('expiry_time')
            if et and re.search(r'\d{4}[-/.]\d{1,2}[-/.]\d{1,2}', str(et)):
                score += 2
            pid = l_data.get('product_id')
            if pid and len(pid) >= 5 and not any(w in pid.lower() for w in ['tiep', 'mamay', 'sanpham', 'part']):
                score += 4
            lot = l_data.get('lot_number')
            if lot and re.search(r'\d+[-/]\d+', lot):
                score += 3
            st = l_data.get('station')
            if st and any(k in st.upper() for k in ['KV', 'STEEL', 'FC', 'P8', 'P9', 'MIXER', 'BUILD']):
                score += 3
            qty = l_data.get('quantity')
            if qty and re.search(r'^\d+(?:\.\d+)?$', str(qty).strip()):
                score += 1
            return score

        best_angle = 0
        best_label_data = None
        best_full_text = ''
        best_lines = []
        best_conf = 0.0
        best_direct_bcs = []
        best_barcodes = []
        best_score = -1

        for angle in [0, 90, 270]:
            cur_img = img if angle == 0 else img.rotate(angle, expand=True)
            cur_np = np.array(cur_img)

            direct_bcs = _decode_direct_barcodes(cur_img)
            if angle == 0 and orig_direct_bcs:
                direct_bcs = list(dict.fromkeys(list(orig_direct_bcs) + list(direct_bcs)))
            result, _elapse = engine(cur_np, use_cls=False)
            full_text, lines, avg_conf, label_data = clean_and_merge_ocr_results(result)
            found_bcs = _extract_ocr_barcodes(
                lines,
                direct_barcodes=direct_bcs,
                fallback_bc=(label_data.get('barcode') if label_data else None),
            )

            sc = score_label_candidate(label_data, direct_bcs, found_bcs)
            if sc > best_score:
                best_score = sc
                best_angle = angle
                best_label_data = label_data
                best_full_text = full_text
                best_lines = lines
                best_conf = avg_conf
                best_direct_bcs = direct_bcs
                best_barcodes = found_bcs

            # Fast exit nếu góc 0 đã có chất lượng tem rất tốt hoặc tìm thấy barcode
            if angle == 0 and (sc >= 10 or direct_bcs or found_bcs):
                break

        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)

        if best_direct_bcs and (not best_label_data or not best_label_data.get('barcode')):
            if not best_label_data:
                best_label_data = {'is_label': True}
            best_label_data['barcode'] = best_direct_bcs[0]
            best_label_data['is_label'] = True

        # TỰ ĐỘNG TRA CỨU BARCODE TỪ CSDL NẾU CHƯA CÓ MÃ VẠCH (Smart Database Barcode Resolution)
        if best_label_data:
            label_blocks = (
                best_label_data['labels']
                if isinstance(best_label_data.get('labels'), list) and best_label_data['labels']
                else [best_label_data]
            )
            for blk in label_blocks:
                blk_bc = blk.get('barcode') or ''
                if len(blk_bc) >= 12 and blk_bc in best_barcodes:
                    continue
                if not (blk.get('is_label') or best_score >= 4):
                    continue
                try:
                    mr_res, mr_cols = query_material_resource_by_label_fields(blk)
                    if mr_res and mr_cols and 'id' in mr_cols:
                        resolved_bc = mr_res[0][mr_cols.index('id')]
                        if resolved_bc:
                            blk['barcode'] = resolved_bc
                            blk['is_label'] = True
                            blk['resolved_from_db'] = True
                            if resolved_bc not in best_barcodes:
                                best_barcodes.append(resolved_bc)
                            if not best_label_data.get('barcode'):
                                best_label_data['barcode'] = resolved_bc
                            best_label_data['is_label'] = True
                            best_label_data['resolved_from_db'] = True
                            if not best_full_text:
                                best_full_text = resolved_bc
                            if not best_lines or resolved_bc not in best_lines:
                                best_lines.insert(0, resolved_bc)
                except Exception as _dbe:
                    logger.warning(f"Error resolving barcode from DB in ocr_recognize: {_dbe}")

        if best_barcodes:
            if not best_label_data:
                best_label_data = {'is_label': False}
            best_label_data['barcodes'] = best_barcodes
            if not best_label_data.get('barcode') and len(best_barcodes) == 1:
                best_label_data['barcode'] = best_barcodes[0]
            if len(best_barcodes) >= 2 and not best_label_data.get('is_label'):
                best_full_text = '\n'.join(best_barcodes)

        if best_label_data and best_label_data.get('barcode'):
            bc_val = best_label_data['barcode']
            if not best_full_text:
                best_full_text = bc_val
            if not best_lines:
                best_lines = [bc_val]
            elif bc_val not in best_lines:
                best_lines.insert(0, bc_val)

        if not best_full_text and not best_lines and not best_barcodes:
            return jsonify({
                'success': True,
                'engine_available': True,
                'text': '',
                'lines': [],
                'barcodes': [],
                'label_data': {'is_label': False},
                'message': 'Không tìm thấy ký tự trong hình ảnh',
                'latency_ms': elapsed_ms
            })

        return jsonify({
            'success': True,
            'engine_available': True,
            'text': best_full_text,
            'lines': best_lines,
            'barcodes': best_barcodes,
            'confidence': best_conf,
            'label_data': best_label_data,
            'latency_ms': elapsed_ms
        })
    except Exception as e:
        return jsonify({'success': False, 'error': True, 'message': f'Lỗi nhận diện OCR: {str(e)}'}), 500

# ==============================================================================
# CREATE KD MES ACCOUNT API (create-mes-account.exe & kvmes Postgres)
# ==============================================================================
def get_create_mes_account_exe_path():
    import os
    base_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(base_dir, "tools", "create_mes_account_tool", "create-mes-account.exe"),
        os.path.join(base_dir, "create_mes_account_tool", "create-mes-account.exe"),
        r"C:\Users\thsang\Desktop\create-mes-account-tool\create-mes-account.exe"
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None

@app.route('/api/account/create-kd-account', methods=['POST'])
@login_required
def api_create_kd_account():
    import tempfile
    import subprocess
    try:
        data = request.get_json(silent=True) or {}
        raw_input = data.get('accounts', [])

        if isinstance(raw_input, (str, dict)):
            raw_input = [raw_input]

        account_entries = []
        seen_accounts = set()

        for item in raw_input:
            if isinstance(item, dict):
                acc = str(item.get('account', '')).strip()
                dept = str(item.get('department', '')).strip() or 'B2210'
            else:
                acc = str(item).strip()
                dept = 'B2210'

            if acc and acc not in seen_accounts:
                seen_accounts.add(acc)
                account_entries.append({
                    'account': acc,
                    'department': dept
                })

        if not account_entries:
            return jsonify({
                'success': False,
                'message': 'Vui lòng nhập tài khoản hoặc tải lên file Excel hợp lệ.',
                'error_type': 'validation'
            }), 400

        # Tìm file thực thi create-mes-account.exe
        exe_path = get_create_mes_account_exe_path()
        if not exe_path:
            return jsonify({
                'success': False,
                'message': 'Không tìm thấy file thực thi create-mes-account.exe trong hệ thống.',
                'error_type': 'tool_not_found'
            }), 500

        tool_dir = os.path.dirname(exe_path)

        created_accounts = []
        failed_accounts = []

        insert_user_sql = """
        INSERT INTO kvmes."user" (id, account, department_id, leave_date, email, "name", active_directory_account)
        VALUES (%s, %s, %s, NULL, NULL, '', NULL)
        ON CONFLICT (id) DO NOTHING;
        """
        update_role_sql = "UPDATE kvmes.account SET roles = '{7}' WHERE id = %s;"

        # Xử lý tuần tự từng tài khoản
        for entry in account_entries:
            acc_id = entry['account']
            raw_dept = str(entry.get('department', '')).strip()
            dept_id = raw_dept.upper() if raw_dept else 'B2210'

            # 0. Kiểm tra ràng buộc Bộ phận (Bắt buộc bắt đầu bằng P hoặc B)
            if not dept_id.startswith('P') and not dept_id.startswith('B'):
                failed_accounts.append({
                    'account': acc_id,
                    'department': raw_dept or dept_id,
                    'reason': 'Bộ phận bắt đầu bằng P hoặc B'
                })
                continue

            # 1. Kiểm tra tài khoản đã tồn tại trong kvmes.account
            try:
                res, _ = execute_pg_select_query("SELECT id FROM kvmes.account WHERE id = %s;", (acc_id,))
                if res and len(res) > 0:
                    failed_accounts.append({
                        'account': acc_id,
                        'department': dept_id,
                        'reason': f'Tài khoản {acc_id} đã tồn tại trong hệ thống'
                    })
                    continue
            except Exception as check_err:
                failed_accounts.append({
                    'account': acc_id,
                    'department': dept_id,
                    'reason': f'Lỗi kiểm tra trùng lặp database: {str(check_err)}'
                })
                continue

            # 2. Sinh config YAML tạm thời cho tài khoản này
            yaml_lines = [
                "postgres:",
                "  address: 198.1.10.85",
                "  port: 5432",
                "  name: kverp",
                "  username: postgres",
                "  password: kenda",
                "  schema: kvmes",
                "action: create",
                "ids:",
                f"    - {acc_id}"
            ]
            yaml_content = "\n".join(yaml_lines) + "\n"

            temp_cfg_fd, temp_cfg_path = tempfile.mkstemp(prefix=f"mes_acc_{acc_id}_", suffix=".yaml")
            cli_success = False
            cli_error_msg = ""

            try:
                with os.fdopen(temp_cfg_fd, 'w', encoding='utf-8') as f:
                    f.write(yaml_content)

                cmd = [exe_path, f"--config={temp_cfg_path}"]
                run_res = subprocess.run(cmd, cwd=tool_dir, capture_output=True, text=True, timeout=40)

                if run_res.returncode == 0:
                    cli_success = True
                else:
                    if "ACCOUNT_ALREADY_EXISTS" in run_res.stdout:
                        cli_error_msg = f'Tài khoản {acc_id} đã tồn tại trong kvmes.account'
                    else:
                        cli_error_msg = (run_res.stderr or run_res.stdout or f'Mã lỗi {run_res.returncode}').strip()

            except Exception as cli_exc:
                cli_error_msg = f'Lỗi thực thi CLI: {str(cli_exc)}'
            finally:
                if os.path.exists(temp_cfg_path):
                    try:
                        os.remove(temp_cfg_path)
                    except Exception:
                        pass

            if not cli_success:
                failed_accounts.append({
                    'account': acc_id,
                    'department': dept_id,
                    'reason': cli_error_msg or 'Lỗi không xác định từ create-mes-account.exe'
                })
                continue

            # 3. Ghi dữ liệu vào kvmes."user"
            try:
                execute_pg_update_query(insert_user_sql, (acc_id, acc_id, dept_id))
            except Exception as user_err:
                app.logger.warning(f"Lỗi khi insert vào kvmes.user cho {acc_id}: {user_err}")

            # 4. Cập nhật phân quyền roles = '{7}' trong kvmes.account
            try:
                execute_pg_update_query(update_role_sql, (acc_id,))
            except Exception as role_err:
                app.logger.warning(f"Lỗi khi update roles cho {acc_id}: {role_err}")

            created_accounts.append({
                'account': acc_id,
                'department': dept_id,
                'roles': '{7}'
            })

        # Xây dựng phản hồi kết quả
        total_req = len(account_entries)
        total_created = len(created_accounts)
        total_failed = len(failed_accounts)

        if total_req == 1:
            if total_created == 1:
                return jsonify({
                    'success': True,
                    'message': f'Tạo tài khoản "{created_accounts[0]["account"]}" thành công!',
                    'created_accounts': created_accounts,
                    'failed_accounts': [],
                    'total_requested': 1,
                    'total_created': 1
                })
            else:
                return jsonify({
                    'success': False,
                    'message': failed_accounts[0]['reason'],
                    'error_type': 'account_exists' if 'đã tồn tại' in failed_accounts[0]['reason'] else 'create_error',
                    'created_accounts': [],
                    'failed_accounts': failed_accounts,
                    'total_requested': 1,
                    'total_created': 0
                }), 400

        # Trường hợp tạo hàng loạt (Bulk SLL)
        if total_created == 0:
            return jsonify({
                'success': False,
                'message': f'Tất cả {total_failed} tài khoản đều không thể tạo được',
                'created_accounts': [],
                'failed_accounts': failed_accounts,
                'total_requested': total_req,
                'total_created': 0
            }), 400

        if total_failed == 0:
            message = f'Tạo thành công toàn bộ {total_created} tài khoản!'
        else:
            message = f'Tạo thành công {total_created}/{total_req} tài khoản ({total_failed} tài khoản bị lỗi/trùng)'

        return jsonify({
            'success': True,
            'message': message,
            'created_accounts': created_accounts,
            'failed_accounts': failed_accounts,
            'total_requested': total_req,
            'total_created': total_created
        })

    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'Lỗi hệ thống khi tạo tài khoản: {str(e)}',
            'error_type': 'exception'
        }), 500

# In-Memory Cache for Resolved MES Passwords (O(1) instant lookup)
_MES_PASSWORD_CACHE = {}
_MES_PASSWORD_CACHE_LOCK = threading.Lock()

def _cache_mes_password(pwd_bytes, value):
    with _MES_PASSWORD_CACHE_LOCK:
        _MES_PASSWORD_CACHE[pwd_bytes] = value
    return value


def resolve_mes_account_password(acc_id, raw_pwd, dept_id=None):
    """Giải mã mật khẩu MES qua tra cứu tiền ảnh SHA-256 theo mẫu phổ biến."""
    if not raw_pwd:
        return '-'
    pwd_bytes = bytes(raw_pwd) if isinstance(raw_pwd, (bytes, bytearray, memoryview)) else (raw_pwd.encode('utf-8') if isinstance(raw_pwd, str) else None)
    if not pwd_bytes:
        return str(raw_pwd)

    # 0. Cache Hit: O(1) in < 0.001ms
    if pwd_bytes in _MES_PASSWORD_CACHE:
        return _MES_PASSWORD_CACHE[pwd_bytes]

    sha256 = hashlib.sha256

    def _try(candidate):
        if sha256(candidate.encode('utf-8')).digest() == pwd_bytes:
            return _cache_mes_password(pwd_bytes, candidate)
        return None

    # 1. Biến thể tên tài khoản & bộ phận O(1) (< 0.5ms)
    acc_bases = []
    seen_bases = set()

    def _add_base(val):
        if val and val not in seen_bases:
            seen_bases.add(val)
            acc_bases.append(val)

    for variant in (acc_id, acc_id.lower(), acc_id.upper(), acc_id.capitalize()):
        _add_base(variant)

    # Hỗ trợ tên lặp đôi (vd: maimai -> mai)
    if len(acc_id) >= 4 and len(acc_id) % 2 == 0:
        half = acc_id[:len(acc_id) // 2]
        if half.lower() == acc_id[len(acc_id) // 2:].lower():
            for variant in (half, half.lower(), half.upper(), half.capitalize()):
                _add_base(variant)

    acc_suffixes = (
        '', '1', '12', '123', '1234', '12345', '123456',
        '@123', '@1234', '@123456', '123@', '01', '88', '99',
        *(str(y) for y in range(2020, 2031)),
    )
    acc_prefixes = ('123', '1234', '123456', '0', '1')

    for base in acc_bases:
        for suf in acc_suffixes:
            hit = _try(f"{base}{suf}")
            if hit is not None:
                return hit
        for pre in acc_prefixes:
            hit = _try(f"{pre}{base}")
            if hit is not None:
                return hit

    dept_clean = str(dept_id or '').strip()
    if dept_clean and dept_clean != '-':
        dept_tokens = []
        seen_dept = set()
        raw_depts = [dept_clean, dept_clean.lower(), dept_clean.upper()]
        if len(dept_clean) > 1 and dept_clean[0].isalpha():
            raw_depts.append(dept_clean[1:])
        for tok in raw_depts:
            if tok and tok not in seen_dept:
                seen_dept.add(tok)
                dept_tokens.append(tok)

        dept_combos = ('123', '1234', '123456', '@123', *(str(y) for y in range(2018, 2036)))
        for dtok in dept_tokens:
            hit = _try(dtok)
            if hit is not None:
                return hit
            for extra in dept_combos:
                hit = _try(f"{dtok}{extra}") or _try(f"{extra}{dtok}")
                if hit is not None:
                    return hit

    # 2. Mật khẩu phổ biến O(1)
    common_list = (
        '123456', '12345', '12345678', '123456789', 'admin', 'password',
        'kenda', 'kdmes', 'kverp', '000000', '111111',
        '1234', '1234567', '1234567890', '0000', '1111', '8888', '9999',
        '666666', '888888', '999999', '123123',
        'kenda123', 'kenda1234', 'kenda123456', 'kenda@123', 'Kenda@123', 'Kenda123',
        'admin123', '123456a', '123456@', '123456a@', 'a123456', 'qwerty', 'abc123',
    )
    for c in common_list:
        hit = _try(c)
        if hit is not None:
            return hit

    # 3. Mã thẻ nhân viên 6 số (000000..999999) và 4 số (0000..9999)
    for n in range(1000000):
        cand = f"{n:06d}".encode('ascii')
        if sha256(cand).digest() == pwd_bytes:
            return _cache_mes_password(pwd_bytes, cand.decode('ascii'))

    for n in range(10000):
        cand = f"{n:04d}".encode('ascii')
        if sha256(cand).digest() == pwd_bytes:
            return _cache_mes_password(pwd_bytes, cand.decode('ascii'))

    # 4. Tên tài khoản (lower/capitalize) + 4 số (0000..9999)
    short_bases = []
    seen_short = set()
    for base in acc_bases:
        for v in (base.lower(), base.capitalize()):
            if v and v not in seen_short:
                seen_short.add(v)
                short_bases.append(v)

    for base in short_bases:
        base_b = base.encode('utf-8')
        for n in range(10000):
            cand = base_b + f"{n:04d}".encode('ascii')
            if sha256(cand).digest() == pwd_bytes:
                return _cache_mes_password(pwd_bytes, cand.decode('utf-8'))

    # 5. Ngày tháng (DDMMYYYY, YYYYMMDD, DDMMYY, YYMMDD, MMDDYYYY) 1950..2035
    for y in range(1950, 2036):
        ys = f"{y:04d}"
        y2 = ys[2:]
        for m in range(1, 13):
            ms = f"{m:02d}"
            for d in range(1, 32):
                ds = f"{d:02d}"
                for fmt in (ds + ms + ys, ys + ms + ds, ds + ms + y2, y2 + ms + ds, ms + ds + ys):
                    cand = fmt.encode('ascii')
                    if sha256(cand).digest() == pwd_bytes:
                        return _cache_mes_password(pwd_bytes, fmt)

    # 6. Mật khẩu tùy chỉnh không xác định -> cache None
    return _cache_mes_password(pwd_bytes, None)


def _build_account_password_fields(acc_id, raw_pwd, dept_id):
    """Trả về (password_resolved, password_status, password_hash_prefix)."""
    if not raw_pwd:
        return '-', 'empty', ''
    raw_hex = bytes(raw_pwd).hex() if isinstance(raw_pwd, (bytes, bytearray, memoryview)) else ''
    pwd_resolved = resolve_mes_account_password(acc_id, raw_pwd, dept_id=dept_id)
    if pwd_resolved is not None and pwd_resolved != '-':
        return pwd_resolved, 'resolved', raw_hex[:16]
    return None, 'hashed', raw_hex[:16]

@app.route('/api/account/check-kd-account', methods=['GET', 'POST'])
@login_required
def api_check_kd_account():
    try:
        search_term = ''
        if request.method == 'POST':
            data = request.get_json(silent=True) or {}
            search_term = str(data.get('account_id') or data.get('id') or data.get('query') or '').strip()
        else:
            search_term = str(request.args.get('account_id') or request.args.get('id') or request.args.get('query') or '').strip()

        if not search_term:
            return jsonify({
                'success': True,
                'result': [],
                'total': 0,
                'message': 'Vui lòng nhập tên tài khoản'
            })

        sql = """
        SELECT 
            a.id, 
            a.password, 
            a.roles, 
            u.department_id, 
            u.active_directory_account
        FROM kvmes.account a
        LEFT JOIN kvmes."user" u ON a.id = u.id
        WHERE a.id ILIKE %s
        ORDER BY a.id ASC
        LIMIT 500;
        """
        pattern = f"%{search_term}%"
        rows, cols = execute_pg_select_query(sql, (pattern,))

        result_list = []
        for r in rows:
            acc_id = str(r[0] or '').strip()
            raw_pwd = r[1]
            roles_val = r[2]
            dept_id = str(r[3] or '').strip() if r[3] is not None else '-'
            ad_account = str(r[4] or '').strip() if r[4] is not None else '-'

            # Định dạng roles
            roles_list = []
            if isinstance(roles_val, (list, tuple, set)):
                for x in roles_val:
                    try:
                        roles_list.append(int(x))
                    except (ValueError, TypeError):
                        pass
                roles_str = '{' + ','.join(str(x) for x in roles_list) + '}'
            elif roles_val is not None:
                try:
                    roles_list = [int(roles_val)]
                except (ValueError, TypeError):
                    roles_list = []
                roles_str = str(roles_val)
            else:
                roles_str = '-'

            pwd_resolved, pwd_status, pwd_hash_short = _build_account_password_fields(acc_id, raw_pwd, dept_id)

            result_list.append({
                'id': acc_id,
                'password': pwd_resolved,
                'password_status': pwd_status,
                'password_hash': pwd_hash_short,
                'roles': roles_str,
                'roles_list': roles_list,
                'department_id': dept_id or '-',
                'active_directory_account': ad_account or '-'
            })

        return jsonify({
            'success': True,
            'result': result_list,
            'total': len(result_list),
            'search_term': search_term
        })

    except Exception as e:
        app.logger.error(f"Lỗi API check-kd-account: {e}", exc_info=True)
        return jsonify({
            'success': False,
            'message': f'Lỗi hệ thống khi tra cứu tài khoản: {str(e)}',
            'error_type': 'exception'
        }), 500


@app.route('/api/account/fetch-all-accounts', methods=['GET', 'POST'])
@login_required
def api_fetch_all_accounts():
    """Tải toàn bộ danh sách tài khoản từ bảng kvmes.account."""
    try:
        sql = """
        SELECT 
            a.id, 
            a.password, 
            a.roles, 
            u.department_id, 
            u.active_directory_account
        FROM kvmes.account a
        LEFT JOIN kvmes."user" u ON a.id = u.id
        ORDER BY a.id ASC;
        """
        rows, cols = execute_pg_select_query(sql)

        result_list = []
        for r in (rows or []):
            acc_id = str(r[0] or '').strip()
            raw_pwd = r[1]
            roles_val = r[2]
            dept_id = str(r[3] or '').strip() if r[3] is not None else '-'
            ad_account = str(r[4] or '').strip() if r[4] is not None else '-'

            roles_list = []
            if isinstance(roles_val, (list, tuple, set)):
                for x in roles_val:
                    try:
                        roles_list.append(int(x))
                    except (ValueError, TypeError):
                        pass
                roles_str = '{' + ','.join(str(x) for x in roles_list) + '}'
            elif roles_val is not None:
                try:
                    roles_list = [int(roles_val)]
                except (ValueError, TypeError):
                    roles_list = []
                roles_str = str(roles_val)
            else:
                roles_str = '-'

            pwd_resolved, pwd_status, pwd_hash_short = _build_account_password_fields(acc_id, raw_pwd, dept_id)

            result_list.append({
                'id': acc_id,
                'password': pwd_resolved,
                'password_status': pwd_status,
                'password_hash': pwd_hash_short,
                'roles': roles_str,
                'roles_list': roles_list,
                'department_id': dept_id or '-',
                'active_directory_account': ad_account or '-'
            })

        return jsonify({
            'success': True,
            'result': result_list,
            'total': len(result_list)
        })

    except Exception as e:
        app.logger.error(f"Lỗi API fetch-all-accounts: {e}", exc_info=True)
        return jsonify({
            'success': False,
            'message': f'Lỗi hệ thống khi tải toàn bộ tài khoản: {str(e)}'
        }), 500


@app.route('/api/account/update-kd-accounts', methods=['POST'])
@login_required
def api_update_kd_accounts():
    try:
        data = request.get_json(silent=True) or {}
        updates = data.get('updates') or []
        if not updates:
            return jsonify({
                'success': False,
                'message': 'Không có dữ liệu thay đổi nào để cập nhật'
            }), 400

        updated_count = 0
        with get_pg_connection() as conn:
            cur = conn.cursor()
            for item in updates:
                acc_id = str(item.get('id') or '').strip()
                if not acc_id:
                    continue

                raw_roles = item.get('roles')
                roles_list = []
                if isinstance(raw_roles, (list, tuple, set)):
                    for x in raw_roles:
                        try:
                            roles_list.append(int(x))
                        except (ValueError, TypeError):
                            pass
                elif raw_roles is not None:
                    try:
                        roles_list.append(int(raw_roles))
                    except (ValueError, TypeError):
                        pass

                new_password = item.get('password')
                if new_password is not None and str(new_password).strip() != '':
                    pwd_str = str(new_password).strip()
                    pwd_hash = hashlib.sha256(pwd_str.encode('utf-8')).digest()
                    with _MES_PASSWORD_CACHE_LOCK:
                        _MES_PASSWORD_CACHE[pwd_hash] = pwd_str
                    cur.execute(
                        "UPDATE kvmes.account SET password = %s, roles = %s WHERE id = %s",
                        (pwd_hash, roles_list, acc_id)
                    )
                else:
                    cur.execute(
                        "UPDATE kvmes.account SET roles = %s WHERE id = %s",
                        (roles_list, acc_id)
                    )
                updated_count += 1

            conn.commit()
            cur.close()

        return jsonify({
            'success': True,
            'message': f'Đã cập nhật thành công {updated_count} tài khoản',
            'updated_count': updated_count
        })

    except Exception as e:
        app.logger.error(f"Lỗi API update-kd-accounts: {e}", exc_info=True)
        return jsonify({
            'success': False,
            'message': f'Lỗi hệ thống khi cập nhật tài khoản: {str(e)}',
            'error_type': 'exception'
        }), 500


# ==============================================================================
# 🔮 BYPASS - MES REMOTE TOGGLE & AUDIT LOG CONTROLLER
# Hỗ trợ đa máy chủ: 198.1.10.8 và 198.1.10.85
# ==============================================================================
BYPASS_SERVERS = {
    "198.1.10.8": {
        "host": "198.1.10.8",
        "port": 22,
        "user": "root",
        "pass": "123",
        "hostkey": "SHA256:AEDoTrINFBrEORA6fnbAqmG0m5hHiTRI0HkjODBUtsc",
        "service_dir": "/srv/go/service/mes",
        "compose_file": "/srv/go/service/mes/docker-compose.yml",
        "restart_cmd": "cd /srv/go/service/mes && ./restart",
    },
    "198.1.10.85": {
        "host": "198.1.10.85",
        "port": 22,
        "user": "root",
        "pass": "kenda",
        "hostkey": "SHA256:JXdCoBAoNiOJYpiLW9GOe+vX3SIrASpAE8AU3qQSaUY",
        "service_dir": "/srv/go/service/mes",
        "compose_file": "/srv/go/service/mes/docker-compose.yml",
        "restart_cmd": "cd /srv/go/service/mes && ./restart",
    }
}
DEFAULT_BYPASS_SERVER = "198.1.10.85"
BYPASS_SSH_HOST = DEFAULT_BYPASS_SERVER
BYPASS_LOG_FILE_PATH = r"\\198.1.10.2\Vitinh\Thu\QUAN TRONG KHONG XOA\log_avada_kedavra.txt"

def normalize_bypass_server(server_ip: str = None) -> str:
    """Chuẩn hóa địa chỉ máy chủ đích (hỗ trợ '198.1.10.8' và '198.1.10.85')."""
    if not server_ip:
        return DEFAULT_BYPASS_SERVER
    s = str(server_ip).strip()
    if s in BYPASS_SERVERS:
        return s
    if s.endswith('.85') or s == '85' or s == '10.85':
        return '198.1.10.85'
    if s.endswith('.8') or s == '8' or s == '10.8':
        return '198.1.10.8'
    return DEFAULT_BYPASS_SERVER

def get_bypass_server_config(server_ip: str = None) -> dict:
    norm = normalize_bypass_server(server_ip)
    return BYPASS_SERVERS.get(norm, BYPASS_SERVERS[DEFAULT_BYPASS_SERVER])

def get_plink_binary_path():
    """Tìm đường dẫn thực thi plink.exe hoặc ssh."""
    candidates = [
        os.path.join(os.path.dirname(os.path.abspath(__file__)), 'tools', 'plink.exe'),
        r"C:\Program Files\PuTTY\plink.exe",
        r"C:\Program Files (x86)\PuTTY\plink.exe",
        "plink.exe"
    ]
    for p in candidates:
        if os.path.exists(p):
            return p
    return "plink.exe"

def run_bypass_ssh_cmd(cmd_str: str, server_ip: str = None, timeout: int = 40):
    """Thực thi SSH command sử dụng paramiko (từ ocr_libs) hoặc fallback plink.exe trên máy chủ chỉ định."""
    cfg = get_bypass_server_config(server_ip)
    target_host = cfg["host"]
    target_port = cfg["port"]
    target_user = cfg["user"]
    target_pass = cfg["pass"]
    target_hostkey = cfg["hostkey"]

    if target_host == "198.1.10.8" or server_ip == "198.1.10.8":
        timeout = min(timeout, 3)

    try:
        import paramiko
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        client.connect(
            target_host,
            port=target_port,
            username=target_user,
            password=target_pass,
            timeout=timeout,
            banner_timeout=timeout,
            auth_timeout=timeout
        )
        stdin, stdout, stderr = client.exec_command(cmd_str, timeout=timeout)
        out = stdout.read().decode('utf-8', errors='ignore')
        err = stderr.read().decode('utf-8', errors='ignore')
        client.close()
        return out, err
    except Exception as paramiko_err:
        err_msg = str(paramiko_err).lower()
        if "timed out" in err_msg or "timeout" in err_msg:
            raise paramiko_err
        plink_bin = get_plink_binary_path()
        if os.path.exists(plink_bin) or shutil.which("plink.exe"):
            args = [
                plink_bin,
                "-ssh",
                "-batch",
                "-noagent",
                "-noshare",
                "-hostkey", target_hostkey,
                "-l", target_user,
                "-pw", target_pass,
                target_host,
                cmd_str
            ]
            proc = subprocess.run(args, capture_output=True, text=True, encoding='utf-8', errors='ignore', timeout=timeout)
            if proc.returncode != 0 and not proc.stdout:
                raise Exception(proc.stderr.strip() or f"Lỗi thực thi lệnh SSH tới {target_host} (Exit code {proc.returncode})")
            return proc.stdout, proc.stderr
        raise paramiko_err

def run_bypass_ssh_write(content_str: str, remote_path: str, server_ip: str = None, timeout: int = 30):
    """Ghi nội dung file lên máy chủ từ xa qua SSH stdin hoặc SFTP."""
    cfg = get_bypass_server_config(server_ip)
    target_host = cfg["host"]
    target_port = cfg["port"]
    target_user = cfg["user"]
    target_pass = cfg["pass"]
    target_hostkey = cfg["hostkey"]

    if target_host == "198.1.10.8" or server_ip == "198.1.10.8":
        timeout = min(timeout, 3)

    try:
        import paramiko
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        client.connect(
            target_host,
            port=target_port,
            username=target_user,
            password=target_pass,
            timeout=timeout,
            banner_timeout=timeout,
            auth_timeout=timeout
        )
        sftp = client.open_sftp()
        with sftp.file(remote_path, 'w') as f:
            f.write(content_str.encode('utf-8'))
        sftp.close()
        client.close()
        return "", ""
    except Exception as paramiko_err:
        err_msg = str(paramiko_err).lower()
        if "timed out" in err_msg or "timeout" in err_msg:
            raise paramiko_err
        plink_bin = get_plink_binary_path()
        if os.path.exists(plink_bin) or shutil.which("plink.exe"):
            args = [
                plink_bin,
                "-ssh",
                "-batch",
                "-noagent",
                "-noshare",
                "-hostkey", target_hostkey,
                "-l", target_user,
                "-pw", target_pass,
                target_host,
                f'cat > "{remote_path}"'
            ]
            proc = subprocess.run(args, input=content_str, capture_output=True, text=True, encoding='utf-8', errors='ignore', timeout=timeout)
            if proc.returncode != 0:
                raise Exception(proc.stderr.strip() or f"Lỗi ghi file qua SSH tới {target_host} (Exit code {proc.returncode})")
            return proc.stdout, proc.stderr
        raise paramiko_err

def append_bypass_log_lines(ip: str, note_lines: list, server: str = None):
    """Ghi đúng 5 dòng log kèm Máy chủ (Server), IP và thời gian (UTC+7) vào file log trên ổ mạng."""
    try:
        target_server = normalize_bypass_server(server)
        now_str = datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        target_file = BYPASS_LOG_FILE_PATH
        dir_path = os.path.dirname(target_file)
        if dir_path and not os.path.exists(dir_path):
            os.makedirs(dir_path, exist_ok=True)
            
        with open(target_file, 'a', encoding='utf-8') as f:
            for note in note_lines:
                f.write(f"{now_str} | {target_server} | {ip or 'Unknown'} | {note}\n")
    except Exception as e:
        app.logger.error(f"[BYPASS_LOG_ERROR] Lỗi khi ghi file log Bypass: {e}", exc_info=True)

def read_bypass_logs(limit: int = 1000):
    """Đọc lịch sử log Bypass từ file trên ổ mạng, trả về newest-first."""
    logs = []
    lines = []
    try:
        if os.path.exists(BYPASS_LOG_FILE_PATH):
            try:
                with open(BYPASS_LOG_FILE_PATH, 'r', encoding='utf-8') as f:
                    lines.extend(f.readlines())
            except Exception:
                pass

        for line in lines:
            line = line.strip()
            if not line:
                continue
            parts = [p.strip() for p in line.split('|')]
            if len(parts) >= 4:
                logs.append({
                    'time': parts[0],
                    'server': parts[1],
                    'ip': parts[2],
                    'note': '|'.join(parts[3:]).strip()
                })
            elif len(parts) == 3:
                logs.append({
                    'time': parts[0],
                    'server': DEFAULT_BYPASS_SERVER,
                    'ip': parts[1],
                    'note': parts[2]
                })
            elif len(parts) == 2:
                logs.append({
                    'time': parts[0],
                    'server': DEFAULT_BYPASS_SERVER,
                    'ip': '',
                    'note': parts[1]
                })
            else:
                logs.append({
                    'time': '',
                    'server': DEFAULT_BYPASS_SERVER,
                    'ip': '',
                    'note': line
                })
    except Exception as e:
        app.logger.error(f"[READ_BYPASS_LOGS_ERROR] Lỗi khi đọc file log: {e}", exc_info=True)
        
    logs.reverse()
    if limit and len(logs) > limit:
        logs = logs[:limit]
    for idx, item in enumerate(logs, 1):
        item['stt'] = idx
    return logs

def check_remote_bypass_status(server_ip: str = None):
    """Kiểm tra trạng thái máy chủ chỉ định (198.1.10.8 hoặc 198.1.10.85), file compose và container mes."""
    cfg = get_bypass_server_config(server_ip)
    target_host = cfg["host"]
    compose_file = cfg["compose_file"]
    cmd_timeout = 3 if (target_host == "198.1.10.8" or server_ip == "198.1.10.8") else 8

    try:
        # 1. Đọc file docker-compose.yml
        out, _ = run_bypass_ssh_cmd(f"cat {compose_file}", server_ip=target_host, timeout=cmd_timeout)
        is_active = False
        strict_mode_line = ""
        for line in out.splitlines():
            if '--strict-mode' in line:
                strict_mode_line = line.strip()
                if line.strip().startswith('#'):
                    is_active = True
                else:
                    is_active = False
                break

        # 2. Lấy thông tin container mes
        ps_out, _ = run_bypass_ssh_cmd(
            'docker ps --filter "name=mes" --format "{{.ID}}\t{{.Image}}\t{{.Status}}\t{{.Names}}"',
            server_ip=target_host,
            timeout=cmd_timeout
        )
        docker_ps_lines = ps_out.strip().splitlines()
        
        mes_container = None
        for d_line in docker_ps_lines:
            d_parts = d_line.split('\t')
            if len(d_parts) >= 4 and (d_parts[3] == 'mes' or '/mes:' in d_parts[1]):
                mes_container = {
                    'id': d_parts[0],
                    'image': d_parts[1],
                    'status': d_parts[2],
                    'name': d_parts[3]
                }
                break

        return {
            'server': target_host,
            'connected': True,
            'is_active': is_active,
            'strict_mode_line': strict_mode_line,
            'container': mes_container,
            'message': f'Kết nối máy chủ {target_host} thành công'
        }
    except Exception as e:
        return {
            'server': target_host,
            'connected': False,
            'is_active': False,
            'strict_mode_line': '',
            'container': None,
            'message': f'Lỗi kiểm tra SSH ({target_host}): {str(e)}'
        }

def toggle_remote_bypass(target_action: str, client_ip: str, server_ip: str = None):
    """Thực hiện bật/tắt Bypass trên máy chủ chỉ định và ghi 5 dòng log."""
    cfg = get_bypass_server_config(server_ip)
    target_host = cfg["host"]
    compose_file = cfg["compose_file"]
    restart_cmd = cfg["restart_cmd"]

    logs_generated = []
    action_label = "Kích hoạt" if target_action == 'activate' else "Ngưng kích hoạt"
    
    # 1. Dòng 1: Kích hoạt / Ngưng kích hoạt
    logs_generated.append(action_label)
    
    # 2. Dòng 2: Kết nối SSH root@<target_host>
    try:
        run_bypass_ssh_cmd("echo ping", server_ip=target_host, timeout=8)
        logs_generated.append(f"Kết nối thành công tới root@{target_host}")
    except Exception as e:
        err_msg = f"Lỗi kết nối tới root@{target_host}: {str(e)}"
        logs_generated.append(err_msg)
        append_bypass_log_lines(client_ip, logs_generated, server=target_host)
        return {
            'success': False,
            'server': target_host,
            'message': err_msg,
            'logs': logs_generated
        }

    # 3. Dòng 3: Đọc, sửa và lưu file docker-compose.yml
    try:
        out, _ = run_bypass_ssh_cmd(f"cat {compose_file}", server_ip=target_host, timeout=10)
        lines = out.splitlines()
        modified_lines = []
        found_target = False
        
        for line in lines:
            if '--strict-mode' in line:
                if target_action == 'activate':
                    new_line = re.sub(r'^(\s*)--strict-mode', r'\1# --strict-mode', line)
                else:
                    new_line = re.sub(r'^(\s*)#\s*--strict-mode', r'\1--strict-mode', line)
                modified_lines.append(new_line)
                found_target = True
            else:
                modified_lines.append(line)

        if not found_target:
            raise Exception("Không tìm thấy dòng --strict-mode trong docker-compose.yml")

        new_content = '\n'.join(modified_lines) + '\n'
        run_bypass_ssh_write(new_content, compose_file, server_ip=target_host, timeout=15)
        logs_generated.append("Sửa file và lưu file thành công")
    except Exception as e:
        err_msg = f"Sửa file và lưu file lỗi: {str(e)}"
        logs_generated.append(err_msg)
        append_bypass_log_lines(client_ip, logs_generated, server=target_host)
        return {
            'success': False,
            'server': target_host,
            'message': err_msg,
            'logs': logs_generated
        }

    # 4. Dòng 4: Chạy ./restart và parse output
    try:
        out, err = run_bypass_ssh_cmd(restart_cmd, server_ip=target_host, timeout=60)
        combined = (out + "\n" + err).strip()
        
        # Hỗ trợ cả Docker Compose v1 ("Removing mes ... done") và v2 ("Container mes Removed")
        removed_match = re.search(r'Container\s+mes\s+Removed(?:\s+[\d\.]+s)?|Removing\s+mes\s+\.\.\.\s+done', combined, re.IGNORECASE)
        started_match = re.search(r'Container\s+mes\s+Started(?:\s+[\d\.]+s)?|Creating\s+mes\s+\.\.\.\s+done', combined, re.IGNORECASE)
        
        if re.search(r'Removing\s+mes\s+\.\.\.\s+done', combined, re.IGNORECASE):
            removed_str = "Removing mes ... done"
        elif removed_match:
            removed_str = removed_match.group(0)
        else:
            removed_str = "Container mes Removed"

        if re.search(r'Creating\s+mes\s+\.\.\.\s+done', combined, re.IGNORECASE):
            started_str = "Creating mes ... done"
        elif started_match:
            started_str = started_match.group(0)
        else:
            started_str = "Container mes Started"
        
        logs_generated.append(f"{removed_str} | {started_str}")
    except Exception as e:
        err_msg = f"Lỗi thực thi restart: {str(e)}"
        logs_generated.append(err_msg)
        append_bypass_log_lines(client_ip, logs_generated, server=target_host)
        return {
            'success': False,
            'server': target_host,
            'message': err_msg,
            'logs': logs_generated
        }

    # 5. Dòng 5: Check docker ps của container mes
    try:
        ps_out, _ = run_bypass_ssh_cmd(
            'docker ps --filter "name=mes" --format "{{.ID}}\t{{.Image}}\t{{.Status}}\t{{.Names}}"',
            server_ip=target_host,
            timeout=10
        )
        container_id = "N/A"
        container_status = "N/A"
        container_image = "gitlab.kenda.com.tw:5555/kenda/mes:v0.30.10"
        
        for line in ps_out.strip().splitlines():
            parts = line.split('\t')
            if len(parts) >= 4 and (parts[3] == 'mes' or '/mes:' in parts[1]):
                container_id = parts[0]
                container_image = parts[1]
                container_status = parts[2]
                break
        
        logs_generated.append(f"Image: {container_image} | Container ID: {container_id} | Status: {container_status}")
    except Exception as e:
        logs_generated.append(f"Kiểm tra docker ps lỗi: {str(e)}")

    # Ghi log 5 dòng vào file kèm server
    append_bypass_log_lines(client_ip, logs_generated, server=target_host)

    new_is_active = (target_action == 'activate')
    return {
        'success': True,
        'server': target_host,
        'is_active': new_is_active,
        'message': f'Đã {"kích hoạt" if new_is_active else "ngưng kích hoạt"} Bypass trên máy chủ {target_host} thành công',
        'logs': logs_generated
    }

@app.route('/api/bypass/compose-content', methods=['GET'])
def api_bypass_compose_content():
    """Lấy nội dung file docker-compose.yml của máy chủ chỉ định (198.1.10.85 hoặc 198.1.10.8)."""
    try:
        server_ip = request.args.get('server', DEFAULT_BYPASS_SERVER)
        cfg = get_bypass_server_config(server_ip)
        target_host = cfg["host"]
        compose_file = cfg["compose_file"]
        out, _ = run_bypass_ssh_cmd(f"cat {compose_file}", server_ip=target_host, timeout=10)
        if not out.strip():
            return jsonify({
                'success': False,
                'message': f'Không thể đọc nội dung file {compose_file} trên {target_host}'
            }), 500
        return jsonify({
            'success': True,
            'server': target_host,
            'compose_file': compose_file,
            'content': out
        })
    except Exception as e:
        app.logger.error(f"Lỗi tải nội dung docker-compose.yml ({server_ip}): {e}", exc_info=True)
        return jsonify({
            'success': False,
            'message': f'Lỗi tải nội dung docker-compose.yml: {str(e)}'
        }), 500


@app.route('/api/bypass/status', methods=['GET'])
def api_bypass_status():
    """Lấy trạng thái hiện tại của Bypass và các dòng log gần nhất."""
    try:
        server_ip = request.args.get('server', DEFAULT_BYPASS_SERVER)
        status_info = check_remote_bypass_status(server_ip)
        logs = read_bypass_logs(limit=200)
        return jsonify({
            'success': True,
            'server': status_info.get('server', server_ip),
            'status': status_info,
            'logs': logs
        })
    except Exception as e:
        app.logger.error(f"Lỗi API bypass/status: {e}", exc_info=True)
        return jsonify({
            'success': False,
            'message': f'Lỗi kiểm tra trạng thái: {str(e)}'
        }), 500

@app.route('/api/bypass/toggle', methods=['POST'])
def api_bypass_toggle():
    """Kích hoạt hoặc ngưng kích hoạt Bypass."""
    try:
        data = request.get_json(silent=True) or {}
        action = data.get('action')
        server_ip = data.get('server', DEFAULT_BYPASS_SERVER)
        if action not in ['activate', 'deactivate']:
            return jsonify({
                'success': False,
                'message': 'Hành động không hợp lệ (yêu cầu "activate" hoặc "deactivate")'
            }), 400

        user_ip = get_client_ip()
        result = toggle_remote_bypass(action, user_ip, server_ip=server_ip)
        
        # Đọc lại toàn bộ log sau khi cập nhật
        all_logs = read_bypass_logs(limit=200)
        result['all_logs'] = all_logs
        
        status_code = 200 if result.get('success') else 500
        return jsonify(result), status_code
    except Exception as e:
        app.logger.error(f"Lỗi API bypass/toggle: {e}", exc_info=True)
        return jsonify({
            'success': False,
            'message': f'Lỗi hệ thống khi thao tác Bypass: {str(e)}'
        }), 500

@app.route('/api/bypass/logs', methods=['GET'])
def api_bypass_logs():
    """Tải toàn bộ danh sách lịch sử log Bypass."""
    try:
        logs = read_bypass_logs(limit=1000)
        return jsonify({
            'success': True,
            'logs': logs
        })
    except Exception as e:
        app.logger.error(f"Lỗi API bypass/logs: {e}", exc_info=True)
        return jsonify({
            'success': False,
            'message': f'Lỗi tải log: {str(e)}'
        }), 500


def extract_group_printers_from_yaml(raw_yaml: str) -> list:
    """
    Trích xuất printerName và defaultPrinterName (từ dòng comment) cho từng group trong raw YAML.
    """
    lines = raw_yaml.splitlines()
    groups_meta = []
    cur_g = None
    for idx, line in enumerate(lines):
        if re.match(r'^\s*-\s+stations:', line):
            if cur_g is not None:
                groups_meta.append(cur_g)
            cur_g = {'printerName': '', 'defaultPrinterName': '', 'isCustomPrinter': False}
        elif cur_g is not None:
            m_p = re.match(r'^\s*printerName\s*:\s*([^\s#]+)', line)
            if m_p:
                cur_g['printerName'] = m_p.group(1).strip()
            m_cp = re.match(r'^\s*(?:#|--)\s*(?:--\s*)?printerName\s*:\s*([^\s#]+)', line)
            if m_cp:
                cur_g['defaultPrinterName'] = m_cp.group(1).strip()
                cur_g['isCustomPrinter'] = True
            elif re.match(r'^[a-zA-Z0-9_-]+:', line) or line.startswith('---'):
                groups_meta.append(cur_g)
                cur_g = None
    if cur_g is not None:
        groups_meta.append(cur_g)
    return groups_meta


def fetch_remote_printers_manager(folder: str, server_ip: str = None) -> dict:
    """Đọc và parse file printers-manager.yaml trên server MES (mặc định 198.1.10.85)."""
    allowed_folders = ['p5300_ic', 'p8300', 'p8400', 'p9100']
    clean_folder = str(folder or '').strip()
    if clean_folder not in allowed_folders:
        return {
            'success': False,
            'message': f'Thư mục không hợp lệ: {clean_folder}. Các mục hợp lệ: {", ".join(allowed_folders)}'
        }

    target_server = normalize_bypass_server(server_ip or DEFAULT_BYPASS_SERVER)
    base_printers_dir = f"/srv/go/service/mesage/KV2/{clean_folder}/assets/services/printers"
    yaml_path = f"{base_printers_dir}/printers-manager.yaml"
    cmd = (
        f"if [ -f '{base_printers_dir}/printers-manager.yaml' ]; then echo '__PATH__:{base_printers_dir}/printers-manager.yaml'; cat '{base_printers_dir}/printers-manager.yaml'; "
        f"elif [ -f '{base_printers_dir}/printers-manager.yaml1' ]; then echo '__PATH__:{base_printers_dir}/printers-manager.yaml1'; cat '{base_printers_dir}/printers-manager.yaml1'; "
        f"elif [ -f '{base_printers_dir}/printers-manager.yml' ]; then echo '__PATH__:{base_printers_dir}/printers-manager.yml'; cat '{base_printers_dir}/printers-manager.yml'; "
        f"else echo '__FILE_NOT_FOUND__'; fi"
    )
    out, err = run_bypass_ssh_cmd(cmd, server_ip=target_server, timeout=15)

    if '__FILE_NOT_FOUND__' not in out and out.strip():
        # Trích xuất đường dẫn thực tế nếu có
        raw_content = out
        if '__PATH__:' in out:
            lines = out.splitlines()
            for i, line in enumerate(lines):
                if line.startswith('__PATH__:'):
                    yaml_path = line.replace('__PATH__:', '').strip()
                    raw_content = '\n'.join(lines[i+1:])
                    break

        try:
            import yaml
            docs = list(yaml.safe_load_all(raw_content))
            groups = []
            for d in docs:
                if isinstance(d, dict) and 'networkGroups' in d:
                    raw_groups = d.get('networkGroups')
                    if isinstance(raw_groups, list):
                        for g in raw_groups:
                            if isinstance(g, dict):
                                stations = g.get('stations') or []
                                if isinstance(stations, str):
                                    stations = [stations]
                                elif not isinstance(stations, list):
                                    stations = [str(stations)]
                                stations = [str(s).strip() for s in stations if s and str(s).strip()]
                                printer_name = str(g.get('printerName') or '').strip()
                                timeout = g.get('timeout', 2)
                                groups.append({
                                    'stations': stations,
                                    'printerName': printer_name,
                                    'timeout': timeout
                                })
                    break

            # Gắn defaultPrinterName và isCustomPrinter cho từng nhóm dựa trên raw_yaml
            groups_meta = extract_group_printers_from_yaml(raw_content)
            for idx, g in enumerate(groups):
                if idx < len(groups_meta):
                    meta = groups_meta[idx]
                    def_name = meta.get('defaultPrinterName') or g.get('printerName') or ''
                    g['defaultPrinterName'] = def_name
                    g['isCustomPrinter'] = bool(meta.get('isCustomPrinter')) or (g.get('printerName') != def_name)
                else:
                    g['defaultPrinterName'] = g.get('printerName') or ''
                    g['isCustomPrinter'] = False

            total_stations = sum(len(g['stations']) for g in groups)
            return {
                'success': True,
                'folder': clean_folder,
                'server': target_server,
                'yaml_path': yaml_path,
                'groups': groups,
                'total_groups': len(groups),
                'total_stations': total_stations,
                'raw_yaml': raw_content
            }
        except Exception as parse_err:
            app.logger.error(f"Lỗi parse YAML printers-manager.yaml ({clean_folder}): {parse_err}")
            return {
                'success': False,
                'message': f'Lỗi đọc cấu trúc YAML: {str(parse_err)}',
                'folder': clean_folder,
                'server': target_server,
                'raw_yaml': out
            }

    return {
        'success': False,
        'message': f'Không tìm thấy file printers-manager.yaml tại đường dẫn {yaml_path}',
        'folder': clean_folder,
        'server': target_server
    }

@app.route('/api/printer-setup/printers', methods=['GET', 'POST'])
def api_printer_setup_printers():
    """Lấy danh sách cấu hình máy in và công đoạn từ printers-manager.yaml."""
    try:
        if request.method == 'POST':
            data = request.get_json(silent=True) or {}
            folder = data.get('folder') or data.get('item')
            server_ip = data.get('server', DEFAULT_BYPASS_SERVER)
        else:
            folder = request.args.get('folder') or request.args.get('item')
            server_ip = request.args.get('server', DEFAULT_BYPASS_SERVER)

        if not folder:
            return jsonify({'success': False, 'message': 'Thiếu tham số thư mục máy in (folder/item)'}), 400

        res = fetch_remote_printers_manager(folder, server_ip=server_ip)
        status_code = 200 if res.get('success') else 500
        return jsonify(res), status_code
    except Exception as e:
        app.logger.error(f"Lỗi API /api/printer-setup/printers: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Lỗi hệ thống: {str(e)}'}), 500


def update_yaml_printers_manager_content(raw_yaml: str, updated_groups: list) -> str:
    """
    Cập nhật danh sách stations và printerName cho các groups trong file printers-manager.yaml
    đồng thời bảo tồn nguyên vẹn 100% comment, khoảng trắng và thụt lề (indent).
    Nếu máy in khác mặc định, ghi:
        printerName: <newPrinter>
        # -- printerName: <defaultPrinter>
    Nếu máy in trùng mặc định (hoặc được revert), ghi:
        printerName: <defaultPrinter>
    """
    lines = raw_yaml.splitlines()
    groups_info = []
    cur_g = None
    
    for idx, line in enumerate(lines):
        m_header = re.match(r'^(\s*)-\s+stations:', line)
        if m_header:
            if cur_g is not None:
                groups_info.append(cur_g)
            cur_g = {
                'header_idx': idx,
                'header_indent': m_header.group(1),
                'last_idx': idx,
                'station_lines': [],
                'station_indices': [],
                'ended_stations': False,
                'printer_idx': None,
                'printer_indent': '    ',
                'timeout_line': None,
                'comment_printer_idx': None,
                'orig_printer_name': '',
                'orig_default_printer_name': ''
            }
            continue
        if cur_g is not None:
            if re.match(r'^\s{2,6}-\s+', line) and not cur_g.get('ended_stations'):
                cur_g['station_lines'].append(line)
                cur_g['station_indices'].append(idx)
                cur_g['last_idx'] = idx
            elif re.match(r'^\s{2,6}[a-zA-Z0-9_-]+:', line):
                cur_g['ended_stations'] = True
                cur_g['last_idx'] = idx
                if re.match(r'^\s*timeout\s*:', line):
                    cur_g['timeout_line'] = line
                m_p = re.match(r'^(\s*)printerName\s*:\s*([^\s#]+)', line)
                if m_p:
                    cur_g['printer_idx'] = idx
                    cur_g['printer_indent'] = m_p.group(1)
                    cur_g['orig_printer_name'] = m_p.group(2).strip()
            elif re.match(r'^\s*(?:#|--)\s*(?:--\s*)?printerName\s*:\s*([^\s#]+)', line):
                if cur_g.get('printer_idx') is not None and idx == cur_g['printer_idx'] + 1:
                    cur_g['comment_printer_idx'] = idx
                    cur_g['last_idx'] = idx
                    m_cp = re.match(r'^\s*(?:#|--)\s*(?:--\s*)?printerName\s*:\s*([^\s#]+)', line)
                    cur_g['orig_default_printer_name'] = m_cp.group(1).strip()
            elif re.match(r'^[a-zA-Z0-9_-]+:', line) or line.startswith('---'):
                groups_info.append(cur_g)
                cur_g = None
    if cur_g is not None:
        groups_info.append(cur_g)

    if len(updated_groups) < len(groups_info):
        raise ValueError(f"Số lượng nhóm không khớp: YAML gốc có {len(groups_info)} nhóm, dữ liệu gửi lên có {len(updated_groups)} nhóm")

    # Chuẩn bị các nhóm mới được thêm ở cuối (nếu có) và chèn sau nhóm cuối cùng hiện tại
    # để giữ nguyên chỉ số dòng của các nhóm gốc 0..len(groups_info)-1
    if len(updated_groups) > len(groups_info):
        ref_g = groups_info[-1] if groups_info else None
        header_indent = ref_g['header_indent'] if ref_g else '  '
        field_indent = ref_g['printer_indent'] if ref_g else '    '
        station_indent = '    '
        if ref_g and ref_g['station_lines']:
            m_st = re.match(r'^(\s+)-\s+', ref_g['station_lines'][0])
            if m_st:
                station_indent = m_st.group(1)
        timeout_line = (ref_g.get('timeout_line') if ref_g else None) or f"{field_indent}timeout: 2"

        appended_lines = []
        for extra_g in updated_groups[len(groups_info):]:
            extra_stations = extra_g.get('stations') or []
            if isinstance(extra_stations, str):
                extra_stations = [extra_stations]
            extra_stations = [str(s).strip() for s in extra_stations if str(s).strip()]
            if not extra_stations:
                continue
            extra_printer = str(extra_g.get('printerName') or '').strip()
            if not extra_printer or extra_printer == '--':
                raise ValueError("Nhóm máy in mới chưa chọn máy in (printerName)")

            if appended_lines or groups_info:
                appended_lines.append("")
            appended_lines.append(f"{header_indent}- stations:")
            for st in extra_stations:
                appended_lines.append(f"{station_indent}- {st}")
            appended_lines.append(timeout_line)
            appended_lines.append(f"{field_indent}printerName: {extra_printer}")

        if appended_lines:
            if groups_info:
                insert_pos = groups_info[-1]['last_idx'] + 1
            else:
                net_idx = next((i for i, l in enumerate(lines) if re.match(r'^\s*networkGroups\s*:', l)), None)
                insert_pos = (net_idx + 1) if net_idx is not None else len(lines)
            lines[insert_pos:insert_pos] = appended_lines

    remaining_existing = len(groups_info)
    # Xử lý các nhóm từ dưới lên trên (bottom to top) để chỉ số dòng không bị lệch
    for g_idx in range(len(groups_info) - 1, -1, -1):
        g_info = groups_info[g_idx]
        new_g = updated_groups[g_idx]

        new_stations = new_g.get('stations') or []
        if isinstance(new_stations, str):
            new_stations = [new_stations]
        new_stations = [str(s).strip() for s in new_stations if str(s).strip()]

        if not new_stations:
            start_del = g_info['header_idx']
            end_del = g_info['last_idx']
            if (
                end_del + 1 < len(lines)
                and lines[end_del + 1].strip() == ''
                and (
                    start_del == 0
                    or lines[start_del - 1].strip() == ''
                    or re.match(r'^\s*networkGroups\s*:', lines[start_del - 1])
                )
            ):
                end_del += 1
            del lines[start_del:end_del + 1]
            remaining_existing -= 1
            continue

        # 1. Cập nhật printerName và comment máy in mặc định
        new_printer = str(new_g.get('printerName') or g_info['orig_printer_name']).strip()
        default_printer = str(new_g.get('defaultPrinterName') or g_info['orig_default_printer_name'] or new_printer).strip()

        p_indent = g_info['printer_indent'] or '    '
        if g_info['printer_idx'] is not None:
            if new_printer != default_printer:
                p_lines = [
                    f'{p_indent}printerName: {new_printer}',
                    f'{p_indent}# -- printerName: {default_printer}'
                ]
            else:
                p_lines = [
                    f'{p_indent}printerName: {default_printer}'
                ]
            
            start_p = g_info['printer_idx']
            end_p = g_info['comment_printer_idx'] if g_info['comment_printer_idx'] is not None else start_p
            lines[start_p:end_p+1] = p_lines

        # 2. Cập nhật stations

        indent = "    "
        if g_info['station_lines']:
            m = re.match(r'^(\s+)-\s+', g_info['station_lines'][0])
            if m:
                indent = m.group(1)

        existing_map = {}
        for line in g_info['station_lines']:
            st_name = re.sub(r'^\s*-\s*', '', re.split(r'\s+#', line)[0]).strip()
            existing_map[st_name] = line

        new_station_lines = []
        for st in new_stations:
            if st in existing_map:
                new_station_lines.append(existing_map[st])
            else:
                new_station_lines.append(f"{indent}- {st}")

        if g_info['station_indices']:
            start_i = g_info['station_indices'][0]
            end_i = g_info['station_indices'][-1]
            lines[start_i:end_i+1] = new_station_lines
        else:
            ins_i = g_info['header_idx'] + 1
            lines[ins_i:ins_i] = new_station_lines

    if remaining_existing == 0 and not any(
        (g.get('stations') or []) for g in updated_groups[len(groups_info):]
    ):
        for i, l in enumerate(lines):
            if re.match(r'^\s*networkGroups\s*:\s*$', l):
                lines[i] = f"{l.rstrip()} []"
                break

    trailing_newline = raw_yaml.endswith('\n') or raw_yaml.endswith('\r\n')
    sep = '\r\n' if '\r\n' in raw_yaml else '\n'
    result = sep.join(lines)
    if trailing_newline and not (result.endswith('\n') or result.endswith('\r\n')):
        result += sep

    list(yaml.safe_load_all(result))
    return result


def save_remote_printers_manager(folder: str, updated_groups: list, server_ip: str = None, client_ip: str = None) -> dict:
    """Lưu cấu hình printers-manager.yaml lên server MES (mặc định 198.1.10.85)."""
    allowed_folders = ['p5300_ic', 'p8300', 'p8400', 'p9100']
    clean_folder = str(folder or '').strip()
    if clean_folder not in allowed_folders:
        return {
            'success': False,
            'message': f'Thư mục không hợp lệ: {clean_folder}. Các mục hợp lệ: {", ".join(allowed_folders)}'
        }

    if not isinstance(updated_groups, list):
        return {
            'success': False,
            'message': 'Dữ liệu cấu hình groups không hợp lệ (yêu cầu dạng mảng/list)'
        }

    target_server = normalize_bypass_server(server_ip or DEFAULT_BYPASS_SERVER)
    yaml_path = f"/srv/go/service/mesage/KV2/{clean_folder}/assets/services/printers/printers-manager.yaml"

    fetch_res = fetch_remote_printers_manager(clean_folder, server_ip=target_server)
    if not fetch_res.get('success') or not fetch_res.get('raw_yaml'):
        return {
            'success': False,
            'message': f'Không thể đọc file printers-manager.yaml hiện tại: {fetch_res.get("message")}'
        }

    raw_yaml = fetch_res['raw_yaml']

    try:
        new_yaml_content = update_yaml_printers_manager_content(raw_yaml, updated_groups)
    except Exception as patch_err:
        app.logger.error(f"Lỗi tạo YAML printers-manager ({clean_folder}): {patch_err}", exc_info=True)
        return {
            'success': False,
            'message': f'Lỗi tạo cấu trúc YAML mới: {str(patch_err)}'
        }

    try:
        backup_cmd = f"test -f '{yaml_path}' && cp '{yaml_path}' '{yaml_path}.bak' || true"
        run_bypass_ssh_cmd(backup_cmd, server_ip=target_server, timeout=10)
    except Exception as bak_err:
        app.logger.warning(f"Không thể tạo file backup YAML: {bak_err}")

    try:
        run_bypass_ssh_write(new_yaml_content, yaml_path, server_ip=target_server, timeout=20)
        # Giữ đồng bộ cả printers-manager.yaml1 nếu có tồn tại trên server
        run_bypass_ssh_cmd(f"test -f '{yaml_path}1' && cp -p '{yaml_path}' '{yaml_path}1' || true", server_ip=target_server, timeout=10)
    except Exception as write_err:
        app.logger.error(f"Lỗi ghi file YAML lên server {target_server}: {write_err}", exc_info=True)
        return {
            'success': False,
            'message': f'Lỗi khi lưu file lên server: {str(write_err)}'
        }

    # 5. Khởi động lại dịch vụ trong thư mục tương ứng (cd /srv/go/service/mesage/KV2/{clean_folder} && ./restart)
    container_name = f"mesage_kv2_{clean_folder}"
    service_dir = f"/srv/go/service/mesage/KV2/{clean_folder}"
    restart_cmd = f"cd '{service_dir}' && ./restart"

    out_restart = ""
    err_restart = ""
    try:
        out_restart, err_restart = run_bypass_ssh_cmd(restart_cmd, server_ip=target_server, timeout=60)
    except Exception as restart_exc:
        app.logger.error(f"Lỗi chạy ./restart trong {service_dir}: {restart_exc}", exc_info=True)
        return {
            'success': True,
            'yaml_saved': True,
            'restart_success': False,
            'is_running': False,
            'container_name': container_name,
            'container_status': 'Error restarting',
            'message': f'Đã lưu printers-manager.yaml nhưng lỗi khi chạy restart: {str(restart_exc)}',
            'folder': clean_folder,
            'server': target_server,
            'yaml_path': yaml_path
        }

    # 6. Kiểm tra trạng thái docker ps của container
    time.sleep(1.5)
    container_id = "N/A"
    container_image = "gitlab.kenda.com.tw:5555/kenda/mesage:v0.21.13-fix.0"
    container_status = "N/A"

    format_ps_cmd = f"docker ps --filter name=^{container_name}$ --format '{{{{.ID}}}}\t{{{{.Image}}}}\t{{{{.Status}}}}\t{{{{.Names}}}}'"
    out_format_ps, _ = run_bypass_ssh_cmd(format_ps_cmd, server_ip=target_server, timeout=15)
    ps_cmd = f"docker ps --filter name={container_name}"
    out_ps, _ = run_bypass_ssh_cmd(ps_cmd, server_ip=target_server, timeout=15)

    for line in (out_format_ps or '').strip().splitlines():
        parts = line.split('\t')
        if len(parts) >= 3 and parts[0]:
            container_id = parts[0].strip()
            container_image = parts[1].strip()
            container_status = parts[2].strip()
            break

    is_running = bool(container_status != 'N/A' and ('Up' in container_status or 'running' in container_status.lower()))

    if not is_running:
        time.sleep(2.0)
        out_format_ps, _ = run_bypass_ssh_cmd(format_ps_cmd, server_ip=target_server, timeout=15)
        out_ps, _ = run_bypass_ssh_cmd(ps_cmd, server_ip=target_server, timeout=15)
        for line in (out_format_ps or '').strip().splitlines():
            parts = line.split('\t')
            if len(parts) >= 3 and parts[0]:
                container_id = parts[0].strip()
                container_image = parts[1].strip()
                container_status = parts[2].strip()
                break
        is_running = bool(container_status != 'N/A' and ('Up' in container_status or 'running' in container_status.lower()))

    if not is_running:
        out_format_ps_a, _ = run_bypass_ssh_cmd(f"docker ps -a --filter name=^{container_name}$ --format '{{{{.ID}}}}\t{{{{.Image}}}}\t{{{{.Status}}}}\t{{{{.Names}}}}'", server_ip=target_server, timeout=10)
        out_ps, _ = run_bypass_ssh_cmd(f"docker ps -a --filter name={container_name}", server_ip=target_server, timeout=10)
        for line in (out_format_ps_a or '').strip().splitlines():
            parts = line.split('\t')
            if len(parts) >= 3 and parts[0]:
                container_id = parts[0].strip()
                container_image = parts[1].strip()
                container_status = parts[2].strip()
                break

    simple_status = container_status if container_status != 'N/A' else 'Exited'

    # 7. Phân tích output restart
    combined_restart = (out_restart + "\n" + err_restart).strip()
    removed_match = re.search(r'Container\s+' + re.escape(container_name) + r'\s+Removed(?:\s+[\d\.]+s)?|Removing\s+' + re.escape(container_name) + r'\s+\.\.\.\s+done', combined_restart, re.IGNORECASE)
    started_match = re.search(r'Container\s+' + re.escape(container_name) + r'\s+Started(?:\s+[\d\.]+s)?|Creating\s+' + re.escape(container_name) + r'\s+\.\.\.\s+done|Starting\s+' + re.escape(container_name) + r'\s+\.\.\.\s+done', combined_restart, re.IGNORECASE)

    if removed_match:
        removed_str = removed_match.group(0)
    elif re.search(r'Removing\s+\.\.\.\s+done', combined_restart, re.IGNORECASE):
        removed_str = f"Removing {container_name} ... done"
    else:
        removed_str = f"Container {container_name} Removed"

    if started_match:
        started_str = started_match.group(0)
    elif re.search(r'Creating\s+\.\.\.\s+done', combined_restart, re.IGNORECASE):
        started_str = f"Creating {container_name} ... done"
    else:
        started_str = f"Container {container_name} Started"

    # 8. Ghi 4 dòng log chuẩn format Bypass
    from flask import has_request_context
    user_ip = client_ip or (get_client_ip() if has_request_context() else '198.1.10.72')
    note_lines = [
        f"Kết nối thành công tới root@{target_server}",
        "Sửa file và lưu file thành công",
        f"{removed_str} | {started_str}",
        f"Image: {container_image} | Container ID: {container_id} | Status: {simple_status}"
    ]
    append_bypass_log_lines(user_ip, note_lines, server=target_server)

    return {
        'success': True,
        'yaml_saved': True,
        'restart_success': is_running,
        'is_running': is_running,
        'container_name': container_name,
        'container_status': simple_status,
        'container_image': container_image,
        'container_id': container_id,
        'docker_ps': (out_ps or '').strip(),
        'message': f'Đã lưu printers-manager.yaml và khởi động lại {container_name} ({simple_status}) thành công' if is_running else f'Đã lưu printers-manager.yaml nhưng container {container_name} đang ở trạng thái {simple_status}',
        'folder': clean_folder,
        'server': target_server,
        'yaml_path': yaml_path,
        'restart_output': (out_restart or '').strip(),
        'logs': note_lines
    }


@app.route('/api/printer-setup/save-printers', methods=['POST'])
def api_printer_setup_save_printers():
    """Lưu cấu hình máy in và công đoạn vào printers-manager.yaml trên server MES."""
    try:
        data = request.get_json(silent=True) or {}
        folder = data.get('folder') or data.get('item')
        groups = data.get('groups')
        server_ip = data.get('server', DEFAULT_BYPASS_SERVER)
        client_ip = get_client_ip()

        if not folder:
            return jsonify({'success': False, 'message': 'Thiếu tham số thư mục máy in (folder)'}), 400
        if groups is None:
            return jsonify({'success': False, 'message': 'Thiếu tham số cấu hình groups'}), 400

        res = save_remote_printers_manager(folder, groups, server_ip=server_ip, client_ip=client_ip)
        status_code = 200 if res.get('success') else 500
        return jsonify(res), status_code
    except Exception as e:
        app.logger.error(f"Lỗi API /api/printer-setup/save-printers: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Lỗi hệ thống: {str(e)}'}), 500


@app.route('/api/printer-setup/available-stations', methods=['GET'])
def api_printer_setup_available_stations():
    """Lấy danh sách các station từ kvmes.station theo thư mục được chọn."""
    try:
        folder = (request.args.get('folder') or request.args.get('item') or '').strip().lower()

        if folder == 'p8300':
            where_clause = "WHERE id LIKE 'KV-P83%'"
        elif folder == 'p9100':
            where_clause = "WHERE id LIKE 'KV-P9%' OR id LIKE 'KV-P87%'"
        elif folder == 'p5300_ic':
            where_clause = "WHERE id LIKE 'KV-P5%'"
        elif folder == 'p8400':
            where_clause = "WHERE id LIKE 'KV-P84%'"
        else:
            where_clause = "WHERE id LIKE 'KV-P5%' OR id LIKE 'KV-P8%' OR id LIKE 'KV-P9%'"

        query = f"""
            SELECT id
            FROM kvmes.station
            {where_clause}
            ORDER BY id;
        """
        result, column_names = execute_pg_select_query(query)
        stations = [row[0] for row in (result or []) if row and row[0]]
        return jsonify({
            'success': True,
            'folder': folder,
            'stations': stations,
            'count': len(stations)
        })
    except Exception as e:
        app.logger.error(f"Lỗi API /api/printer-setup/available-stations: {e}", exc_info=True)
        return jsonify({
            'success': False,
            'message': f'Lỗi truy vấn danh sách station: {str(e)}',
            'stations': []
        }), 500


_cups_printers_cache = {
    'KV1': {'timestamp': 0, 'data': []},
    'KV2': {'timestamp': 0, 'data': []}
}

EXCLUDED_CUPS_PRINTERS = {
    'Brother_HL_L2360D_series',
    'Brother_HL_L2360D_series_94ddf8513242',
    'Brother_HL_L2360D_series_b42200678b34',
    'KV2-P8700-8_111'
}


def fetch_cups_printers_list(folder: str = None, env: str = None) -> list:
    """
    Lấy danh sách máy in từ CUPS 2.4.7 theo môi trường:
      - KV1: https://198.1.1.92:631/printers/ (Basic Auth root:kenda)
      - KV2: https://198.1.10.85:631/printers/ (Basic Auth root:kenda)
    Loại bỏ các máy in không dùng trong EXCLUDED_CUPS_PRINTERS.
    """
    now = time.time()
    target_env = (env or get_current_db_env() or 'KV2').strip().upper()
    if target_env not in ('KV1', 'KV2'):
        target_env = 'KV2'

    cache_entry = _cups_printers_cache.setdefault(target_env, {'timestamp': 0, 'data': []})
    printers = []

    if cache_entry['data'] and (now - cache_entry['timestamp'] < 30):
        printers = cache_entry['data']
    else:
        try:
            import urllib3
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
            import requests
            cups_host = "198.1.1.92" if target_env == 'KV1' else "198.1.10.85"
            url = f"https://{cups_host}:631/printers/"
            resp = requests.get(url, auth=('root', 'kenda'), verify=False, timeout=6)
            if resp.status_code == 200:
                raw_html = resp.text
                m = re.search(r'<TABLE[^>]*>(.*?)</TABLE>', raw_html, re.DOTALL | re.IGNORECASE)
                if m:
                    table_html = m.group(1)
                    trs = re.findall(r'<TR[^>]*>(.*?)</TR>', table_html, re.DOTALL | re.IGNORECASE)
                    for tr in trs[1:]:
                        tds = re.findall(r'<T[DH][^>]*>(.*?)</T[DH]>', tr, re.DOTALL | re.IGNORECASE)
                        clean_tds = [re.sub(r'<[^>]+>', '', td).strip() for td in tds]
                        if clean_tds:
                            queue_name = clean_tds[0]
                            description = clean_tds[1] if len(clean_tds) > 1 else ''
                            location = clean_tds[2] if len(clean_tds) > 2 else ''
                            status = clean_tds[4] if len(clean_tds) > 4 else (clean_tds[-1] if len(clean_tds) > 1 else 'Idle')
                            if queue_name and queue_name not in EXCLUDED_CUPS_PRINTERS:
                                printers.append({
                                    'queue_name': queue_name,
                                    'description': description,
                                    'location': location,
                                    'status': status or 'Idle'
                                })
                    if printers:
                        cache_entry['data'] = printers
                        cache_entry['timestamp'] = now
                        _cups_printers_cache[target_env] = cache_entry
        except Exception as e:
            app.logger.error(f"Lỗi fetch printers từ CUPS {target_env}: {e}")
            if cache_entry['data']:
                printers = cache_entry['data']

    clean_folder = (folder or '').strip().lower()
    if clean_folder == 'p8300':
        return [p for p in printers if p['queue_name'].upper().startswith('KV2_P83') or p['queue_name'].upper().startswith('KV2-P83')]
    elif clean_folder == 'p5300_ic':
        return [p for p in printers if p['queue_name'].upper().startswith('KV2_P5') or p['queue_name'].upper().startswith('KV2-P5')]
    elif clean_folder == 'p8400':
        return [p for p in printers if p['queue_name'].upper().startswith('KV2_P84') or p['queue_name'].upper().startswith('KV2-P84')]
    elif clean_folder == 'p9100':
        return [p for p in printers if (
            p['queue_name'].upper().startswith('KV2_P9') or p['queue_name'].upper().startswith('KV2-P9') or
            p['queue_name'].upper().startswith('KV2_P87') or p['queue_name'].upper().startswith('KV2-P87')
        )]
    return printers


@app.route('/api/printer-setup/available-printers', methods=['GET'])
def api_printer_setup_available_printers():
    """Lấy danh sách các máy in từ CUPS 2.4.7 theo môi trường KV1 hoặc KV2."""
    try:
        folder = (request.args.get('folder') or request.args.get('item') or '').strip().lower()
        env = request.args.get('env', '').strip() or request.headers.get('X-DB-Env', '').strip() or get_current_db_env()
        printers = fetch_cups_printers_list(folder, env=env)
        return jsonify({
            'success': True,
            'folder': folder,
            'env': env,
            'printers': printers,
            'count': len(printers)
        })
    except Exception as e:
        app.logger.error(f"Lỗi API /api/printer-setup/available-printers: {e}", exc_info=True)
        return jsonify({
            'success': False,
            'message': f'Lỗi truy vấn danh sách máy in CUPS: {str(e)}',
            'printers': []
        }), 500


# ==============================================================================
# SITE RESET RECOVERY (Khôi phục tem mất quantity do uploader SiteService.Upsert)
# ==============================================================================

SITE_RESET_RECOVERY_LOG_NET_PATH = r"\\198.1.10.2\Vitinh\Thu\QUAN TRONG KHONG XOA\site_reset_recovery_log.jsonl"
SITE_RESET_RECOVERY_LOG_LOCAL_PATH = os.path.join(_base_dir, "flask_session", "site_reset_recovery_log.jsonl")


def _get_site_reset_recovery_log_path() -> str:
    try:
        net_dir = os.path.dirname(SITE_RESET_RECOVERY_LOG_NET_PATH)
        if os.path.exists(net_dir):
            return SITE_RESET_RECOVERY_LOG_NET_PATH
    except Exception:
        pass
    os.makedirs(os.path.dirname(SITE_RESET_RECOVERY_LOG_LOCAL_PATH), exist_ok=True)
    return SITE_RESET_RECOVERY_LOG_LOCAL_PATH


def _ns_to_vn_str(ts_ns) -> str:
    if not ts_ns:
        return "-"
    try:
        return datetime.fromtimestamp(int(ts_ns) / 1e9, tz=VN_TZ).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(ts_ns)


def _parse_recovery_date_range_ns(from_date_str: str, to_date_str: str):
    now_vn = datetime.now(VN_TZ)
    try:
        if from_date_str:
            start_dt = datetime.strptime(from_date_str[:10], "%Y-%m-%d").replace(tzinfo=VN_TZ)
        else:
            start_dt = (now_vn - timedelta(days=30)).replace(hour=0, minute=0, second=0, microsecond=0)
    except Exception:
        start_dt = (now_vn - timedelta(days=30)).replace(hour=0, minute=0, second=0, microsecond=0)

    try:
        if to_date_str:
            end_dt = datetime.strptime(to_date_str[:10], "%Y-%m-%d").replace(
                hour=23, minute=59, second=59, microsecond=999999, tzinfo=VN_TZ
            )
        else:
            end_dt = now_vn.replace(hour=23, minute=59, second=59, microsecond=999999)
    except Exception:
        end_dt = now_vn.replace(hour=23, minute=59, second=59, microsecond=999999)

    if end_dt < start_dt:
        start_dt, end_dt = end_dt.replace(hour=0, minute=0, second=0, microsecond=0), start_dt.replace(
            hour=23, minute=59, second=59, microsecond=999999
        )

    return int(start_dt.timestamp() * 1e9), int(end_dt.timestamp() * 1e9) + 999


def _read_recovery_log_records() -> list:
    records = []
    seen_ids = set()
    for p in (SITE_RESET_RECOVERY_LOG_NET_PATH, SITE_RESET_RECOVERY_LOG_LOCAL_PATH):
        try:
            if not os.path.exists(p):
                continue
            with open(p, "r", encoding="utf-8") as f:
                for line in f:
                    s = line.strip()
                    if not s:
                        continue
                    try:
                        obj = json.loads(s)
                        rid = obj.get("recovery_id")
                        if rid and rid not in seen_ids:
                            seen_ids.add(rid)
                            records.append(obj)
                    except Exception:
                        continue
        except Exception:
            continue
    records.sort(key=lambda r: r.get("created_at_ns", 0), reverse=True)
    return records


def _append_recovery_log_record(record: dict):
    path = _get_site_reset_recovery_log_path()
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _mark_recovery_rolled_back(recovery_id: str, rollback_info: dict):
    for p in (SITE_RESET_RECOVERY_LOG_NET_PATH, SITE_RESET_RECOVERY_LOG_LOCAL_PATH):
        try:
            if not os.path.exists(p):
                continue
            with open(p, "r", encoding="utf-8") as f:
                lines = f.readlines()
            changed = False
            new_lines = []
            for line in lines:
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                    if obj.get("recovery_id") == recovery_id:
                        obj["rolled_back"] = True
                        obj["rollback_at"] = rollback_info.get("rollback_at")
                        obj["rollback_by"] = rollback_info.get("rollback_by")
                        changed = True
                    new_lines.append(json.dumps(obj, ensure_ascii=False) + "\n")
                except Exception:
                    new_lines.append(line if line.endswith("\n") else line + "\n")
            if changed:
                with open(p, "w", encoding="utf-8") as f:
                    f.writelines(new_lines)
        except Exception:
            continue


def _get_recovered_reset_keys(active_env: str):
    env_upper = (active_env or 'KV2').strip().upper()
    exact_keys = set()
    fallback_keys = set()
    for rec in _read_recovery_log_records():
        if rec.get('rolled_back'):
            continue
        if (rec.get('env') or 'KV2').strip().upper() != env_upper:
            continue
        for entry in (rec.get('entries') or []):
            oid = str(entry.get('oid') or '').strip().lower()
            reset_ts = str(entry.get('reset_ts') or '').strip()
            if not oid or not reset_ts:
                continue
            st = str(entry.get('station') or '').strip()
            sname = str(entry.get('site_name') or '').strip()
            if st and sname:
                exact_keys.add((oid, reset_ts, st, sname))
            else:
                fallback_keys.add((oid, reset_ts))
    return exact_keys, fallback_keys


@app.route('/api/site-reset-recovery/scan', methods=['POST'])
@login_required
def api_site_reset_recovery_scan():
    data = request.get_json(silent=True) or {}
    from_date = (data.get('from_date') or '').strip()
    to_date = (data.get('to_date') or '').strip()
    station_filter = (data.get('station') or '').strip()

    start_ns, end_ns = _parse_recovery_date_range_ns(from_date, to_date)
    active_env = (get_current_db_env() or 'KV2').strip().upper()

    station_clause = "AND s.station = %s" if station_filter else ""
    scan_sql = f"""
        WITH affected_sites AS (
            SELECT
                s.station,
                s.name AS site_name,
                s.index AS site_index,
                sc.updated_at AS reset_ts,
                prev.updated_at AS prev_ts,
                COALESCE(NULLIF(TRIM(prev.updated_by), ''), '-') AS prev_by,
                prev.content AS prev_content
            FROM kvmes.site s
            JOIN kvmes.site_contents sc
              ON sc.station = s.station
             AND sc.name = s.name
             AND sc.index = s.index
             AND sc.updated_at BETWEEN %s AND %s
            CROSS JOIN LATERAL (
                SELECT prev_sc.updated_at, prev_sc.updated_by, prev_sc.content
                FROM kvmes.site_contents prev_sc
                WHERE prev_sc.station = s.station
                  AND prev_sc.name = s.name
                  AND prev_sc.index = s.index
                  AND prev_sc.updated_at < sc.updated_at
                ORDER BY prev_sc.updated_at DESC
                LIMIT 1
            ) prev
            WHERE (s.attributes->>'type')::int = 1
              AND COALESCE(sc.updated_by, '') = ''
              AND sc.content = '{{"container": []}}'::jsonb
              {station_clause}
              AND jsonb_typeof(prev.content->'container') = 'array'
              AND jsonb_array_length(prev.content->'container') > 0
        ),
        extracted AS (
            SELECT
                a.station,
                a.site_name,
                a.site_index,
                a.reset_ts,
                a.prev_ts,
                a.prev_by,
                NULLIF(TRIM(item->'material'->>'resource_id'), '') AS resource_id,
                MAX(COALESCE(NULLIF(TRIM(item->'material'->'material'->>'id'), ''), '')) AS container_product_id,
                MAX(COALESCE(NULLIF(TRIM(item->'material'->>'product_type'), ''), '')) AS container_product_type,
                COALESCE(SUM(COALESCE(NULLIF(TRIM(item->'material'->>'quantity'), '')::numeric, 0)), 0) AS wiped_qty,
                COUNT(*) AS container_item_count
            FROM affected_sites a
            CROSS JOIN LATERAL jsonb_array_elements(a.prev_content->'container') item
            WHERE NULLIF(TRIM(item->'material'->>'resource_id'), '') IS NOT NULL
            GROUP BY a.station, a.site_name, a.site_index, a.reset_ts, a.prev_ts, a.prev_by,
                     NULLIF(TRIM(item->'material'->>'resource_id'), '')
        )
        SELECT
            e.station,
            e.site_name,
            e.site_index,
            e.reset_ts,
            e.prev_ts,
            e.prev_by,
            e.resource_id,
            e.container_product_id,
            e.container_product_type,
            e.wiped_qty,
            e.container_item_count,
            mr.oid::text AS mr_oid,
            mr.product_id AS mr_product_id,
            mr.product_type AS mr_product_type,
            mr.quantity AS mr_quantity,
            mr.initial_quantity AS mr_initial_quantity,
            mr.status AS mr_status,
            mr.updated_at AS mr_updated_at,
            mr.updated_by AS mr_updated_by,
            mr.feed_records_id AS mr_feed_records_id
        FROM extracted e
        JOIN kvmes.material_resource mr ON mr.id = e.resource_id
        WHERE mr.quantity = 0
          AND e.wiped_qty > 0
        ORDER BY e.reset_ts DESC, e.station ASC, e.site_name ASC, e.resource_id ASC;
    """

    active_sites_sql = """
        SELECT DISTINCT
            m->>'resource_id' AS resource_id,
            sv.station,
            sv.name AS site_name
        FROM kvmes.site_view sv
        CROSS JOIN LATERAL jsonb_each(sv.content) AS top(key, val)
        CROSS JOIN LATERAL jsonb_path_query(top.val, '$.** ? (@.resource_id != null)') AS m
        WHERE sv.content IS NOT NULL
          AND sv.content != '{"container": []}'::jsonb
          AND sv.content != '{"slot": {}}'::jsonb
          AND strpos(sv.content::text, 'resource_id') > 0;
    """

    params = [start_ns, end_ns]
    if station_filter:
        params.append(station_filter)

    try:
        recovered_exact, recovered_fallback = _get_recovered_reset_keys(active_env)
        with get_pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(scan_sql, tuple(params))
                raw_rows = cur.fetchall()
                if recovered_exact or recovered_fallback:
                    raw_rows = [
                        row for row in raw_rows
                        if (str(row[11]).strip().lower(), str(int(row[3])), str(row[0]).strip(), str(row[1]).strip()) not in recovered_exact
                        and (str(row[11]).strip().lower(), str(int(row[3]))) not in recovered_fallback
                    ]

                cur.execute(active_sites_sql)
                active_rows = cur.fetchall()

                active_map = {}
                for r_id, st, sname in active_rows:
                    if r_id:
                        active_map.setdefault(r_id, []).append(f"{st} ({sname})")

                feed_id_set = {fid for row in raw_rows if row[19] for fid in row[19] if fid}
                feed_time_ns_map = {}
                if feed_id_set:
                    cur.execute(
                        "SELECT id, (EXTRACT(EPOCH FROM time) * 1000000000)::bigint FROM kvmes.feed_record WHERE id = ANY(%s);",
                        (list(feed_id_set),)
                    )
                    for fid, fts in cur.fetchall():
                        feed_time_ns_map[fid] = int(fts or 0)

        barcode_site_counts = {}
        for row in raw_rows:
            rid = row[6]
            barcode_site_counts[rid] = barcode_site_counts.get(rid, 0) + 1

        stations_set = set()
        columns = [
            'barcode',
            'qty',
            'qty_in_site',
            'recovery_qty',
            'initial_qty',
            'station',
            'site',
            'error_time (UTC+7)',
            'status',
        ]
        result = []
        meta = []

        for row in raw_rows:
            (
                st, sname, sidx, reset_ts, prev_ts, prev_by,
                rid, c_prod_id, c_prod_type, wiped_qty_raw, item_count,
                mr_oid, mr_prod_id, mr_prod_type, mr_qty_raw, mr_init_raw,
                mr_status, mr_updated_at, mr_updated_by, mr_feed_ids
            ) = row

            stations_set.add(st)
            wiped_qty = round(float(wiped_qty_raw or 0), 6)
            mr_qty = 0.0
            initial_qty = round(float(mr_init_raw), 6) if mr_init_raw is not None else None
            reset_ts_int = int(reset_ts)
            mr_upd_int = int(mr_updated_at) if mr_updated_at is not None else 0
            proposed_qty = wiped_qty

            flags = []
            flag_details = []
            if rid in active_map:
                flags.append('in_other_site')
                flag_details.append(f"Đang gắn tại: {', '.join(active_map[rid][:2])}")
            if barcode_site_counts.get(rid, 0) > 1:
                flags.append('dup_across_sites')
                flag_details.append(f"Xuất hiện ở {barcode_site_counts[rid]} site bị reset")
            if mr_upd_int > reset_ts_int:
                flags.append('mr_updated_after')
                flag_details.append(f"MR cập nhật sau reset ({_ns_to_vn_str(mr_upd_int)})")
            if mr_feed_ids:
                max_feed_ns = max((feed_time_ns_map.get(fid, 0) for fid in mr_feed_ids), default=0)
                if max_feed_ns > reset_ts_int:
                    flags.append('fed_after_reset')
                    flag_details.append(f"Có feed sau reset ({_ns_to_vn_str(max_feed_ns)})")
            if initial_qty is not None and initial_qty > 0 and proposed_qty > initial_qty + 1e-6:
                flags.append('exceeds_initial')
                flag_details.append(f"Sau khôi phục ({proposed_qty:g}) > initial ({initial_qty:g})")

            risk_level = 'WARN' if flags else 'SAFE'
            status_text = 'Warning' if flags else 'OK'

            result.append([
                rid,
                mr_qty,
                wiped_qty,
                proposed_qty,
                initial_qty,
                st,
                sname,
                _ns_to_vn_str(reset_ts_int),
                status_text,
            ])
            meta.append({
                'oid': mr_oid,
                'reset_ts': str(reset_ts_int),
                'site_index': int(sidx or 0),
                'item_count': int(item_count or 1),
                'risk_level': risk_level,
                'flag_summary': ' | '.join(flag_details) if flag_details else 'OK',
            })

        return jsonify({
            'success': True,
            'env': active_env,
            'columns': columns,
            'result': result,
            'meta': meta,
            'stations': sorted(stations_set),
        })
    except Exception as e:
        app.logger.error(f"Lỗi API /api/site-reset-recovery/scan: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Lỗi truy vấn dữ liệu: {str(e)}'}), 500


@app.route('/api/site-reset-recovery/restore', methods=['POST'])
@login_required
def api_site_reset_recovery_restore():
    data = request.get_json(silent=True) or {}
    items = data.get('items') or []
    note = (data.get('note') or '').strip()

    if not isinstance(items, list) or len(items) == 0:
        return jsonify({'success': False, 'message': 'Chưa chọn dòng nào để khôi phục'}), 400
    if len(items) > 5000:
        return jsonify({'success': False, 'message': 'Tối đa 5000 dòng mỗi đợt khôi phục'}), 400

    active_env = (get_current_db_env() or 'KV2').strip().upper()
    operator_user = session.get('user_id') or DEFAULT_MES_USER or 'kdmes_recovery'
    operator_ip = get_client_ip() or '127.0.0.1'
    actor_tag = f"kdmes_recovery:{operator_user}"
    now_ns = time.time_ns()
    now_vn = datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")
    recovery_id = f"REC_{datetime.now(VN_TZ).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"

    try:
        log_entries = []
        seen_oids = set()
        validated = []
        for it in items:
            oid = str(it.get('oid') or '').strip()
            barcode = str(it.get('barcode') or '').strip()
            if not oid or not barcode:
                return jsonify({'success': False, 'message': f'Thiếu OID/Barcode cho dòng {barcode or "?"}'}), 400
            if oid in seen_oids:
                return jsonify({
                    'success': False,
                    'message': f'Barcode {barcode} đang được chọn lặp >1 lần trong cùng đợt khôi phục. Vui lòng giữ 1 dòng duy nhất hoặc chỉnh tay số lượng.'
                }), 400
            seen_oids.add(oid)
            try:
                expected_qty = float(it.get('expected_qty'))
                new_qty = float(it.get('new_qty'))
            except (TypeError, ValueError):
                return jsonify({'success': False, 'message': f'Số lượng không hợp lệ cho {barcode}'}), 400
            if new_qty < 0 or new_qty > 1e9:
                return jsonify({'success': False, 'message': f'Số lượng sau khôi phục không hợp lệ cho {barcode}: {new_qty}'}), 400
            validated.append({
                'oid': oid,
                'barcode': barcode,
                'expected_qty': expected_qty,
                'new_qty': round(new_qty, 6),
                'station': it.get('station', ''),
                'site_name': it.get('site_name', ''),
                'reset_ts': str(it.get('reset_ts') or ''),
            })

        with get_pg_connection() as conn:
            with conn.cursor() as cur:
                oid_list = [v['oid'] for v in validated]
                cur.execute(
                    "SELECT oid::text, id, quantity, updated_at, updated_by FROM kvmes.material_resource WHERE oid = ANY(%s::uuid[]) FOR UPDATE;",
                    (oid_list,)
                )
                locked_map = {
                    r[0]: {
                        'id': r[1],
                        'quantity': float(r[2]) if r[2] is not None else 0.0,
                        'updated_at': int(r[3] or 0),
                        'updated_by': r[4] or ''
                    }
                    for r in cur.fetchall()
                }

                conflicts = []
                for v in validated:
                    db_row = locked_map.get(v['oid'])
                    if not db_row:
                        conflicts.append(f"{v['barcode']}: không tìm thấy trong material_resource")
                    elif abs(db_row['quantity'] - v['expected_qty']) > 1e-4:
                        conflicts.append(
                            f"{v['barcode']}: MR quantity đã thay đổi ({db_row['quantity']:g} != {v['expected_qty']:g})"
                        )
                if conflicts:
                    conn.rollback()
                    return jsonify({
                        'success': False,
                        'message': 'Phát hiện dữ liệu đã thay đổi trước khi xác nhận, vui lòng Scan lại:\n- ' + '\n- '.join(conflicts[:10])
                    }), 409

                for idx, v in enumerate(validated):
                    db_row = locked_map[v['oid']]
                    item_ns = now_ns + idx
                    cur.execute(
                        """
                        UPDATE kvmes.material_resource
                        SET quantity = %s,
                            updated_at = %s,
                            updated_by = %s
                        WHERE oid = %s::uuid;
                        """,
                        (v['new_qty'], item_ns, actor_tag, v['oid'])
                    )
                    log_entries.append({
                        'oid': v['oid'],
                        'barcode': v['barcode'],
                        'station': v['station'],
                        'site_name': v['site_name'],
                        'reset_ts': v['reset_ts'],
                        'before_qty': db_row['quantity'],
                        'after_qty': v['new_qty'],
                        'before_updated_at': db_row['updated_at'],
                        'before_updated_by': db_row['updated_by'],
                        'after_updated_at': item_ns,
                        'after_updated_by': actor_tag,
                    })

            conn.commit()

        record = {
            'recovery_id': recovery_id,
            'created_at_ns': now_ns,
            'timestamp_vn': now_vn,
            'env': active_env,
            'operator_user': operator_user,
            'operator_ip': operator_ip,
            'mode': 'quantity',
            'note': note or f"Hoàn trả quantity cho {len(log_entries)} barcode",
            'count': len(log_entries),
            'barcodes': [e['barcode'] for e in log_entries],
            'rolled_back': False,
            'entries': log_entries,
        }
        _append_recovery_log_record(record)

        return jsonify({
            'success': True,
            'recovery_id': recovery_id,
            'count': len(log_entries),
            'message': f"Đã khôi phục thành công quantity cho {len(log_entries)} barcode."
        })
    except Exception as e:
        app.logger.error(f"Lỗi API /api/site-reset-recovery/restore: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Lỗi khi khôi phục dữ liệu: {str(e)}'}), 500


@app.route('/api/site-reset-recovery/history', methods=['GET'])
@login_required
def api_site_reset_recovery_history():
    try:
        active_env = (get_current_db_env() or 'KV2').strip().upper()
        all_recs = _read_recovery_log_records()
        env_recs = [r for r in all_recs if (r.get('env') or 'KV2').upper() == active_env]
        return jsonify({
            'success': True,
            'env': active_env,
            'records': env_recs[:200]
        })
    except Exception as e:
        app.logger.error(f"Lỗi API /api/site-reset-recovery/history: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Lỗi tải lịch sử khôi phục: {str(e)}'}), 500


@app.route('/api/site-reset-recovery/rollback', methods=['POST'])
@login_required
def api_site_reset_recovery_rollback():
    data = request.get_json(silent=True) or {}
    recovery_id = (data.get('recovery_id') or '').strip()
    if not recovery_id:
        return jsonify({'success': False, 'message': 'Thiếu recovery_id'}), 400

    records = _read_recovery_log_records()
    target = next((r for r in records if r.get('recovery_id') == recovery_id), None)
    if not target:
        return jsonify({'success': False, 'message': f'Không tìm thấy bản ghi {recovery_id}'}), 404
    if target.get('rolled_back'):
        return jsonify({'success': False, 'message': f'Đợt {recovery_id} đã được hoàn tác trước đó'}), 409

    active_env = (get_current_db_env() or 'KV2').strip().upper()
    if (target.get('env') or 'KV2').upper() != active_env:
        return jsonify({
            'success': False,
            'message': f"Đợt này thuộc môi trường {target.get('env')}, hiện đang kết nối {active_env}"
        }), 409

    entries = target.get('entries') or []
    operator_user = session.get('user_id') or DEFAULT_MES_USER or 'kdmes_recovery'
    now_vn = datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")

    try:
        with get_pg_connection() as conn:
            with conn.cursor() as cur:
                oids = [e['oid'] for e in entries if e.get('oid')]
                cur.execute(
                    "SELECT oid::text, quantity FROM kvmes.material_resource WHERE oid = ANY(%s::uuid[]) FOR UPDATE;",
                    (oids,)
                )
                curr_map = {r[0]: float(r[1]) if r[1] is not None else 0.0 for r in cur.fetchall()}
                conflicts = []
                for e in entries:
                    curr_q = curr_map.get(e['oid'])
                    if curr_q is None:
                        conflicts.append(f"{e.get('barcode')}: không còn tồn tại")
                    elif abs(curr_q - float(e['after_qty'])) > 1e-4:
                        conflicts.append(f"{e.get('barcode')}: quantity hiện tại ({curr_q:g}) khác ({float(e['after_qty']):g})")
                if conflicts:
                    conn.rollback()
                    return jsonify({
                        'success': False,
                        'message': 'Không thể hoàn tác vì dữ liệu đã thay đổi:\n- ' + '\n- '.join(conflicts[:10])
                    }), 409

                for e in entries:
                    cur.execute(
                        """
                        UPDATE kvmes.material_resource
                        SET quantity = %s,
                            updated_at = %s,
                            updated_by = %s
                        WHERE oid = %s::uuid;
                        """,
                        (e['before_qty'], e['before_updated_at'], e['before_updated_by'], e['oid'])
                    )
            conn.commit()

        _mark_recovery_rolled_back(recovery_id, {'rollback_at': now_vn, 'rollback_by': operator_user})
        return jsonify({
            'success': True,
            'recovery_id': recovery_id,
            'message': f'Đã hoàn tác thành công đợt {recovery_id} ({len(entries)} mục).'
        })
    except Exception as e:
        app.logger.error(f"Lỗi API /api/site-reset-recovery/rollback: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Lỗi khi hoàn tác: {str(e)}'}), 500


@app.errorhandler(404)
def page_not_found(e):
    if request.path.endswith('.map'):
        return ('', 204)
    if request.path.startswith('/api/'):
        return jsonify({'error': True, 'message': 'API endpoint not found'}), 404
    return render_template('404.html'), 404
   
if __name__ == '__main__':
    import os
    port = int(os.environ.get('PORT', 5000))
    app.run(debug=True, host='0.0.0.0', port=port)
