import os
import re
import pg8000
import pg8000.exceptions
try:
    import pyodbc
except ImportError:
    pyodbc = None
import queue
import threading
import time
from contextlib import contextmanager

KDMES_APP_PORT = re.sub(r'\D', '', os.environ.get('KDMES_APP_PORT', '8386')) or '8386'

class DatabaseError(Exception):
    """Lỗi cơ sở dữ liệu chung."""
    pass

class DatabaseConnectionError(DatabaseError):
    """Lỗi khi kết nối hoặc mất kết nối tới cơ sở dữ liệu."""
    pass

class DatabaseQueryError(DatabaseError):
    """Lỗi khi thực thi câu lệnh SQL."""
    pass

class PooledConnection:
    """Wrapper cho pg8000 connection để tự động trả connection về pool khi close() hoặc exit context."""
    def __init__(self, raw_conn, pool):
        self._raw_conn = raw_conn
        self._pool = pool
        self._closed = False

    def __getattr__(self, name):
        return getattr(self._raw_conn, name)

    def close(self):
        if not self._closed:
            self._closed = True
            self._pool.release_connection(self._raw_conn, discard=False)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        discard = exc_type is not None
        if not self._closed:
            self._closed = True
            self._pool.release_connection(self._raw_conn, discard=discard)

class PgConnectionPool:
    def __init__(self, host, port, user, password, database, max_connections=15, timeout=10.0, max_idle_time=300):
        self.host = host
        self.port = port
        self.user = user
        self.password = password
        self.database = database
        self.max_connections = max_connections
        self.timeout = timeout
        self.max_idle_time = max_idle_time
        
        self._pool = queue.LifoQueue(maxsize=max_connections)
        self._lock = threading.Lock()
        self._created_count = 0

    def _create_raw_connection(self):
        try:
            conn = pg8000.connect(
                user=self.user,
                password=self.password,
                database=self.database,
                host=self.host,
                port=self.port,
                timeout=None
            )
            # Tắt JIT compiler ở mức session kết nối để tối ưu latency cho các câu lệnh OLTP ngắn
            cur = conn.cursor()
            cur.execute("SET jit = off;")
            cur.execute(f"SET application_name = 'KDMESTOOL:{KDMES_APP_PORT}';")
            cur.close()
            conn.commit()
            return conn
        except Exception as e:
            raise DatabaseConnectionError(f"Không thể kết nối đến PostgreSQL {self.host}:{self.port}/{self.database}: {e}")

    def _is_conn_alive(self, conn):
        try:
            cur = conn.cursor()
            cur.execute("SELECT 1;")
            cur.fetchall()
            cur.close()
            return True
        except Exception:
            return False

    def get_connection(self, timeout=None):
        wait_timeout = timeout if timeout is not None else self.timeout
        start_time = time.time()
        
        while True:
            # 1. Thử lấy kết nối đang nhàn rỗi trong pool
            try:
                raw_conn, last_used = self._pool.get_nowait()
                now = time.time()
                if (now - last_used) > self.max_idle_time or ((now - last_used) > 30 and not self._is_conn_alive(raw_conn)):
                    try:
                        raw_conn.close()
                    except Exception:
                        pass
                    with self._lock:
                        self._created_count = max(0, self._created_count - 1)
                    continue
                return PooledConnection(raw_conn, self)
            except queue.Empty:
                pass

            # 2. Kiểm tra nếu pool chưa chạm trần max_connections thì tạo kết nối mới
            with self._lock:
                if self._created_count < self.max_connections:
                    self._created_count += 1
                    create_new = True
                else:
                    create_new = False

            if create_new:
                try:
                    raw_conn = self._create_raw_connection()
                    return PooledConnection(raw_conn, self)
                except Exception:
                    with self._lock:
                        self._created_count = max(0, self._created_count - 1)
                    raise

            # 3. Nếu pool đầy, chờ kết nối được giải phóng
            remaining = wait_timeout - (time.time() - start_time)
            if remaining <= 0:
                raise DatabaseConnectionError(f"Connection pool cạn kiệt (đạt giới hạn {self.max_connections} connections tới {self.host})")
            
            try:
                raw_conn, last_used = self._pool.get(timeout=min(remaining, 1.0))
                now = time.time()
                if (now - last_used) > self.max_idle_time or ((now - last_used) > 30 and not self._is_conn_alive(raw_conn)):
                    try:
                        raw_conn.close()
                    except Exception:
                        pass
                    with self._lock:
                        self._created_count = max(0, self._created_count - 1)
                    continue
                return PooledConnection(raw_conn, self)
            except queue.Empty:
                continue

    def release_connection(self, raw_conn, discard=False):
        if raw_conn is None:
            return
        if discard:
            try:
                raw_conn.close()
            except Exception:
                pass
            with self._lock:
                self._created_count = max(0, self._created_count - 1)
            return

        try:
            raw_conn.rollback()
            self._pool.put_nowait((raw_conn, time.time()))
        except Exception:
            try:
                raw_conn.close()
            except Exception:
                pass
            with self._lock:
                self._created_count = max(0, self._created_count - 1)

    @contextmanager
    def connection(self):
        conn = self.get_connection()
        try:
            yield conn
        finally:
            conn.close()

# Khởi tạo singleton connection pools
prod_pool = PgConnectionPool(
    host="198.1.10.85",
    port=5432,
    user="postgres",
    password="kenda",
    database="kverp",
    max_connections=15
)

dev_pool = PgConnectionPool(
    host="198.1.10.3",
    port=5432,
    user="postgres",
    password="kenda",
    database="kverp_dev",
    max_connections=10
)

# KV1 PostgreSQL connection pool (198.1.1.92)
kv1_pool = PgConnectionPool(
    host="198.1.1.92",
    port=5432,
    user="postgres",
    password="kenda",
    database="kverp",
    max_connections=10
)

def get_current_db_env():
    """
    Xác định môi trường DB hiện tại ('KV1', 'KV2', 'DEV'). Mặc định: 'KV2'.
    Kiểm tra theo thứ tự ưu tiên:
    1. Header: 'X-DB-Env' hoặc 'X-Plant'
    2. JSON payload: 'db_env', 'env', 'plant', 'branch'
    3. Query args: 'db_env', 'plant', 'env'
    4. Session: session.get('db_env')
    5. Cookie: request.cookies.get('kdmes_db_env')
    """
    try:
        from flask import has_request_context, request, session
        if not has_request_context():
            return 'KV2'
        
        # 1. Header
        header_env = request.headers.get('X-DB-Env') or request.headers.get('X-Plant')
        if header_env:
            val = header_env.strip().upper()
            if val in ('KV1', 'KV2', 'DEV'):
                return val
                
        # 2. JSON payload
        try:
            data = request.get_json(silent=True)
            if isinstance(data, dict):
                body_env = data.get('db_env') or data.get('env') or data.get('plant') or data.get('branch')
                if body_env:
                    val = str(body_env).strip().upper()
                    if val in ('KV1', 'KV2', 'DEV'):
                        return val
        except Exception:
            pass
            
        # 3. Query args
        query_env = request.args.get('db_env') or request.args.get('plant') or request.args.get('env')
        if query_env:
            val = query_env.strip().upper()
            if val in ('KV1', 'KV2', 'DEV'):
                return val
                
        # 3.5. Referer inspection for iframe embeddings from portal 8011
        referer = request.referrer or request.headers.get('Referer') or ''
        if '198.1.1.106' in referer:
            return 'KV1'
        elif '198.1.9.245:8011' in referer:
            return 'KV2'

        # 4. Cookie (Client browser authoritative)
        cookie_env = request.cookies.get('kdmes_db_env')
        if cookie_env:
            val = cookie_env.strip().upper()
            if val in ('KV1', 'KV2', 'DEV'):
                return val

        # 5. Session
        sess_env = session.get('db_env')
        if sess_env:
            val = str(sess_env).strip().upper()
            if val in ('KV1', 'KV2', 'DEV'):
                return val
    except Exception:
        pass

    return 'KV2'

def get_pg_prod_connection():
    """Context manager lấy kết nối Production KV2 (198.1.10.85) trực tiếp."""
    return prod_pool.connection()

def get_pg_dev_connection():
    """Context manager lấy kết nối Dev (198.1.10.3) từ connection pool."""
    return dev_pool.connection()

def get_pg_kv1_connection():
    """Context manager lấy kết nối KV1 (198.1.1.92) từ connection pool."""
    return kv1_pool.connection()

def get_pg_connection():
    """
    Context manager lấy kết nối PostgreSQL theo môi trường active (KV1 / KV2 / DEV).
    - KV1 tương ứng với get_pg_kv1_connection (198.1.1.92:5432)
    - KV2 tương ứng với get_pg_prod_connection (198.1.10.85:5432)
    - DEV tương ứng với get_pg_dev_connection (198.1.10.3:5432)
    Mặc định: KV2.
    """
    env = get_current_db_env()
    if env == 'KV1':
        return kv1_pool.connection()
    elif env == 'DEV':
        return dev_pool.connection()
    else:
        return prod_pool.connection()

# ==============================================================================
# SQL Server ERP Configuration & Connection (198.1.10.33)
# ==============================================================================
ERP_MSSQL_HOST = "198.1.10.33"
ERP_MSSQL_DB = "erp"
ERP_MSSQL_USER = "kendakv2"
ERP_MSSQL_PWD = "kenda123"

KV1_LOG_MSSQL_HOST = "198.1.1.106"
KV1_LOG_MSSQL_DB = "Log_InLaiTem_MESKD"
KV1_LOG_MSSQL_USER = "kenda"
KV1_LOG_MSSQL_PWD = "kenda123"

def _create_mssql_connection(
    host=ERP_MSSQL_HOST,
    database=ERP_MSSQL_DB,
    user=ERP_MSSQL_USER,
    password=ERP_MSSQL_PWD,
    timeout=8,
):
    """
    Tạo kết nối tới SQL Server:
    1. Thử qua pyodbc với các driver tương thích.
    2. Thử qua adodbapi (SQLOLEDB / MSOLEDBSQL) nếu pyodbc không khả dụng hoặc lỗi.
    """
    last_err = None

    # 1. Thử qua pyodbc nếu đã cài đặt
    if pyodbc is not None:
        drivers = pyodbc.drivers() if hasattr(pyodbc, 'drivers') else []
        conn_strs = []
        if 'ODBC Driver 18 for SQL Server' in drivers:
            conn_strs.append(f"DRIVER={{ODBC Driver 18 for SQL Server}};SERVER={host};DATABASE={database};UID={user};PWD={password};Encrypt=Mandatory;TrustServerCertificate=yes;")
        if 'ODBC Driver 17 for SQL Server' in drivers:
            conn_strs.append(f"DRIVER={{ODBC Driver 17 for SQL Server}};SERVER={host};DATABASE={database};UID={user};PWD={password};Encrypt=yes;TrustServerCertificate=yes;")
        for d_ver in ('ODBC Driver 13 for SQL Server', 'ODBC Driver 11 for SQL Server'):
            if d_ver in drivers:
                conn_strs.append(f"DRIVER={{{d_ver}}};SERVER={host};DATABASE={database};UID={user};PWD={password};Encrypt=yes;TrustServerCertificate=yes;")
        for ncl in ('SQL Server Native Client 11.0', 'SQL Server Native Client 10.0'):
            if ncl in drivers:
                conn_strs.append(f"DRIVER={{{ncl}}};SERVER={host};DATABASE={database};UID={user};PWD={password};")
        if 'SQL Server' in drivers or not conn_strs:
            conn_strs.append(f"DRIVER={{SQL Server}};SERVER={host};DATABASE={database};UID={user};PWD={password};")
            conn_strs.append(f"DRIVER={{ODBC Driver 18 for SQL Server}};SERVER={host};DATABASE={database};UID={user};PWD={password};Encrypt=Mandatory;TrustServerCertificate=yes;")

        for c_str in conn_strs:
            try:
                return pyodbc.connect(c_str, timeout=timeout)
            except Exception as e:
                last_err = e
                continue

    # 2. Thử qua adodbapi nếu có sẵn (Windows OLE DB)
    try:
        import importlib
        adodbapi = importlib.import_module("adodbapi")
        providers = [
            f"Provider=SQLOLEDB;Data Source={host};Initial Catalog={database};User ID={user};Password={password};",
            f"Provider=MSOLEDBSQL;Data Source={host};Initial Catalog={database};User ID={user};Password={password};Trust Server Certificate=True;",
            f"Provider=MSDASQL;Driver={{SQL Server}};Server={host};Database={database};Uid={user};Pwd={password};"
        ]
        for p_str in providers:
            try:
                return adodbapi.connect(p_str, timeout=timeout)
            except Exception as e:
                last_err = e
                continue
    except ImportError:
        pass

    raise DatabaseConnectionError(f"Không thể kết nối đến SQL Server ({host}/{database}): {last_err}")

@contextmanager
def get_erp_mssql_connection(timeout=8):
    """
    Context manager kết nối tới SQL Server ERP (198.1.10.33/erp).
    Tự động thử các driver tương thích trên hệ điều hành và giải phóng kết nối sau khi hoàn tất.
    """
    conn = _create_mssql_connection(timeout=timeout)
    try:
        yield conn
    finally:
        try:
            conn.close()
        except Exception:
            pass

@contextmanager
def get_kv1_log_mssql_connection(timeout=8):
    """Context manager kết nối tới SQL Server Log In Lại Tem KV1 (198.1.1.106/Log_InLaiTem_MESKD)."""
    conn = _create_mssql_connection(
        host=KV1_LOG_MSSQL_HOST,
        database=KV1_LOG_MSSQL_DB,
        user=KV1_LOG_MSSQL_USER,
        password=KV1_LOG_MSSQL_PWD,
        timeout=timeout,
    )
    try:
        yield conn
    finally:
        try:
            conn.close()
        except Exception:
            pass

# Aliases
get_mssql_connection = get_erp_mssql_connection
connect_erp_mssql = get_erp_mssql_connection