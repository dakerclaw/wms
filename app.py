"""WMS 物料管理系统 - Flask 后端。

时间统一使用北京时间(UTC+8)：created_at 显式写入，避免依赖服务器本地时区。
"""
from flask import Flask, request, jsonify, session, send_from_directory, g, render_template
from flask_cors import CORS
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from functools import wraps
from urllib.parse import urlparse
import sqlite3
import os
import re
import hashlib
import datetime
import secrets
import csv
import io
import glob
import math
import time
import logging
import contextlib

# ===================== 常量与基础工具 =====================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BACKUP_DIR = os.environ.get('WMS_BACKUP_DIR') or os.path.join(BASE_DIR, 'backup')
DB_PATH = os.environ.get('WMS_DB_PATH') or os.path.join(BASE_DIR, 'wms.db')
BJ_TZ = datetime.timezone(datetime.timedelta(hours=8))
BACKUP_KEEP_DAYS = 7                       # 备份文件最长保留 7 天，到期自动清理
QUERY_MAX_ROWS = 5000                      # 列表查询单次最多返回行数（前端会提示截断）
MAX_ITEMS_PER_ORDER = 500                  # 单次入库/出库/校验条目上限
MAX_IMPORT_USERS_BYTES = 1024 * 1024       # 导入账号 CSV 大小上限 1MB
MAX_IMPORT_USERS_ROWS = 200                # 导入账号 CSV 行数上限（逐行 scrypt 哈希，避免长时间占用 worker）
PWD_MIN_LEN = 6                            # 密码最短长度
MAX_AUDIT_DETAIL = 4000                    # 审计详情最大长度（超出截断，避免日志膨胀）
QUERY_HARD_MAX = 20000                     # 查询 limit 参数允许的最大值
TRUST_PROXY = os.environ.get('WMS_TRUST_PROXY') == '1'


def now_bj():
    return datetime.datetime.now(BJ_TZ)


def now_bj_str():
    """统一的时间字符串，用于 created_at 与前端比较。"""
    return now_bj().strftime('%Y-%m-%d %H:%M:%S')


def _get_secret_key():
    """优先环境变量；否则持久化一个随机 key 到文件，保证多 worker 共享。

    绝不硬编码默认值：Flask session 是客户端签名 cookie，弱 key = 可伪造管理员。
    """
    env = os.environ.get('WMS_SECRET_KEY')
    if env:
        return env
    path = os.path.join(BASE_DIR, '.secret_key')
    if not os.path.exists(path):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                f.write(secrets.token_hex(32))
        except FileExistsError:
            pass  # 另一个 worker 已创建，下面直接读取
    with open(path, 'r', encoding='utf-8') as f:
        key = f.read().strip()
    if not key:
        key = secrets.token_hex(32)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(key)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return key


@contextlib.contextmanager
def _process_lock():
    """跨进程互斥：init_db 的建表/迁移只能有一个 worker 执行。

    POSIX 用 fcntl.flock，Windows 用 msvcrt.locking（本机开发用）。
    """
    os.makedirs(BACKUP_DIR, exist_ok=True)
    path = os.path.join(BACKUP_DIR, '.init.lock')
    fh = open(path, 'a+')
    try:
        try:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
        except ImportError:
            import msvcrt
            # Windows 的 locking 要求文件至少 1 字节
            fh.write('\0')
            fh.flush()
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    finally:
        fh.close()


# ---------- 密码：新哈希 + 兼容旧 MD5（登录时透明升级） ----------

def hash_pwd(pwd):
    """生成带盐哈希。Werkzeug 默认 scrypt/pbkdf2，check_password_hash 自动识别。"""
    return generate_password_hash(pwd)


def _is_legacy_hash(stored):
    return not (stored or '').startswith(('scrypt:', 'pbkdf2:'))


def verify_pwd(stored, pwd):
    """兼容历史 MD5 密码；新密码走 werkzeug。"""
    if _is_legacy_hash(stored):
        return secrets.compare_digest(stored or '', hashlib.md5(pwd.encode()).hexdigest())
    try:
        return check_password_hash(stored, pwd)
    except (ValueError, TypeError):
        return False


# 登录失败时对不存在用户也执行一次等价哈希校验，避免通过响应时间枚举用户名
_DUMMY_HASH = generate_password_hash('wms-dummy-password-for-timing')


# ===================== App 配置 =====================

app = Flask(__name__)
app.secret_key = _get_secret_key()
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SECURE'] = os.environ.get('WMS_HTTPS') == '1'
# 限制请求体大小，防止超大 JSON / 上传拖垮 worker（正常导入远小于此值）
app.config['MAX_CONTENT_LENGTH'] = int(os.environ.get('WMS_MAX_BODY_BYTES', str(5 * 1024 * 1024)))
# 静态文件走协商缓存(no-cache + ETag/Last-Modified)，既即时更新又允许 304 省流量
app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 0

# 仅在明确配置 WMS_TRUST_PROXY=1 时信任反向代理的 X-Forwarded-* 头（用于 HTTPS 反代场景）
if TRUST_PROXY:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=0)

# CORS 仅在显式配置时开启；同源部署无需通配放行（通配 + cookie 反而更易被利用）
_cors_origins = os.environ.get('WMS_CORS_ORIGINS')
if _cors_origins:
    CORS(app, resources={r'/api/*': {'origins': [o.strip() for o in _cors_origins.split(',')]}},
         supports_credentials=True)

logging.basicConfig(level=logging.INFO)
app.logger.setLevel(logging.INFO)


@app.after_request
def add_cache_headers(response):
    if request.path.startswith('/static/'):
        # no-cache 表示每次向服务器校验，内容未变时返回 304，不重复下载
        response.headers['Cache-Control'] = 'no-cache'
    elif request.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store'
    # 基础安全响应头（防点击劫持/MIME 嗅探/外链脚本，CSP 允许页面既有内联脚本与样式）
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    response.headers.setdefault('Referrer-Policy', 'same-origin')
    response.headers.setdefault(
        'Content-Security-Policy',
        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
    return response


@app.before_request
def csrf_protect():
    """CSRF 防护：所有状态变更请求（POST/PUT/DELETE/PATCH）必须为同源请求。

    - 有 Origin/Referer 时，其中主机必须等于当前 Host（或 WMS_CORS_ORIGINS 白名单），
      并拒绝 Origin: null（沙箱 iframe 等）；
    - 两者都没有时（如 curl/脚本），必须携带自定义头 X-Requested-With: XMLHttpRequest
      （浏览器跨站表单无法携带自定义头，跨站 fetch 会先触发 CORS 预检）；
    - 前端 api() 统一附加该头；直接调用 API 的脚本需自行加上。
    """
    if request.method in ('GET', 'HEAD', 'OPTIONS'):
        return
    if not request.path.startswith('/api/'):
        return
    allowed = {(request.host or '').lower()}
    if _cors_origins:
        for o in _cors_origins.split(','):
            o = o.strip()
            if o:
                allowed.add(urlparse(o).netloc.lower())
    origin = request.headers.get('Origin')
    referer = request.headers.get('Referer')
    source = origin or referer
    if source:
        if source.strip().lower() == 'null':
            return jsonify({'code': 403, 'msg': '非法请求来源'}), 403
        netloc = urlparse(source).netloc.lower()
        if not netloc or netloc not in allowed:
            return jsonify({'code': 403, 'msg': '非法请求来源'}), 403
    elif request.headers.get('X-Requested-With') != 'XMLHttpRequest':
        return jsonify({'code': 403, 'msg': '非法请求来源'}), 403


@app.errorhandler(Exception)
def handle_exception(e):
    if isinstance(e, HTTPException):
        if e.code == 413:
            return jsonify({'code': 413, 'msg': '请求内容过大，请缩小后重试'}), 413
        return e
    app.logger.exception('Unhandled error on %s', request.path)
    return jsonify({'code': 500, 'msg': '服务器内部错误，请稍后重试'}), 500


# ===================== 数据库 =====================

def get_db():
    """每请求一个连接，缓存在 flask.g，由 teardown 统一关闭。"""
    if 'db' not in g:
        conn = sqlite3.connect(DB_PATH, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys = ON')
        conn.execute('PRAGMA busy_timeout = 30000')
        g.db = conn
    return g.db


@app.teardown_appcontext
def close_db(exc):
    db = g.pop('db', None)
    if db is not None:
        db.close()


def _conn_raw():
    """不经 flask.g 的独立连接（供模块级 init_db 使用）。"""
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA busy_timeout = 30000')
    return conn


def _prune_old_backups():
    """自动清理超过 BACKUP_KEEP_DAYS(7) 天的备份文件，避免备份无限增长。"""
    if not os.path.isdir(BACKUP_DIR):
        return 0
    cutoff = time.time() - BACKUP_KEEP_DAYS * 86400
    deleted = 0
    for f in glob.glob(os.path.join(BACKUP_DIR, 'wms_*.db')):
        try:
            if os.path.isfile(f) and os.path.getmtime(f) < cutoff:
                os.remove(f)
                deleted += 1
        except OSError:
            app.logger.warning('清理旧备份失败：%s', f)
    if deleted:
        app.logger.info('已自动清理 %d 个超过 %d 天的旧备份', deleted, BACKUP_KEEP_DAYS)
    return deleted


def init_db():
    """幂等建表/迁移。模块加载时调用，生产 gunicorn 也会执行。"""
    with _process_lock():
        conn = _conn_raw()
        try:
            conn.execute('PRAGMA journal_mode = WAL')
            c = conn.cursor()
            c.execute('''CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                created_at TEXT DEFAULT (datetime('now','+8 hours')),
                session_ver INTEGER NOT NULL DEFAULT 0,
                must_change_pwd INTEGER NOT NULL DEFAULT 0
            )''')
            c.execute('''CREATE TABLE IF NOT EXISTS factories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT (datetime('now','+8 hours'))
            )''')
            c.execute('''CREATE TABLE IF NOT EXISTS inbound_orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_no TEXT UNIQUE NOT NULL,
                factory TEXT NOT NULL,
                equipment TEXT NOT NULL,
                package_type TEXT NOT NULL DEFAULT '标包',
                operator TEXT NOT NULL,
                created_at TEXT DEFAULT (datetime('now','+8 hours'))
            )''')
            c.execute('''CREATE TABLE IF NOT EXISTS inbound_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_no TEXT NOT NULL,
                seq INTEGER NOT NULL,
                batch_no TEXT NOT NULL,
                equipment TEXT NOT NULL,
                package_no TEXT NOT NULL,
                list_no TEXT NOT NULL,
                weight REAL NOT NULL,
                FOREIGN KEY(order_no) REFERENCES inbound_orders(order_no) ON DELETE CASCADE
            )''')
            c.execute('''CREATE TABLE IF NOT EXISTS outbound_orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_no TEXT UNIQUE NOT NULL,
                factory TEXT NOT NULL,
                trip TEXT NOT NULL,
                operator TEXT NOT NULL,
                created_at TEXT DEFAULT (datetime('now','+8 hours'))
            )''')
            c.execute('''CREATE TABLE IF NOT EXISTS outbound_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_no TEXT NOT NULL,
                seq INTEGER NOT NULL,
                batch_no TEXT NOT NULL,
                equipment TEXT NOT NULL,
                package_no TEXT NOT NULL,
                list_no TEXT NOT NULL,
                weight REAL NOT NULL,
                FOREIGN KEY(order_no) REFERENCES outbound_orders(order_no) ON DELETE CASCADE
            )''')
            c.execute('''CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                username TEXT,
                role TEXT,
                action TEXT NOT NULL,
                target TEXT,
                detail TEXT,
                ip TEXT
            )''')
            c.execute('''CREATE TABLE IF NOT EXISTS login_throttle (
                key TEXT PRIMARY KEY,
                first_ts REAL NOT NULL,
                fails INTEGER NOT NULL
            )''')

            # --- 兼容旧库迁移 ---
            for table in ['inbound_orders', 'inbound_items', 'outbound_items']:
                cols = [r[1] for r in conn.execute(f'PRAGMA table_info({table})').fetchall()]
                if 'production_line' in cols and 'equipment' not in cols:
                    conn.execute(f'ALTER TABLE {table} RENAME COLUMN production_line TO equipment')
            cols = [r[1] for r in conn.execute('PRAGMA table_info(inbound_orders)').fetchall()]
            if 'package_type' not in cols:
                conn.execute("ALTER TABLE inbound_orders ADD COLUMN package_type TEXT NOT NULL DEFAULT '标包'")

            # users 新列：会话版本（改密/改角色/删除后旧会话失效）与首次改密标记
            ucols = [r[1] for r in conn.execute('PRAGMA table_info(users)').fetchall()]
            if 'session_ver' not in ucols:
                conn.execute('ALTER TABLE users ADD COLUMN session_ver INTEGER NOT NULL DEFAULT 0')
            if 'must_change_pwd' not in ucols:
                conn.execute('ALTER TABLE users ADD COLUMN must_change_pwd INTEGER NOT NULL DEFAULT 0')
                # 旧库升级：仅当 admin 仍使用默认口令 admin001 时强制首次改密
                admin_row = conn.execute(
                    "SELECT id, password FROM users WHERE username='admin'").fetchone()
                if admin_row and verify_pwd(admin_row['password'], 'admin001'):
                    conn.execute('UPDATE users SET must_change_pwd=1 WHERE id=?', (admin_row['id'],))

            # --- 索引（JOIN/过滤列 + 唯一约束） ---
            c.execute('CREATE INDEX IF NOT EXISTS idx_ib_items_order ON inbound_items(order_no)')
            c.execute('CREATE INDEX IF NOT EXISTS idx_ib_orders_created ON inbound_orders(created_at)')
            c.execute('CREATE INDEX IF NOT EXISTS idx_ob_items_order ON outbound_items(order_no)')
            c.execute('CREATE INDEX IF NOT EXISTS idx_ob_orders_created ON outbound_orders(created_at)')
            c.execute('CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_logs(ts)')
            c.execute('CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_logs(action)')
            c.execute('CREATE INDEX IF NOT EXISTS idx_audit_user ON audit_logs(username)')
            # 入库清单包号唯一（并发导入/重复入库兜底；历史有重复时降级为普通索引+应用层校验）
            try:
                c.execute('CREATE UNIQUE INDEX IF NOT EXISTS uq_ib_items_list ON inbound_items(list_no)')
                c.execute('DROP INDEX IF EXISTS idx_ib_items_list')
            except sqlite3.IntegrityError:
                app.logger.warning('历史数据存在重复入库 list_no，跳过 uq_ib_items_list；由应用层校验兜底')
                c.execute('CREATE INDEX IF NOT EXISTS idx_ib_items_list ON inbound_items(list_no)')
            # 防重复出库：同一 list_no 只能出库一次
            try:
                c.execute('CREATE UNIQUE INDEX IF NOT EXISTS uq_ob_items_list ON outbound_items(list_no)')
                c.execute('DROP INDEX IF EXISTS idx_outbound_items_list')
            except sqlite3.IntegrityError:
                app.logger.warning('历史数据存在重复 list_no，跳过 uq_ob_items_list；并发防护由事务兜底')
                c.execute('CREATE INDEX IF NOT EXISTS idx_outbound_items_list ON outbound_items(list_no)')

            # --- 默认数据（幂等） ---
            if conn.execute('SELECT COUNT(*) FROM factories').fetchone()[0] == 0:
                conn.executemany('INSERT OR IGNORE INTO factories (name, sort_order, created_at) VALUES (?,?,?)',
                                 [('仓库1', 1, now_bj_str()), ('仓库2', 2, now_bj_str())])
            # 默认管理员首次登录必须修改密码
            conn.execute(
                "INSERT OR IGNORE INTO users (username, password, role, created_at, must_change_pwd) "
                "VALUES (?,?,?,?,1)",
                ('admin', hash_pwd('admin001'), 'admin', now_bj_str()))
            conn.commit()
        finally:
            conn.close()
        try:
            os.chmod(DB_PATH, 0o600)
        except OSError:
            pass
        _prune_old_backups()


# 审计动作 -> (模块 key, 中文动作名)
AUDIT_ACTIONS = {
    'login':          ('auth',      '登录'),
    'logout':         ('auth',      '退出登录'),
    'login_failed':   ('auth',      '登录失败'),
    'password_change': ('auth',     '修改密码'),
    'inbound_create': ('inbound',   '物料入库'),
    'outbound_create': ('outbound', '物料出库'),
    'inventory_update': ('inventory', '修改库存'),
    'inventory_import': ('inventory', '导入库存'),
    'factory_add':    ('factory',   '新增仓库'),
    'factory_update': ('factory',   '修改仓库'),
    'factory_delete': ('factory',   '删除仓库'),
    'user_add':       ('user',      '新增账号'),
    'user_update':    ('user',      '修改账号'),
    'user_delete':    ('user',      '删除账号'),
    'user_import':    ('user',      '导入账号'),
    'backup_create':  ('backup',    '创建备份'),
    'backup_delete':  ('backup',    '删除备份'),
    'backup_cleanup': ('backup',    '自动清理旧备份'),
}
AUDIT_MODULES = {
    'auth': '登录', 'inbound': '入库', 'outbound': '出库', 'inventory': '库存',
    'factory': '仓库', 'user': '账号', 'backup': '备份',
}


def _fmt_num(v):
    """数字转简洁文本（25.50 -> 25.5，10.0 -> 10）。"""
    try:
        return f'{float(v):g}'
    except (TypeError, ValueError):
        return str(v)


def _role_cn(role):
    return {'admin': '管理员', 'user': '普通用户'}.get(role, role or '')


def _like(s):
    """转义 LIKE 通配符（% _ \\），配合 ESCAPE '\\' 使用，避免关键字被当作通配符。"""
    return '%' + s.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'


_DATE_BOUND_RE = re.compile(r'^(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?$')


def _parse_date_bound(s, end=False):
    """规范化查询时间：日期补 00:00:00/23:59:59，分钟补 :00/:59；空串原样返回，格式非法返回 None。"""
    if not s:
        return ''
    m = _DATE_BOUND_RE.match(s)
    if not m:
        return None
    date_part, hh, mm, ss = m.groups()
    if hh is None:
        hh, mm, ss = ('23', '59', '59') if end else ('00', '00', '00')
    elif ss is None:
        ss = '59' if end else '00'
    text = f'{date_part} {hh}:{mm}:{ss}'
    try:
        datetime.datetime.strptime(text, '%Y-%m-%d %H:%M:%S')
    except ValueError:
        return None
    return text


def _parse_weight(raw):
    """解析质量：必须是大于 0 的有限数字，否则返回 None。"""
    if isinstance(raw, bool):
        return None
    try:
        w = float(str(raw).strip()) if raw is not None else None
    except (TypeError, ValueError):
        return None
    if w is None or not math.isfinite(w) or w <= 0:
        return None
    return w


def _parse_int(raw, default=0):
    """解析整数（拒绝 bool / 小数 / 非数字 / 非有限浮点），非法返回 None。"""
    if raw is None or raw == '':
        return default
    if isinstance(raw, bool):
        return None
    if isinstance(raw, float):
        if not math.isfinite(raw) or not raw.is_integer():
            return None
        return int(raw)
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return None


def _factory_exists(conn, name):
    return conn.execute('SELECT 1 FROM factories WHERE name=?', (name,)).fetchone() is not None


def _parse_list_no(value):
    """从清单包号「物料批次-设备-包号」拆分出 (物料批次, 设备, 包号)，格式不符返回 None。"""
    s = str(value or '').strip()
    i = s.rfind('-')
    j = s.rfind('-', 0, i) if i > 0 else -1
    if i <= 0 or j <= 0 or i <= j + 1 or i >= len(s) - 1:
        return None
    batch, equipment, package_no = s[:j].strip(), s[j + 1:i].strip(), s[i + 1:].strip()
    if not batch or not equipment or not package_no:
        return None
    return batch, equipment, package_no


def _find_existing_list_nos(conn, list_nos):
    """返回 (已在入库表存在的 list_no 集合, 已在出库表存在的 list_no 集合)。"""
    inb, out = set(), set()
    uniq = list(dict.fromkeys(list_nos))
    for i in range(0, len(uniq), 400):
        chunk = uniq[i:i + 400]
        ph = ','.join('?' * len(chunk))
        inb.update(r[0] for r in conn.execute(
            f'SELECT list_no FROM inbound_items WHERE list_no IN ({ph})', chunk))
        out.update(r[0] for r in conn.execute(
            f'SELECT list_no FROM outbound_items WHERE list_no IN ({ph})', chunk))
    return inb, out


def audit(action, target='', detail='', username=None, role=None):
    """写审计日志；失败不影响主流程。detail 过长会截断。"""
    try:
        # 仅信任 remote_addr（配置 WMS_TRUST_PROXY=1 时 ProxyFix 已从可信反代头还原真实 IP）
        ip = request.remote_addr or ''
        if username is None:
            username = session.get('user', '')
        if role is None:
            role = session.get('role', '')
        target = str(target)[:500]
        detail = str(detail)
        if len(detail) > MAX_AUDIT_DETAIL:
            detail = detail[:MAX_AUDIT_DETAIL] + '…（截断）'
        conn = get_db()
        conn.execute(
            'INSERT INTO audit_logs (ts, username, role, action, target, detail, ip) VALUES (?,?,?,?,?,?,?)',
            (now_bj_str(), username, role, action, target, detail, ip))
        conn.commit()
    except Exception:
        app.logger.exception('写入审计日志失败')


def gen_order_no(prefix):
    """北京时间 + 微秒 + 随机后缀，避免同一时刻碰撞。"""
    return prefix + now_bj().strftime('%Y%m%d%H%M%S%f') + secrets.token_hex(2).upper()


# ===================== 鉴权装饰器 =====================

def _session_user(conn=None):
    """校验 session 对应用户仍存在、角色与 session_ver 一致；失效自动清空 session。"""
    if 'user' not in session:
        return None
    conn = conn or get_db()
    row = conn.execute(
        'SELECT id, username, password, role, session_ver, must_change_pwd '
        'FROM users WHERE username=?', (session.get('user'),)).fetchone()
    if not row or session.get('role') != row['role'] \
            or session.get('sv', 0) != row['session_ver']:
        session.clear()
        return None
    return row


def require_role(role=None, allow_must_change=False):
    def deco(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            if 'user' not in session:
                return jsonify({'code': 401, 'msg': '未登录'}), 401
            user = _session_user()
            if user is None:
                return jsonify({'code': 401, 'msg': '登录状态已失效，请重新登录'}), 401
            if user['must_change_pwd'] and not allow_must_change:
                return jsonify({'code': 403, 'msg': '首次登录请先修改密码',
                                'must_change_pwd': True}), 403
            if role and user['role'] != role:
                return jsonify({'code': 403, 'msg': '无权限'}), 403
            return f(*args, **kwargs)
        return decorated
    return deco


def require_login(f):
    return require_role()(f)


def require_admin(f):
    return require_role('admin')(f)


# 登录限速（持久化在 SQLite，多 worker 共享；过期记录自动清理）
_LOGIN_WINDOW = 300
_LOGIN_MAX = 5


def _throttle_ok(conn, key):
    now = time.time()
    row = conn.execute('SELECT first_ts, fails FROM login_throttle WHERE key=?', (key,)).fetchone()
    if row and now - row['first_ts'] < _LOGIN_WINDOW and row['fails'] >= _LOGIN_MAX:
        return False
    return True


def _throttle_fail(conn, key):
    now = time.time()
    conn.execute('DELETE FROM login_throttle WHERE first_ts < ?', (now - _LOGIN_WINDOW,))
    row = conn.execute('SELECT first_ts, fails FROM login_throttle WHERE key=?', (key,)).fetchone()
    if not row or now - row['first_ts'] >= _LOGIN_WINDOW:
        conn.execute('INSERT OR REPLACE INTO login_throttle (key, first_ts, fails) VALUES (?,?,1)',
                     (key, now))
    else:
        conn.execute('UPDATE login_throttle SET fails=fails+1 WHERE key=?', (key,))
    conn.commit()


def _throttle_reset(conn, key):
    conn.execute('DELETE FROM login_throttle WHERE key=?', (key,))
    conn.commit()


# ===================== 静态文件 =====================

BASE_PATH = os.environ.get('WMS_BASE_PATH', '/').strip() or '/'
if not BASE_PATH.startswith('/'):
    BASE_PATH = '/' + BASE_PATH
if not BASE_PATH.endswith('/'):
    BASE_PATH += '/'

_app = app  # 便于模板内引用（Flask 默认 Jinja2 已可用 render_template）


@app.route('/')
def index():
    # 子路径部署时注入 base href，前端据此拼接 API 与静态资源地址
    return render_template('index.html', base_path=BASE_PATH)


# 使用 Flask 内置 static 路由（自动支持 ETag/Last-Modified 协商缓存），不再重复定义。


# ===================== 认证 =====================

@app.route('/api/login', methods=['POST'])
def login():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        data = {}
    username = str(data.get('username', '') or '').strip()
    password = str(data.get('password', '') or '').strip()
    if not username or not password:
        return jsonify({'code': 400, 'msg': '用户名和密码不能为空'})
    key = (request.remote_addr or '') + '|' + username
    conn = get_db()
    try:
        if not _throttle_ok(conn, key):
            return jsonify({'code': 429, 'msg': '尝试次数过多，请 5 分钟后再试'}), 429
        user = conn.execute('SELECT * FROM users WHERE username=?', (username,)).fetchone()
        pwd_ok = verify_pwd(user['password'], password) if user else False
        if not user:
            # 对不存在的用户也执行一次等价哈希校验，避免靠响应时间枚举用户名
            verify_pwd(_DUMMY_HASH, password)
        if not user or not pwd_ok:
            _throttle_fail(conn, key)
            # 未认证成功，操作人留空；尝试的用户名记在 target 便于追查
            audit('login_failed', username, '用户名或密码错误', username='', role='')
            return jsonify({'code': 401, 'msg': '用户名或密码错误'}), 401
        # 旧 MD5 密码透明升级为新哈希
        if _is_legacy_hash(user['password']):
            conn.execute('UPDATE users SET password=? WHERE id=?', (hash_pwd(password), user['id']))
            conn.commit()
        _throttle_reset(conn, key)
        must_change = bool(user['must_change_pwd'])
        session.clear()
        session['user'] = user['username']
        session['role'] = user['role']
        session['sv'] = user['session_ver']
        audit('login', username,
              f'角色={_role_cn(user["role"])}' + ('；首次登录需修改密码' if must_change else ''),
              username=username, role=user['role'])
        return jsonify({'code': 200, 'msg': '登录成功', 'role': user['role'],
                        'username': user['username'], 'must_change_pwd': must_change})
    except sqlite3.Error:
        app.logger.exception('login failed')
        return jsonify({'code': 500, 'msg': '登录失败，请稍后重试'}), 500


@app.route('/api/logout', methods=['POST'])
def logout():
    if _session_user() is not None:
        audit('logout', session.get('user', ''), '退出登录')
    session.clear()
    return jsonify({'code': 200, 'msg': '已退出'})


@app.route('/api/me', methods=['GET'])
def me():
    if 'user' not in session:
        return jsonify({'code': 401, 'msg': '未登录'}), 401
    u = _session_user()
    if u is None:
        return jsonify({'code': 401, 'msg': '登录状态已失效，请重新登录'}), 401
    return jsonify({'code': 200, 'user': u['username'], 'role': u['role'],
                    'must_change_pwd': bool(u['must_change_pwd'])})


@app.route('/api/change-password', methods=['POST'])
@require_role(allow_must_change=True)
def change_password():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        data = {}
    old_password = str(data.get('old_password', '') or '').strip()
    new_password = str(data.get('new_password', '') or '').strip()
    if not old_password or not new_password:
        return jsonify({'code': 400, 'msg': '原密码和新密码不能为空'})
    if len(new_password) < PWD_MIN_LEN:
        return jsonify({'code': 400, 'msg': f'新密码长度至少 {PWD_MIN_LEN} 位'})
    if new_password == old_password:
        return jsonify({'code': 400, 'msg': '新密码不能与原密码相同'})
    u = _session_user()
    if u is None:
        return jsonify({'code': 401, 'msg': '登录状态已失效，请重新登录'}), 401
    if not verify_pwd(u['password'], old_password):
        return jsonify({'code': 400, 'msg': '原密码错误'})
    conn = get_db()
    new_ver = u['session_ver'] + 1
    was_first = bool(u['must_change_pwd'])
    conn.execute('UPDATE users SET password=?, must_change_pwd=0, session_ver=? WHERE id=?',
                 (hash_pwd(new_password), new_ver, u['id']))
    conn.commit()
    session['sv'] = new_ver
    audit('password_change', u['username'],
          '首次登录修改初始密码' if was_first else '修改登录密码')
    return jsonify({'code': 200, 'msg': '密码修改成功', 'must_change_pwd': False})


# ==================== 仓库管理 API ====================

@app.route('/api/factories', methods=['GET'])
@require_login
def get_factories():
    conn = get_db()
    rows = conn.execute('SELECT id, name, sort_order, created_at FROM factories ORDER BY sort_order, id').fetchall()
    return jsonify({'code': 200, 'data': [dict(r) for r in rows]})


@app.route('/api/factories', methods=['POST'])
@require_admin
def add_factory():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        data = {}
    name = str(data.get('name', '') or '').strip()
    if not name:
        return jsonify({'code': 400, 'msg': '仓库名称不能为空'})
    if len(name) > 100:
        return jsonify({'code': 400, 'msg': '仓库名称不能超过 100 个字符'})
    sort_order = _parse_int(data.get('sort_order', 0), default=0)
    if sort_order is None:
        return jsonify({'code': 400, 'msg': '排序号须为整数'})
    conn = get_db()
    try:
        conn.execute('INSERT INTO factories (name, sort_order, created_at) VALUES (?,?,?)',
                     (name, sort_order, now_bj_str()))
        conn.commit()
        audit('factory_add', name, f'仓库名称={name}；排序号={sort_order}')
        return jsonify({'code': 200, 'msg': '添加成功'})
    except sqlite3.IntegrityError:
        conn.rollback()
        return jsonify({'code': 400, 'msg': '仓库名称已存在'})


@app.route('/api/factories/<int:fid>', methods=['PUT'])
@require_admin
def update_factory(fid):
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        data = {}
    name = str(data.get('name', '') or '').strip()
    if not name:
        return jsonify({'code': 400, 'msg': '仓库名称不能为空'})
    if len(name) > 100:
        return jsonify({'code': 400, 'msg': '仓库名称不能超过 100 个字符'})
    conn = get_db()
    try:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT id, name, sort_order FROM factories WHERE id=?', (fid,)).fetchone()
        if not row:
            conn.rollback()
            return jsonify({'code': 404, 'msg': '仓库不存在'}), 404
        sort_order = _parse_int(data.get('sort_order', row['sort_order']), default=row['sort_order'])
        if sort_order is None:
            conn.rollback()
            return jsonify({'code': 400, 'msg': '排序号须为整数'})
        conn.execute('UPDATE factories SET name=?, sort_order=? WHERE id=?', (name, sort_order, fid))
        affected_in = affected_out = 0
        if row['name'] != name:
            # 订单表存的是仓库名称字符串，改名必须级联，避免历史单据变成孤儿名称
            affected_in = conn.execute('UPDATE inbound_orders SET factory=? WHERE factory=?',
                                       (name, row['name'])).rowcount
            affected_out = conn.execute('UPDATE outbound_orders SET factory=? WHERE factory=?',
                                        (name, row['name'])).rowcount
        conn.commit()
        changes = []
        if row['name'] != name:
            changes.append(f'仓库名称: {row["name"]} → {name}'
                           f'（同步更新入库单 {affected_in} 条、出库单 {affected_out} 条）')
        if str(row['sort_order']) != str(sort_order):
            changes.append(f'排序号: {row["sort_order"]} → {sort_order}')
        audit('factory_update', name, '；'.join(changes) if changes else '未发生变化')
        return jsonify({'code': 200, 'msg': '修改成功'})
    except sqlite3.IntegrityError:
        conn.rollback()
        return jsonify({'code': 400, 'msg': '仓库名称已存在'})
    except sqlite3.Error:
        conn.rollback()
        app.logger.exception('update factory failed')
        return jsonify({'code': 500, 'msg': '修改失败，请稍后重试'}), 500


@app.route('/api/factories/<int:fid>', methods=['DELETE'])
@require_admin
def delete_factory(fid):
    conn = get_db()
    try:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT id, name, sort_order FROM factories WHERE id=?', (fid,)).fetchone()
        if not row:
            conn.rollback()
            return jsonify({'code': 404, 'msg': '仓库不存在'}), 404
        ref_in = conn.execute('SELECT COUNT(*) FROM inbound_orders WHERE factory=?',
                              (row['name'],)).fetchone()[0]
        ref_out = conn.execute('SELECT COUNT(*) FROM outbound_orders WHERE factory=?',
                               (row['name'],)).fetchone()[0]
        if ref_in or ref_out:
            conn.rollback()
            return jsonify({'code': 400, 'msg': f'仓库「{row["name"]}」已被入库单（{ref_in} 条）'
                                               f'或出库单（{ref_out} 条）引用，无法删除'})
        conn.execute('DELETE FROM factories WHERE id=?', (fid,))
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        app.logger.exception('delete factory failed')
        return jsonify({'code': 500, 'msg': '删除失败，请稍后重试'}), 500
    audit('factory_delete', row['name'], f'仓库名称={row["name"]}；排序号={row["sort_order"]}')
    return jsonify({'code': 200, 'msg': '删除成功'})


# ==================== 用户管理 API ====================

@app.route('/api/users', methods=['GET'])
@require_admin
def get_users():
    conn = get_db()
    users = conn.execute('SELECT id, username, role, created_at FROM users ORDER BY id').fetchall()
    return jsonify({'code': 200, 'data': [dict(u) for u in users]})


@app.route('/api/users', methods=['POST'])
@require_admin
def add_user():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        data = {}
    username = str(data.get('username', '') or '').strip()
    password = str(data.get('password', '') or '').strip()
    role = data.get('role', 'user')
    if role not in ('user', 'admin'):
        return jsonify({'code': 400, 'msg': '角色不合法'})
    if not username or not password:
        return jsonify({'code': 400, 'msg': '用户名和密码不能为空'})
    if len(username) > 64 or len(password) > 128:
        return jsonify({'code': 400, 'msg': '用户名或密码过长'})
    if len(password) < PWD_MIN_LEN:
        return jsonify({'code': 400, 'msg': f'密码长度至少 {PWD_MIN_LEN} 位'})
    conn = get_db()
    try:
        # 管理员设置的初始密码仅作临时密码，首次登录必须修改
        conn.execute('INSERT INTO users (username, password, role, created_at, must_change_pwd) '
                     'VALUES (?,?,?,?,1)',
                     (username, hash_pwd(password), role, now_bj_str()))
        conn.commit()
        audit('user_add', username, f'角色={_role_cn(role)}；首次登录需修改密码')
        return jsonify({'code': 200, 'msg': '添加成功'})
    except sqlite3.IntegrityError:
        conn.rollback()
        return jsonify({'code': 400, 'msg': '用户名已存在'})


@app.route('/api/users/<int:uid>', methods=['PUT'])
@require_admin
def update_user(uid):
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        data = {}
    password = str(data.get('password', '') or '').strip()
    conn = get_db()
    user = conn.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
    if not user:
        return jsonify({'code': 404, 'msg': '用户不存在'}), 404
    role = data.get('role', user['role'])
    if role not in ('user', 'admin'):
        return jsonify({'code': 400, 'msg': '角色不合法'})
    if user['username'] == 'admin' and role != 'admin':
        return jsonify({'code': 400, 'msg': '不能修改超级管理员的角色'}), 400
    if len(password) > 128:
        return jsonify({'code': 400, 'msg': '密码过长'})
    if password and len(password) < PWD_MIN_LEN:
        return jsonify({'code': 400, 'msg': f'密码长度至少 {PWD_MIN_LEN} 位'})
    changes = []
    if user['role'] != role:
        changes.append(f'角色: {_role_cn(user["role"])} → {_role_cn(role)}')
    if password:
        changes.append('重置密码（下次登录须修改）')
    if not changes:
        audit('user_update', user['username'], '未发生变化')
        return jsonify({'code': 200, 'msg': '修改成功'})
    # 密码/角色变化后自增 session_ver，使该用户已有会话立即失效
    new_ver = user['session_ver'] + 1
    if password:
        conn.execute('UPDATE users SET password=?, role=?, must_change_pwd=1, session_ver=? WHERE id=?',
                     (hash_pwd(password), role, new_ver, uid))
    else:
        conn.execute('UPDATE users SET role=?, session_ver=? WHERE id=?', (role, new_ver, uid))
    conn.commit()
    audit('user_update', user['username'], '；'.join(changes))
    return jsonify({'code': 200, 'msg': '修改成功'})


@app.route('/api/users/<int:uid>', methods=['DELETE'])
@require_admin
def delete_user(uid):
    conn = get_db()
    user = conn.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
    if user and user['username'] == 'admin':
        return jsonify({'code': 400, 'msg': '不能删除超级管理员'})
    if not user:
        return jsonify({'code': 404, 'msg': '用户不存在'}), 404
    conn.execute('DELETE FROM users WHERE id=?', (uid,))
    conn.commit()
    audit('user_delete', user['username'], f'角色={_role_cn(user["role"])}；创建时间={user["created_at"]}')
    return jsonify({'code': 200, 'msg': '删除成功'})


@app.route('/api/users/import', methods=['POST'])
@require_admin
def import_users():
    file = request.files.get('file')
    if not file:
        return jsonify({'code': 400, 'msg': '请选择文件'})
    if not (file.filename or '').lower().endswith('.csv'):
        return jsonify({'code': 400, 'msg': '请上传 CSV 文件'})
    raw = file.read(MAX_IMPORT_USERS_BYTES + 1)
    if len(raw) > MAX_IMPORT_USERS_BYTES:
        return jsonify({'code': 400, 'msg': f'文件过大，最大 {MAX_IMPORT_USERS_BYTES // 1024} KB'})
    try:
        content = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        return jsonify({'code': 400, 'msg': '文件编码错误，请使用 UTF-8 CSV'})
    try:
        rows = list(csv.reader(io.StringIO(content)))
    except csv.Error:
        return jsonify({'code': 400, 'msg': 'CSV 格式错误'})
    if len(rows) < 2:
        return jsonify({'code': 400, 'msg': '文件内容为空'})
    if len(rows) - 1 > MAX_IMPORT_USERS_ROWS:
        return jsonify({'code': 400,
                        'msg': f'单次最多导入 {MAX_IMPORT_USERS_ROWS} 个账号，当前 {len(rows) - 1} 个'})
    conn = get_db()
    added = skipped = 0
    added_names, skipped_names = [], []
    errors = []
    try:
        for i, row in enumerate(rows[1:], start=2):
            if len(row) < 3:
                errors.append(f'第{i}行：列数不足'); continue
            username, password, role = row[0].strip(), row[1].strip(), row[2].strip()
            if not username or not password:
                errors.append(f'第{i}行：用户名或密码为空'); continue
            if len(username) > 64 or len(password) > 128:
                errors.append(f'第{i}行：用户名或密码过长'); continue
            if len(password) < PWD_MIN_LEN:
                errors.append(f'第{i}行：密码长度至少 {PWD_MIN_LEN} 位'); continue
            if role not in ('user', 'admin'):
                role = 'user'
            try:
                conn.execute('INSERT INTO users (username, password, role, created_at, must_change_pwd) '
                             'VALUES (?,?,?,?,1)',
                             (username, hash_pwd(password), role, now_bj_str()))
                added += 1
                added_names.append(username)
            except sqlite3.IntegrityError:
                skipped += 1
                skipped_names.append(username)
        conn.commit()

        def _name_list(names):
            return '、'.join(names[:30]) + (f' 等共{len(names)}个' if len(names) > 30 else '')

        detail = f'新增{added}个' + (f'（{_name_list(added_names)}）' if added_names else '') \
                 + f'；跳过{skipped}个（已存在' + (f'：{_name_list(skipped_names)}' if skipped_names else '') + '）'
        if added:
            detail += '；新增账号首次登录需修改密码'
        if errors:
            detail += f'；错误{len(errors)}处：' + '；'.join(errors[:30])
            if len(errors) > 30:
                detail += f' 等共{len(errors)}处'
        audit('user_import', file.filename or '', detail)
    except sqlite3.Error:
        conn.rollback()
        app.logger.exception('import users failed')
        return jsonify({'code': 500, 'msg': '导入失败，请稍后重试'}), 500
    msg = f'导入完成：新增{added}个（首次登录需修改密码），跳过{skipped}个（已存在）'
    if errors:
        msg += f'，{len(errors)}个错误'
    return jsonify({'code': 200, 'msg': msg, 'added': added, 'skipped': skipped, 'errors': errors})


# ==================== 审计日志 API ====================

@app.route('/api/audit/logs', methods=['GET'])
@require_admin
def audit_logs():
    """审计日志查询（管理员）：支持模块、操作人、日期范围、关键字过滤与分页。"""
    module = request.args.get('module', '').strip()
    username = request.args.get('username', '').strip()
    keyword = request.args.get('keyword', '').strip()
    date_start = request.args.get('date_start', '').strip()
    date_end = request.args.get('date_end', '').strip()
    try:
        page = max(int(request.args.get('page', 1)), 1)
    except (TypeError, ValueError):
        page = 1
    try:
        page_size = int(request.args.get('page_size', request.args.get('limit', 50)))
    except (TypeError, ValueError):
        page_size = 50
    page_size = min(max(page_size, 1), 200)

    where, params = [], []
    if module:
        acts = [a for a, (m, _) in AUDIT_ACTIONS.items() if m == module]
        if acts:
            where.append('action IN (%s)' % ','.join('?' * len(acts)))
            params.extend(acts)
        else:
            where.append('1=0')
    if username:
        where.append("username LIKE ? ESCAPE '\\'")
        params.append(_like(username))
    if keyword:
        like = _like(keyword)
        where.append("(target LIKE ? ESCAPE '\\' OR detail LIKE ? ESCAPE '\\' "
                     "OR action LIKE ? ESCAPE '\\' OR ip LIKE ? ESCAPE '\\')")
        params.extend([like, like, like, like])
    if date_start:
        where.append('ts >= ?'); params.append(date_start + ' 00:00:00')
    if date_end:
        where.append('ts <= ?'); params.append(date_end + ' 23:59:59')
    where_sql = (' WHERE ' + ' AND '.join(where)) if where else ''

    conn = get_db()
    total = conn.execute('SELECT COUNT(*) FROM audit_logs' + where_sql, params).fetchone()[0]
    rows = conn.execute(
        'SELECT * FROM audit_logs' + where_sql + ' ORDER BY id DESC LIMIT ? OFFSET ?',
        params + [page_size, (page - 1) * page_size]).fetchall()
    data = []
    for r in rows:
        d = dict(r)
        mod, label = AUDIT_ACTIONS.get(d['action'], ('', d['action']))
        d['module'] = mod
        d['module_label'] = AUDIT_MODULES.get(mod, '其他')
        d['action_label'] = label
        data.append(d)
    return jsonify({'code': 200, 'data': data, 'total': total,
                    'page': page, 'page_size': page_size})


# ==================== 概览 ====================

@app.route('/api/overview', methods=['GET'])
@require_login
def overview():
    now = now_bj()
    if now.hour < 8:
        today_8 = now.replace(hour=8, minute=0, second=0, microsecond=0) - datetime.timedelta(days=1)
    else:
        today_8 = now.replace(hour=8, minute=0, second=0, microsecond=0)
    yesterday_8 = today_8 - datetime.timedelta(days=1)
    ib_start = yesterday_8.strftime('%Y-%m-%d %H:%M:%S')
    ib_end = today_8.strftime('%Y-%m-%d %H:%M:%S')
    ob_date = now.strftime('%Y-%m-%d')
    ob_start = ob_date + ' 00:00:00'
    ob_end = ob_date + ' 23:59:59'

    conn = get_db()
    try:
        ib_rows = conn.execute('''
            SELECT ii.equipment, ii.batch_no, COUNT(*) as pkg_count,
                   ROUND(SUM(ii.weight), 2) as total_weight
            FROM inbound_items ii JOIN inbound_orders io ON ii.order_no = io.order_no
            WHERE io.created_at >= ? AND io.created_at < ?
            GROUP BY ii.equipment, ii.batch_no ORDER BY ii.equipment, ii.batch_no
        ''', (ib_start, ib_end)).fetchall()
        ib_total = conn.execute('''
            SELECT COUNT(*) as pkg_count, ROUND(SUM(ii.weight), 2) as total_weight
            FROM inbound_items ii JOIN inbound_orders io ON ii.order_no = io.order_no
            WHERE io.created_at >= ? AND io.created_at < ?
        ''', (ib_start, ib_end)).fetchone()
        ob_rows = conn.execute('''
            SELECT oo.factory, oo.trip, COUNT(*) as pkg_count,
                   ROUND(SUM(oi.weight), 2) as total_weight
            FROM outbound_items oi JOIN outbound_orders oo ON oi.order_no = oo.order_no
            WHERE oo.created_at >= ? AND oo.created_at <= ?
            GROUP BY oo.factory, oo.trip ORDER BY oo.factory, oo.trip
        ''', (ob_start, ob_end)).fetchall()
        ob_total = conn.execute('''
            SELECT COUNT(DISTINCT oo.order_no) as trip_count, COUNT(*) as pkg_count,
                   ROUND(SUM(oi.weight), 2) as total_weight
            FROM outbound_items oi JOIN outbound_orders oo ON oi.order_no = oo.order_no
            WHERE oo.created_at >= ? AND oo.created_at <= ?
        ''', (ob_start, ob_end)).fetchone()
        return jsonify({
            'code': 200, 'ib_start': ib_start, 'ib_end': ib_end, 'ob_date': ob_date,
            'inbound': [dict(r) for r in ib_rows],
            'ib_total': {'pkg_count': ib_total['pkg_count'] or 0,
                         'total_weight': ib_total['total_weight'] or 0},
            'outbound': [dict(r) for r in ob_rows],
            'ob_total': {'trip_count': ob_total['trip_count'] or 0,
                         'pkg_count': ob_total['pkg_count'] or 0,
                         'total_weight': ob_total['total_weight'] or 0}
        })
    except sqlite3.Error:
        app.logger.exception('overview failed')
        return jsonify({'code': 500, 'msg': '统计失败，请稍后重试'}), 500


# ==================== 入库 ====================

@app.route('/api/inbound', methods=['POST'])
@require_login
def create_inbound():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({'code': 400, 'msg': '请求数据格式错误'})
    factory = str(data.get('factory', '') or '').strip()
    equipment = str(data.get('equipment', '') or '').strip()
    package_type = str(data.get('package_type', '标包') or '标包').strip() or '标包'
    items = data.get('items')
    if not factory or not equipment:
        return jsonify({'code': 400, 'msg': '参数不完整'})
    if not isinstance(items, list) or not items:
        return jsonify({'code': 400, 'msg': '参数不完整'})
    if len(items) > MAX_ITEMS_PER_ORDER:
        return jsonify({'code': 400,
                        'msg': f'单次入库最多 {MAX_ITEMS_PER_ORDER} 条，当前 {len(items)} 条'})
    # 服务端校验条目，避免脏数据。
    # 注意：每行设备可独立输入（手机端卡片布局），list_no 必须用该行自己的设备，
    # 否则与前端预览 / 出库库存校验使用的 list_no 规则不一致。
    cleaned = []
    seen_list_nos = set()
    for idx, it in enumerate(items, 1):
        if not isinstance(it, dict):
            return jsonify({'code': 400, 'msg': f'第{idx}条数据格式错误'})
        b = str(it.get('batch_no', '') or '').strip()
        e = str(it.get('equipment', '') or '').strip() or equipment
        p = str(it.get('package_no', '') or '').strip()
        w = _parse_weight(it.get('weight'))
        if not b or not e or not p or w is None:
            return jsonify({'code': 400,
                            'msg': f'第{idx}条：批号/设备/包号不能为空且质量须为大于0的有限数字'})
        list_no = f'{b}-{e}-{p}'
        if list_no in seen_list_nos:
            return jsonify({'code': 400, 'msg': f'第{idx}条清单包号 {list_no} 在本次提交中重复'})
        seen_list_nos.add(list_no)
        cleaned.append((b, e, p, w, list_no))
    conn = get_db()
    if not _factory_exists(conn, factory):
        return jsonify({'code': 400, 'msg': f'仓库「{factory}」不存在'})
    order_no = gen_order_no('RK')
    try:
        conn.execute('BEGIN IMMEDIATE')
        existing_in, existing_out = _find_existing_list_nos(conn, list(seen_list_nos))
        conflict = next((ln for _, _, _, _, ln in cleaned
                         if ln in existing_in or ln in existing_out), None)
        if conflict:
            conn.rollback()
            return jsonify({'code': 409, 'msg': f'清单包号 {conflict} 已存在，请检查是否重复入库'}), 409
        conn.execute('INSERT INTO inbound_orders (order_no, factory, equipment, package_type, operator, created_at) '
                     'VALUES (?,?,?,?,?,?)',
                     (order_no, factory, equipment, package_type, session['user'], now_bj_str()))
        for idx, (b, e, p, w, list_no) in enumerate(cleaned, 1):
            conn.execute(
                'INSERT INTO inbound_items (order_no, seq, batch_no, equipment, package_no, list_no, weight) '
                'VALUES (?,?,?,?,?,?,?)',
                (order_no, idx, b, e, p, list_no, w))
        conn.commit()
        items_text = '；'.join(
            f'{idx}) 物料批号={b} 设备={e} 包号={p} 质量={_fmt_num(w)}kg 清单包号={ln}'
            for idx, (b, e, p, w, ln) in enumerate(cleaned, 1))
        audit('inbound_create', order_no,
              f'仓库={factory}；设备={equipment}；包装形式={package_type}；共{len(cleaned)}包：{items_text}')
        return jsonify({'code': 200, 'msg': '入库成功', 'order_no': order_no})
    except sqlite3.IntegrityError:
        conn.rollback()
        return jsonify({'code': 409, 'msg': '清单包号已存在（可能并发重复提交），请刷新后重试'}), 409
    except sqlite3.Error:
        conn.rollback()
        app.logger.exception('create inbound failed')
        return jsonify({'code': 500, 'msg': '入库失败，请稍后重试'}), 500


def _inbound_filters(args):
    """构造入库查询/汇总共用的过滤条件（表别名固定为 o=inbound_orders, i=inbound_items）。"""
    where = ''
    params = []
    date_start = args.get('date_start', '').strip()
    date_end = args.get('date_end', '').strip()
    factory = args.get('factory', '').strip()
    equipment = args.get('equipment', '').strip()
    batch_no = args.get('batch_no', '').strip()
    if date_start:
        if len(date_start) == 10 and date_start[4] == '-':
            date_start += ' 00:00:00'
        where += ' AND o.created_at >= ?'; params.append(date_start)
    if date_end:
        # datetime-local 只到分钟（YYYY-MM-DD HH:MM），补齐 :59 避免漏掉结束分钟内的记录
        if len(date_end) == 10 and date_end[4] == '-':
            date_end += ' 23:59:59'
        elif len(date_end) == 16:
            date_end += ':59'
        where += ' AND o.created_at <= ?'; params.append(date_end)
    if factory:
        where += ' AND o.factory = ?'; params.append(factory)
    if equipment:
        where += " AND o.equipment LIKE ? ESCAPE '\\'"; params.append(_like(equipment))
    if batch_no:
        where += " AND i.batch_no LIKE ? ESCAPE '\\'"; params.append(_like(batch_no))
    return where, params


@app.route('/api/inbound/query', methods=['GET'])
@require_login
def query_inbound():
    where, params = _inbound_filters(request.args)
    sql = '''SELECT o.order_no, o.factory, o.equipment, o.package_type, o.operator, o.created_at,
                    i.seq, i.batch_no, i.equipment as item_line, i.package_no, i.list_no, i.weight
             FROM inbound_orders o JOIN inbound_items i ON o.order_no = i.order_no
             WHERE 1=1''' + where + ' ORDER BY o.created_at DESC, i.seq LIMIT ?'
    params.append(QUERY_MAX_ROWS + 1)
    conn = get_db()
    rows = conn.execute(sql, params).fetchall()
    truncated = len(rows) > QUERY_MAX_ROWS
    if truncated:
        rows = rows[:QUERY_MAX_ROWS]
    return jsonify({'code': 200, 'data': [dict(r) for r in rows],
                    'truncated': truncated, 'limit': QUERY_MAX_ROWS})


@app.route('/api/inbound/summary', methods=['GET'])
@require_login
def inbound_summary():
    """入库汇总：按仓库/物料批次/设备分组统计匹配入库记录的包数与质量合计。"""
    where, params = _inbound_filters(request.args)
    base_sql = ('FROM inbound_orders o JOIN inbound_items i ON o.order_no = i.order_no '
                'WHERE 1=1' + where)
    conn = get_db()
    try:
        summary = conn.execute(
            'SELECT COUNT(*) AS pkg_count, COALESCE(ROUND(SUM(i.weight), 2), 0) AS total_weight '
            + base_sql, params).fetchone()
        group_count = conn.execute(
            'SELECT COUNT(*) FROM (SELECT 1 ' + base_sql
            + ' GROUP BY o.factory, i.batch_no, o.equipment)', params).fetchone()[0]
        rows = conn.execute(
            'SELECT o.factory, i.batch_no, o.equipment, COUNT(*) AS pkg_count, '
            'COALESCE(ROUND(SUM(i.weight), 2), 0) AS total_weight '
            + base_sql
            + ' GROUP BY o.factory, i.batch_no, o.equipment '
              'ORDER BY o.factory, i.batch_no, o.equipment LIMIT ?',
            params + [QUERY_MAX_ROWS + 1]).fetchall()
        truncated = len(rows) > QUERY_MAX_ROWS
        if truncated:
            rows = rows[:QUERY_MAX_ROWS]
        return jsonify({
            'code': 200,
            'data': [dict(r) for r in rows],
            'total_packages': summary['pkg_count'] or 0,
            'total_weight': summary['total_weight'] or 0,
            'group_count': group_count,
            'truncated': truncated,
            'limit': QUERY_MAX_ROWS,
        })
    except sqlite3.Error:
        app.logger.exception('inbound summary failed')
        return jsonify({'code': 500, 'msg': '汇总失败，请稍后重试'}), 500


@app.route('/api/inbound/summary/details', methods=['GET'])
@require_login
def inbound_summary_details():
    """入库汇总明细：按汇总筛选条件 + 仓库/物料批次/设备精确匹配返回入库明细。"""
    where = ''
    params = []
    date_start = request.args.get('date_start', '').strip()
    date_end = request.args.get('date_end', '').strip()
    if date_start:
        if len(date_start) == 10 and date_start[4] == '-':
            date_start += ' 00:00:00'
        where += ' AND o.created_at >= ?'; params.append(date_start)
    if date_end:
        if len(date_end) == 10 and date_end[4] == '-':
            date_end += ' 23:59:59'
        elif len(date_end) == 16:
            date_end += ':59'
        where += ' AND o.created_at <= ?'; params.append(date_end)
    for key, col in (('factory', 'o.factory'), ('equipment', 'o.equipment'),
                     ('batch_no', 'i.batch_no')):
        if key in request.args:
            where += f' AND {col} = ?'
            params.append(request.args.get(key, '').strip())
    base_sql = ('FROM inbound_orders o JOIN inbound_items i ON o.order_no = i.order_no '
                'WHERE 1=1' + where)
    conn = get_db()
    try:
        summary = conn.execute(
            'SELECT COUNT(*) AS pkg_count, COALESCE(ROUND(SUM(i.weight), 2), 0) AS total_weight '
            + base_sql, params).fetchone()
        rows = conn.execute(
            'SELECT o.order_no, o.factory, o.package_type, o.created_at AS inbound_time, '
            'i.seq, i.batch_no, i.equipment, i.package_no, i.list_no, i.weight '
            + base_sql + ' ORDER BY o.created_at DESC, i.seq LIMIT ?',
            params + [QUERY_MAX_ROWS + 1]).fetchall()
        truncated = len(rows) > QUERY_MAX_ROWS
        if truncated:
            rows = rows[:QUERY_MAX_ROWS]
        return jsonify({
            'code': 200,
            'data': [dict(r) for r in rows],
            'total': summary['pkg_count'] or 0,
            'total_weight': summary['total_weight'] or 0,
            'truncated': truncated,
            'limit': QUERY_MAX_ROWS,
        })
    except sqlite3.Error:
        app.logger.exception('inbound summary details failed')
        return jsonify({'code': 500, 'msg': '加载明细失败，请稍后重试'}), 500


# ==================== 库存查询与修改 ====================

@app.route('/api/inventory', methods=['GET'])
@require_login
def query_inventory():
    date_start = _parse_date_bound(request.args.get('date_start', '').strip(), end=False)
    date_end = _parse_date_bound(request.args.get('date_end', '').strip(), end=True)
    if date_start is None or date_end is None:
        return jsonify({'code': 400, 'msg': '时间格式应为 YYYY-MM-DD HH:MM[:SS]'})
    factory = request.args.get('factory', '').strip()
    equipment = request.args.get('equipment', '').strip()
    list_no = request.args.get('list_no', '').strip()
    try:
        limit = int(request.args.get('limit', QUERY_MAX_ROWS))
    except (TypeError, ValueError):
        limit = QUERY_MAX_ROWS
    limit = min(max(limit, 1), QUERY_HARD_MAX)
    # NOT EXISTS 配合索引优于 NOT IN 子查询
    base_sql = '''SELECT ii.id, ii.order_no, ii.seq, ii.batch_no, ii.equipment,
                    ii.package_no, ii.list_no, ii.weight,
                    io.factory, io.package_type, io.created_at as inbound_time
             FROM inbound_items ii JOIN inbound_orders io ON ii.order_no = io.order_no
             WHERE NOT EXISTS (SELECT 1 FROM outbound_items ob WHERE ob.list_no = ii.list_no)'''
    params = []
    if factory:
        base_sql += ' AND io.factory = ?'; params.append(factory)
    if equipment:
        base_sql += " AND ii.equipment LIKE ? ESCAPE '\\'"; params.append(_like(equipment))
    if list_no:
        base_sql += " AND ii.list_no LIKE ? ESCAPE '\\'"; params.append(_like(list_no))
    if date_start:
        base_sql += ' AND io.created_at >= ?'; params.append(date_start)
    if date_end:
        base_sql += ' AND io.created_at <= ?'; params.append(date_end)
    conn = get_db()
    total = conn.execute(f'SELECT COUNT(*) FROM ({base_sql})', params).fetchone()[0]
    rows = conn.execute(base_sql + ' ORDER BY ii.id DESC LIMIT ?',
                        params + [limit + 1]).fetchall()
    truncated = len(rows) > limit
    if truncated:
        rows = rows[:limit]
    result = [{
        'id': r['id'], 'order_no': r['order_no'], 'batch_no': r['batch_no'],
        'equipment': r['equipment'], 'package_no': r['package_no'], 'list_no': r['list_no'],
        'weight': r['weight'], 'factory': r['factory'],
        'package_type': r['package_type'] or '', 'inbound_time': r['inbound_time']
    } for r in rows]
    return jsonify({'code': 200, 'data': result, 'total': total, 'truncated': truncated,
                    'limit': limit})


@app.route('/api/inventory/stats', methods=['GET'])
@require_login
def inventory_stats():
    """库存统计：当前在库物料按仓库/物料批次/设备分组统计包数与质量合计。"""
    date_start = _parse_date_bound(request.args.get('date_start', '').strip(), end=False)
    date_end = _parse_date_bound(request.args.get('date_end', '').strip(), end=True)
    if date_start is None or date_end is None:
        return jsonify({'code': 400, 'msg': '时间格式应为 YYYY-MM-DD HH:MM[:SS]'})
    factory = request.args.get('factory', '').strip()
    equipment = request.args.get('equipment', '').strip()
    list_no = request.args.get('list_no', '').strip()
    base_sql = '''FROM inbound_items ii JOIN inbound_orders io ON ii.order_no = io.order_no
                  WHERE NOT EXISTS (SELECT 1 FROM outbound_items ob WHERE ob.list_no = ii.list_no)'''
    where = ''
    params = []
    if date_start:
        where += ' AND io.created_at >= ?'; params.append(date_start)
    if date_end:
        where += ' AND io.created_at <= ?'; params.append(date_end)
    if factory:
        where += ' AND io.factory = ?'; params.append(factory)
    if equipment:
        where += " AND ii.equipment LIKE ? ESCAPE '\\'"; params.append(_like(equipment))
    if list_no:
        where += " AND ii.list_no LIKE ? ESCAPE '\\'"; params.append(_like(list_no))
    conn = get_db()
    try:
        summary = conn.execute(
            'SELECT COUNT(*) AS pkg_count, COALESCE(ROUND(SUM(ii.weight), 2), 0) AS total_weight '
            + base_sql + where, params).fetchone()
        group_count = conn.execute(
            'SELECT COUNT(*) FROM (SELECT 1 ' + base_sql + where
            + ' GROUP BY io.factory, ii.batch_no, ii.equipment)', params).fetchone()[0]
        rows = conn.execute(
            'SELECT io.factory, ii.batch_no, ii.equipment, COUNT(*) AS pkg_count, '
            'ROUND(SUM(ii.weight), 2) AS total_weight '
            + base_sql + where
            + ' GROUP BY io.factory, ii.batch_no, ii.equipment'
              ' ORDER BY io.factory, ii.batch_no, ii.equipment LIMIT ?',
            params + [QUERY_MAX_ROWS + 1]).fetchall()
        truncated = len(rows) > QUERY_MAX_ROWS
        if truncated:
            rows = rows[:QUERY_MAX_ROWS]
        return jsonify({
            'code': 200,
            'data': [dict(r) for r in rows],
            'total_packages': summary['pkg_count'] or 0,
            'total_weight': summary['total_weight'] or 0,
            'group_count': group_count,
            'truncated': truncated,
            'limit': QUERY_MAX_ROWS,
        })
    except sqlite3.Error:
        app.logger.exception('inventory stats failed')
        return jsonify({'code': 500, 'msg': '统计失败，请稍后重试'}), 500


@app.route('/api/inventory/stats/details', methods=['GET'])
@require_login
def inventory_stats_details():
    """库存统计明细：按统计筛选条件 + 仓库/物料批次/设备精确匹配返回在库明细。"""
    date_start = _parse_date_bound(request.args.get('date_start', '').strip(), end=False)
    date_end = _parse_date_bound(request.args.get('date_end', '').strip(), end=True)
    if date_start is None or date_end is None:
        return jsonify({'code': 400, 'msg': '时间格式应为 YYYY-MM-DD HH:MM[:SS]'})
    base_sql = '''FROM inbound_items ii JOIN inbound_orders io ON ii.order_no = io.order_no
                  WHERE NOT EXISTS (SELECT 1 FROM outbound_items ob WHERE ob.list_no = ii.list_no)'''
    where = ''
    params = []
    if date_start:
        where += ' AND io.created_at >= ?'; params.append(date_start)
    if date_end:
        where += ' AND io.created_at <= ?'; params.append(date_end)
    for key in ('factory', 'batch_no', 'equipment'):
        if key in request.args:
            col = 'io.factory' if key == 'factory' else f'ii.{key}'
            where += f' AND {col} = ?'
            params.append(request.args.get(key, '').strip())
    list_no = request.args.get('list_no', '').strip()
    if list_no:
        where += " AND ii.list_no LIKE ? ESCAPE '\\'"; params.append(_like(list_no))
    conn = get_db()
    try:
        summary = conn.execute(
            'SELECT COUNT(*) AS pkg_count, COALESCE(ROUND(SUM(ii.weight), 2), 0) AS total_weight '
            + base_sql + where, params).fetchone()
        rows = conn.execute(
            'SELECT ii.id, ii.order_no, ii.seq, ii.batch_no, ii.equipment, '
            'ii.package_no, ii.list_no, ii.weight, io.factory, io.package_type, '
            'io.created_at AS inbound_time '
            + base_sql + where + ' ORDER BY ii.id DESC LIMIT ?',
            params + [QUERY_MAX_ROWS + 1]).fetchall()
        truncated = len(rows) > QUERY_MAX_ROWS
        if truncated:
            rows = rows[:QUERY_MAX_ROWS]
        return jsonify({
            'code': 200,
            'data': [{
                'id': r['id'], 'order_no': r['order_no'], 'batch_no': r['batch_no'],
                'equipment': r['equipment'], 'package_no': r['package_no'],
                'list_no': r['list_no'], 'weight': r['weight'], 'factory': r['factory'],
                'package_type': r['package_type'] or '', 'inbound_time': r['inbound_time'],
            } for r in rows],
            'total': summary['pkg_count'] or 0,
            'total_weight': summary['total_weight'] or 0,
            'truncated': truncated,
            'limit': QUERY_MAX_ROWS,
        })
    except sqlite3.Error:
        app.logger.exception('inventory stats details failed')
        return jsonify({'code': 500, 'msg': '加载明细失败，请稍后重试'}), 500


@app.route('/api/inventory/import', methods=['POST'])
@require_login
def import_inventory():
    """批量导入库存：支持由清单包号自动识别批次/设备/包号；全部行校验通过后按分组生成入库单并原子提交。"""
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({'code': 400, 'msg': '请提供要导入的库存数据'})
    items = data.get('items')
    filename = str(data.get('filename', '') or '').strip()[:200]
    if not isinstance(items, list) or not items:
        return jsonify({'code': 400, 'msg': '请提供要导入的库存数据'})
    if len(items) > 2000:
        return jsonify({'code': 400, 'msg': f'单次最多导入 2000 条，当前 {len(items)} 条'})

    conn = get_db()
    factories = {r['name'] for r in conn.execute('SELECT name FROM factories')}
    seen = set()
    records = []          # [row_no, row_dict, msgs]
    candidates = []       # (records 下标, list_no) 需要查重
    for idx, it in enumerate(items, 1):
        if not isinstance(it, dict):
            records.append([idx, None, ['数据格式错误']])
            continue
        row_no = _parse_int(it.get('row', idx), default=idx)
        if row_no is None or row_no < 1 or row_no > 1000000000:
            row_no = idx
        factory = str(it.get('factory', '') or '').strip()
        package_type = str(it.get('package_type', '') or '').strip() or '标包'
        msgs = []
        batch = equipment = package_no = ''
        list_no = ''
        # 新模板以「清单包号」为准，自动拆分补全物料批次 / 设备 / 包号；无 list_no 时兼容旧格式
        if 'list_no' in it:
            raw_list_no = str(it.get('list_no', '') or '').strip()
            if not raw_list_no:
                msgs.append('清单包号为空')
            else:
                parts = _parse_list_no(raw_list_no)
                if parts is None:
                    msgs.append(f'清单包号「{raw_list_no}」格式错误（应为 物料批次-设备-包号）')
                else:
                    batch, equipment, package_no = parts
                    list_no = f'{batch}-{equipment}-{package_no}'
        else:
            batch = str(it.get('batch_no', '') or '').strip()
            equipment = str(it.get('equipment', '') or '').strip()
            package_no = str(it.get('package_no', '') or '').strip()
            if not batch:
                msgs.append('物料批号为空')
            if not equipment:
                msgs.append('设备为空')
            if not package_no:
                msgs.append('包号为空')
            list_no = f'{batch}-{equipment}-{package_no}'
        if not factory:
            msgs.append('仓库为空')
        elif factory not in factories:
            msgs.append(f'仓库「{factory}」不存在')
        raw_weight = it.get('weight')
        try:
            weight = float(str(raw_weight).strip())
        except (TypeError, ValueError):
            weight = 0.0
            msgs.append('质量格式错误')
        else:
            if not math.isfinite(weight) or weight <= 0:
                msgs.append('质量须为大于 0 的数字')
        if list_no and batch and equipment and package_no:
            if list_no in seen:
                msgs.append(f'清单包号 {list_no} 在文件中重复')
            else:
                seen.add(list_no)
                candidates.append((len(records), list_no))
        row = {
            'row_no': row_no, 'batch_no': batch, 'equipment': equipment,
            'package_no': package_no, 'weight': weight, 'factory': factory,
            'package_type': package_type, 'list_no': list_no,
        }
        records.append([row_no, row, msgs])

    # 只按候选清单包号分块查重，避免全表加载
    existing_in, _ = _find_existing_list_nos(conn, [ln for _, ln in candidates])
    for rec_idx, list_no in candidates:
        if list_no in existing_in:
            records[rec_idx][2].append(f'清单包号 {list_no} 已存在')

    errors = []
    cleaned = []
    for row_no, row, msgs in records:
        if msgs:
            errors.append(f'第{row_no}行：' + '；'.join(msgs))
        else:
            cleaned.append(row)

    if errors:
        return jsonify({
            'code': 400,
            'msg': f'校验未通过（{len(errors)} 条有误），未导入任何数据',
            'errors': errors[:100],
        })

    # 按 仓库 + 设备 + 包装形式 分组，每组生成一张入库单
    groups = {}
    for row in cleaned:
        key = (row['factory'], row['equipment'], row['package_type'])
        groups.setdefault(key, []).append(row)

    now = now_bj_str()
    created_orders = []
    try:
        conn.execute('BEGIN IMMEDIATE')
        # 拿到写锁后在事务内再次查重，防止并发导入绕过校验
        existing_in, existing_out = _find_existing_list_nos(conn, [r['list_no'] for r in cleaned])
        conflicts = [r for r in cleaned
                     if r['list_no'] in existing_in or r['list_no'] in existing_out]
        if conflicts:
            conn.rollback()
            errs = [f'第{r["row_no"]}行：清单包号 {r["list_no"]} 已存在（可能已被其他操作导入）'
                    for r in conflicts]
            return jsonify({
                'code': 400,
                'msg': f'校验未通过（{len(errs)} 条有误），未导入任何数据',
                'errors': errs[:100],
            })
        for (factory, equipment, package_type), rows in groups.items():
            order_no = gen_order_no('RK')
            conn.execute(
                'INSERT INTO inbound_orders (order_no, factory, equipment, package_type, operator, created_at) '
                'VALUES (?,?,?,?,?,?)',
                (order_no, factory, equipment, package_type, session['user'], now))
            for seq, row in enumerate(rows, 1):
                conn.execute(
                    'INSERT INTO inbound_items (order_no, seq, batch_no, equipment, package_no, list_no, weight) '
                    'VALUES (?,?,?,?,?,?,?)',
                    (order_no, seq, row['batch_no'], row['equipment'], row['package_no'],
                     row['list_no'], row['weight']))
            created_orders.append(order_no)
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        return jsonify({'code': 409,
                        'msg': '清单包号已存在（可能被并发导入），请刷新后重试'}), 409
    except sqlite3.Error:
        conn.rollback()
        app.logger.exception('import inventory failed')
        return jsonify({'code': 500, 'msg': '导入失败，请稍后重试'}), 500

    orders_text = '、'.join(created_orders)
    if len(created_orders) <= 3:
        target = orders_text
    else:
        target = f'{created_orders[0]} 等{len(created_orders)}张单'
    items_text = '；'.join(
        f'{i}) 仓库={row["factory"]} 物料批号={row["batch_no"]} 设备={row["equipment"]} '
        f'包号={row["package_no"]} 质量={_fmt_num(row["weight"])}kg 清单包号={row["list_no"]}'
        for i, row in enumerate(cleaned, 1))
    detail = (f'导入文件={filename or "未命名"}；生成入库单 {len(created_orders)} 张（{orders_text}）；'
              f'共导入 {len(cleaned)} 包：{items_text}')
    audit('inventory_import', target, detail)
    return jsonify({
        'code': 200,
        'msg': f'导入成功：共 {len(cleaned)} 包，生成 {len(created_orders)} 张入库单',
        'count': len(cleaned),
        'order_nos': created_orders,
    })


@app.route('/api/inventory/<int:item_id>', methods=['PUT'])
@require_login
def update_inventory(item_id):
    """修改单条入库明细；仓库修改作用于该条目所属的整个入库单。"""
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({'code': 400, 'msg': '请求数据格式错误'})
    batch_no = str(data.get('batch_no', '') or '').strip()
    equipment = str(data.get('equipment', '') or '').strip()
    package_no = str(data.get('package_no', '') or '').strip()
    factory = str(data.get('factory', '') or '').strip()
    weight = _parse_weight(data.get('weight'))
    if not batch_no or not equipment or not package_no or not factory:
        return jsonify({'code': 400, 'msg': '参数不完整'})
    if weight is None:
        return jsonify({'code': 400, 'msg': '质量须为大于 0 的有限数字'})
    new_list_no = f'{batch_no}-{equipment}-{package_no}'
    conn = get_db()
    try:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute(
            'SELECT ii.id, ii.order_no, ii.list_no, ii.batch_no, ii.equipment, ii.package_no, ii.weight, io.factory '
            'FROM inbound_items ii JOIN inbound_orders io ON ii.order_no = io.order_no WHERE ii.id=?',
            (item_id,)).fetchone()
        if not row:
            conn.rollback()
            return jsonify({'code': 404, 'msg': '记录不存在'}), 404
        if not _factory_exists(conn, factory):
            conn.rollback()
            return jsonify({'code': 400, 'msg': f'仓库「{factory}」不存在'}), 400
        old_list_no, order_no = row['list_no'], row['order_no']
        shipped = conn.execute('SELECT 1 FROM outbound_items WHERE list_no=?',
                               (old_list_no,)).fetchone()
        if shipped:
            conn.rollback()
            return jsonify({'code': 409, 'msg': '该物料已出库，不能修改'}), 409
        if new_list_no != old_list_no:
            conflict = conn.execute('SELECT id FROM inbound_items WHERE list_no=? AND id!=?',
                                    (new_list_no, item_id)).fetchone()
            if conflict or conn.execute('SELECT 1 FROM outbound_items WHERE list_no=?',
                                        (new_list_no,)).fetchone():
                conn.rollback()
                return jsonify({'code': 409, 'msg': f'清单包号 {new_list_no} 已存在，请检查是否重复'}), 409
        conn.execute('UPDATE inbound_items SET batch_no=?, equipment=?, package_no=?, list_no=?, weight=? WHERE id=?',
                     (batch_no, equipment, package_no, new_list_no, weight, item_id))
        conn.execute('UPDATE inbound_orders SET factory=? WHERE order_no=?', (factory, order_no))
        conn.commit()
        changes = []
        if row['batch_no'] != batch_no:
            changes.append(f'物料批号: {row["batch_no"]} → {batch_no}')
        if row['equipment'] != equipment:
            changes.append(f'设备: {row["equipment"]} → {equipment}')
        if row['package_no'] != package_no:
            changes.append(f'包号: {row["package_no"]} → {package_no}')
        if _fmt_num(row['weight']) != _fmt_num(weight):
            changes.append(f'质量: {_fmt_num(row["weight"])}kg → {_fmt_num(weight)}kg')
        if row['factory'] != factory:
            changes.append(f'仓库: {row["factory"]} → {factory}')
        if old_list_no != new_list_no:
            changes.append(f'清单包号: {old_list_no} → {new_list_no}')
        audit('inventory_update', new_list_no, '；'.join(changes) if changes else '未发生变化')
        return jsonify({'code': 200, 'msg': '修改成功', 'list_no': new_list_no})
    except sqlite3.IntegrityError:
        conn.rollback()
        return jsonify({'code': 409, 'msg': f'清单包号 {new_list_no} 已存在，请检查是否重复'}), 409
    except sqlite3.Error:
        conn.rollback()
        app.logger.exception('update inventory failed')
        return jsonify({'code': 500, 'msg': '修改失败，请稍后重试'}), 500


# ==================== 出库 ====================

def _stock_flags(conn, list_nos):
    """批量返回 {list_no: (has_inbound, shipped)}，替代逐条 N+1 查询。"""
    unique = list(dict.fromkeys(list_nos))
    in_set, shipped_set = set(), set()
    for i in range(0, len(unique), 400):
        chunk = unique[i:i + 400]
        ph = ','.join('?' * len(chunk))
        in_set.update(r[0] for r in conn.execute(
            f'SELECT DISTINCT list_no FROM inbound_items WHERE list_no IN ({ph})', chunk))
        shipped_set.update(r[0] for r in conn.execute(
            f'SELECT DISTINCT list_no FROM outbound_items WHERE list_no IN ({ph})', chunk))
    return {ln: (ln in in_set, ln in shipped_set) for ln in unique}


def _check_stock(conn, items):
    """返回 (in_stock, no_stock)，每项附加 list_no。有库存 = 已入库且未出库。"""
    normalized = []
    for item in items:
        b = str(item.get('batch_no', '')).strip()
        e = str(item.get('equipment', '')).strip()
        p = str(item.get('package_no', '')).strip()
        d = dict(item)
        d['list_no'] = f'{b}-{e}-{p}'
        normalized.append(d)
    flags = _stock_flags(conn, [x['list_no'] for x in normalized])
    in_stock, no_stock = [], []
    for x in normalized:
        has_in, shipped = flags.get(x['list_no'], (False, False))
        (in_stock if has_in and not shipped else no_stock).append(x)
    return in_stock, no_stock


@app.route('/api/outbound/check', methods=['POST'])
@require_login
def check_outbound_stock():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({'code': 400, 'msg': '请求数据格式错误'})
    items = data.get('items')
    if not isinstance(items, list) or not items:
        return jsonify({'code': 400, 'msg': '条目不能为空'})
    if len(items) > MAX_ITEMS_PER_ORDER:
        return jsonify({'code': 400,
                        'msg': f'单次最多校验 {MAX_ITEMS_PER_ORDER} 条，当前 {len(items)} 条'})
    for idx, it in enumerate(items, 1):
        if not isinstance(it, dict):
            return jsonify({'code': 400, 'msg': f'第{idx}条数据格式错误'})
        b = str(it.get('batch_no', '') or '').strip()
        e = str(it.get('equipment', '') or '').strip()
        p = str(it.get('package_no', '') or '').strip()
        if not b or not e or not p:
            return jsonify({'code': 400, 'msg': f'第{idx}条批号/设备/包号不能为空'})
    conn = get_db()
    in_stock, no_stock = _check_stock(conn, items)
    return jsonify({'code': 200, 'in_stock': in_stock, 'no_stock': no_stock,
                    'in_stock_count': len(in_stock), 'no_stock_count': len(no_stock)})


@app.route('/api/outbound', methods=['POST'])
@require_login
def create_outbound():
    """原子出库：BEGIN IMMEDIATE + INSERT..SELECT WHERE 存在入库且未被出库，杜绝重复出库。"""
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({'code': 400, 'msg': '请求数据格式错误'})
    factory = str(data.get('factory', '') or '').strip()
    trip = str(data.get('trip', '') or '').strip()
    items = data.get('items')
    if not factory or not trip:
        return jsonify({'code': 400, 'msg': '参数不完整'})
    if not isinstance(items, list) or not items:
        return jsonify({'code': 400, 'msg': '参数不完整'})
    if len(items) > MAX_ITEMS_PER_ORDER:
        return jsonify({'code': 400,
                        'msg': f'单次出库最多 {MAX_ITEMS_PER_ORDER} 条，当前 {len(items)} 条'})
    cleaned = []
    for idx, it in enumerate(items, 1):
        if not isinstance(it, dict):
            return jsonify({'code': 400, 'msg': f'第{idx}条数据格式错误'})
        b = str(it.get('batch_no', '') or '').strip()
        e = str(it.get('equipment', '') or '').strip()
        p = str(it.get('package_no', '') or '').strip()
        if not b or not e or not p:
            return jsonify({'code': 400, 'msg': f'第{idx}条批号/设备/包号不能为空'})
        w = _parse_weight(it.get('weight'))
        if w is None:
            return jsonify({'code': 400, 'msg': f'第{idx}条质量须为大于 0 的有限数字'})
        cleaned.append((b, e, p, w, f'{b}-{e}-{p}'))
    conn = get_db()
    if not _factory_exists(conn, factory):
        return jsonify({'code': 400, 'msg': f'仓库「{factory}」不存在'})
    try:
        conn.execute('BEGIN IMMEDIATE')
        order_no = gen_order_no('CK')
        conn.execute('INSERT INTO outbound_orders (order_no, factory, trip, operator, created_at) '
                     'VALUES (?,?,?,?,?)', (order_no, factory, trip, session['user'], now_bj_str()))
        in_stock, no_stock = [], []
        for b, e, p, w, list_no in cleaned:
            cur = conn.execute(
                'INSERT INTO outbound_items (order_no, seq, batch_no, equipment, package_no, list_no, weight) '
                'SELECT ?,?,?,?,?,?,? '
                'WHERE EXISTS (SELECT 1 FROM inbound_items WHERE list_no=?) '
                '  AND NOT EXISTS (SELECT 1 FROM outbound_items WHERE list_no=?)',
                (order_no, len(in_stock) + 1, b, e, p, list_no, w, list_no, list_no))
            if cur.rowcount == 1:
                in_stock.append({'batch_no': b, 'equipment': e, 'package_no': p,
                                 'weight': w, 'list_no': list_no})
            else:
                no_stock.append({'batch_no': b, 'equipment': e, 'package_no': p,
                                 'weight': w, 'list_no': list_no})
        if not in_stock:
            conn.rollback()
            return jsonify({'code': 400, 'msg': '所有条目均无库存，无法出库', 'no_stock': no_stock})
        conn.commit()
        def _fmt_out(items):
            return '；'.join(
                f'{idx}) 物料批号={it["batch_no"]} 设备={it["equipment"]} 包号={it["package_no"]} '
                f'质量={_fmt_num(it["weight"])}kg 清单包号={it["list_no"]}'
                for idx, it in enumerate(items, 1))
        detail = f'仓库={factory}；车次={trip}；出库{len(in_stock)}包：{_fmt_out(in_stock)}'
        if no_stock:
            detail += f'；无库存跳过{len(no_stock)}包：{_fmt_out(no_stock)}'
        audit('outbound_create', order_no, detail)
        return jsonify({'code': 200, 'msg': f'出库成功，共 {len(in_stock)} 条'
                        + (f'；{len(no_stock)} 条无库存已跳过' if no_stock else ''),
                        'order_no': order_no, 'in_stock_count': len(in_stock),
                        'no_stock_count': len(no_stock), 'no_stock': no_stock})
    except sqlite3.IntegrityError:
        conn.rollback()
        return jsonify({'code': 409, 'msg': '出库条目已存在（可能并发重复出库），请刷新后重试'}), 409
    except sqlite3.Error:
        conn.rollback()
        app.logger.exception('create outbound failed')
        return jsonify({'code': 500, 'msg': '出库失败，请稍后重试'}), 500


def _outbound_filters(args):
    """构造出库查询/汇总共用的过滤条件；日期非法时返回错误文本。"""
    where = ''
    params = []
    date = args.get('date', '').strip()
    factory = args.get('factory', '').strip()
    trip = args.get('trip', '').strip()
    batch_no = args.get('batch_no', '').strip()
    if date:
        try:
            d0 = datetime.datetime.strptime(date, '%Y-%m-%d')
        except ValueError:
            return None, None, '日期格式应为 YYYY-MM-DD'
        d1 = d0 + datetime.timedelta(days=1)
        # 用范围条件替换 date(created_at)=?，可命中 idx_ob_orders_created 索引
        where += ' AND o.created_at >= ? AND o.created_at < ?'
        params.extend([d0.strftime('%Y-%m-%d 00:00:00'), d1.strftime('%Y-%m-%d 00:00:00')])
    if factory:
        where += ' AND o.factory = ?'; params.append(factory)
    if trip:
        where += " AND o.trip LIKE ? ESCAPE '\\'"; params.append(_like(trip))
    if batch_no:
        where += " AND i.batch_no LIKE ? ESCAPE '\\'"; params.append(_like(batch_no))
    return where, params, None


@app.route('/api/outbound/query', methods=['GET'])
@require_login
def query_outbound():
    where, params, err = _outbound_filters(request.args)
    if err:
        return jsonify({'code': 400, 'msg': err})
    sql = '''SELECT o.order_no, o.factory, o.trip, o.operator, o.created_at,
                    i.seq, i.batch_no, i.equipment, i.package_no, i.list_no, i.weight
             FROM outbound_orders o JOIN outbound_items i ON o.order_no = i.order_no
             WHERE 1=1''' + where + ' ORDER BY o.created_at DESC, i.seq LIMIT ?'
    params.append(QUERY_MAX_ROWS + 1)
    conn = get_db()
    rows = conn.execute(sql, params).fetchall()
    truncated = len(rows) > QUERY_MAX_ROWS
    if truncated:
        rows = rows[:QUERY_MAX_ROWS]
    return jsonify({'code': 200, 'data': [dict(r) for r in rows],
                    'truncated': truncated, 'limit': QUERY_MAX_ROWS})


@app.route('/api/outbound/summary', methods=['GET'])
@require_login
def outbound_summary():
    """出库汇总：按仓库/车次/物料批次分组统计匹配出库记录的包数与质量合计。"""
    where, params, err = _outbound_filters(request.args)
    if err:
        return jsonify({'code': 400, 'msg': err})
    base_sql = ('FROM outbound_orders o JOIN outbound_items i ON o.order_no = i.order_no '
                'WHERE 1=1' + where)
    conn = get_db()
    try:
        summary = conn.execute(
            'SELECT COUNT(*) AS pkg_count, COALESCE(ROUND(SUM(i.weight), 2), 0) AS total_weight '
            + base_sql, params).fetchone()
        group_count = conn.execute(
            'SELECT COUNT(*) FROM (SELECT 1 ' + base_sql
            + ' GROUP BY o.factory, o.trip, i.batch_no)', params).fetchone()[0]
        rows = conn.execute(
            'SELECT o.factory, o.trip, i.batch_no, COUNT(*) AS pkg_count, '
            'COALESCE(ROUND(SUM(i.weight), 2), 0) AS total_weight '
            + base_sql
            + ' GROUP BY o.factory, o.trip, i.batch_no '
              'ORDER BY o.factory, o.trip, i.batch_no LIMIT ?',
            params + [QUERY_MAX_ROWS + 1]).fetchall()
        truncated = len(rows) > QUERY_MAX_ROWS
        if truncated:
            rows = rows[:QUERY_MAX_ROWS]
        return jsonify({
            'code': 200,
            'data': [dict(r) for r in rows],
            'total_packages': summary['pkg_count'] or 0,
            'total_weight': summary['total_weight'] or 0,
            'group_count': group_count,
            'truncated': truncated,
            'limit': QUERY_MAX_ROWS,
        })
    except sqlite3.Error:
        app.logger.exception('outbound summary failed')
        return jsonify({'code': 500, 'msg': '汇总失败，请稍后重试'}), 500


@app.route('/api/outbound/summary/details', methods=['GET'])
@require_login
def outbound_summary_details():
    """出库汇总明细：按汇总筛选条件 + 仓库/车次/物料批次精确匹配返回出库明细。"""
    where = ''
    params = []
    date = request.args.get('date', '').strip()
    if date:
        try:
            d0 = datetime.datetime.strptime(date, '%Y-%m-%d')
        except ValueError:
            return jsonify({'code': 400, 'msg': '日期格式应为 YYYY-MM-DD'})
        d1 = d0 + datetime.timedelta(days=1)
        where += ' AND o.created_at >= ? AND o.created_at < ?'
        params.extend([d0.strftime('%Y-%m-%d 00:00:00'), d1.strftime('%Y-%m-%d 00:00:00')])
    for key, col in (('factory', 'o.factory'), ('trip', 'o.trip'),
                     ('batch_no', 'i.batch_no')):
        if key in request.args:
            where += f' AND {col} = ?'
            params.append(request.args.get(key, '').strip())
    base_sql = ('FROM outbound_orders o JOIN outbound_items i ON o.order_no = i.order_no '
                'WHERE 1=1' + where)
    conn = get_db()
    try:
        summary = conn.execute(
            'SELECT COUNT(*) AS pkg_count, COALESCE(ROUND(SUM(i.weight), 2), 0) AS total_weight '
            + base_sql, params).fetchone()
        rows = conn.execute(
            'SELECT o.order_no, o.factory, o.trip, o.operator, o.created_at AS outbound_time, '
            'i.seq, i.batch_no, i.equipment, i.package_no, i.list_no, i.weight '
            + base_sql + ' ORDER BY o.created_at DESC, i.seq LIMIT ?',
            params + [QUERY_MAX_ROWS + 1]).fetchall()
        truncated = len(rows) > QUERY_MAX_ROWS
        if truncated:
            rows = rows[:QUERY_MAX_ROWS]
        return jsonify({
            'code': 200,
            'data': [dict(r) for r in rows],
            'total': summary['pkg_count'] or 0,
            'total_weight': summary['total_weight'] or 0,
            'truncated': truncated,
            'limit': QUERY_MAX_ROWS,
        })
    except sqlite3.Error:
        app.logger.exception('outbound summary details failed')
        return jsonify({'code': 500, 'msg': '加载明细失败，请稍后重试'}), 500


# ==================== 数据库备份管理（管理员） ====================

_BACKUP_NAME_RE = re.compile(r'^wms_(?:pre_upgrade_)?(\d{8})_(\d{6})\.db$')


def _ensure_backup_dir():
    os.makedirs(BACKUP_DIR, exist_ok=True)
    try:
        os.chmod(BACKUP_DIR, 0o700)      # 备份含密码哈希等敏感数据，仅属主可访问
    except OSError:
        pass


def _backup_display(name, path):
    """返回 (展示时间文本, YYYYMMDD)；无法从文件名解析时回退到文件修改时间。"""
    m = _BACKUP_NAME_RE.match(name)
    if m:
        d, t = m.group(1), m.group(2)
        return (f'{d[:4]}-{d[4:6]}-{d[6:8]} {t[:2]}:{t[2:4]}:{t[4:6]}'), d
    try:
        dt = datetime.datetime.fromtimestamp(os.path.getmtime(path), BJ_TZ)
    except OSError:
        return name, ''
    return dt.strftime('%Y-%m-%d %H:%M:%S'), dt.strftime('%Y%m%d')


def _prune_and_audit_backups():
    """清理超过 7 天的备份，并把清理数量写入审计日志。"""
    deleted = _prune_old_backups()
    if deleted:
        audit('backup_cleanup', f'自动清理 {deleted} 个',
              f'自动清理超过 {BACKUP_KEEP_DAYS} 天的过期备份文件 {deleted} 个')
    return deleted


@app.route('/api/backup/create', methods=['POST'])
@require_admin
def create_backup():
    """用 sqlite3 backup API 生成一致性快照（WAL 模式下直接拷贝文件会损坏）。"""
    _ensure_backup_dir()
    ts = now_bj().strftime('%Y%m%d_%H%M%S')
    filename = f'wms_{ts}.db'
    dest = os.path.join(BACKUP_DIR, filename)
    src = dst = None
    try:
        src = sqlite3.connect(DB_PATH, timeout=30)
        dst = sqlite3.connect(dest)
        src.backup(dst)          # 在线一致性备份
        dst.close(); dst = None
        try:
            os.chmod(dest, 0o600)
        except OSError:
            pass
        size = os.path.getsize(dest)
        cleaned = _prune_and_audit_backups()
        detail = f'文件大小={size} 字节'
        if cleaned:
            detail += f'；自动清理超过 {BACKUP_KEEP_DAYS} 天的旧备份 {cleaned} 个'
        audit('backup_create', filename, detail)
        return jsonify({'code': 200, 'msg': f'备份成功：{filename}',
                        'filename': filename, 'size': size, 'created_at': ts[:8],
                        'keep_days': BACKUP_KEEP_DAYS, 'cleaned': cleaned})
    except (sqlite3.Error, OSError):
        app.logger.exception('create backup failed')
        if os.path.exists(dest):
            try:
                os.remove(dest)
            except OSError:
                pass
        return jsonify({'code': 500, 'msg': '备份失败，请稍后重试'}), 500
    finally:
        if dst is not None:
            dst.close()
        if src is not None:
            src.close()


@app.route('/api/backup/list', methods=['GET'])
@require_admin
def list_backups():
    _ensure_backup_dir()
    cleaned = _prune_and_audit_backups()
    files = glob.glob(os.path.join(BACKUP_DIR, 'wms_*.db'))
    try:
        files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    except OSError:
        files.sort(reverse=True)
    result = []
    for f in files:
        name = os.path.basename(f)
        display, date_part = _backup_display(name, f)
        try:
            size = os.path.getsize(f)
        except OSError:
            size = 0
        result.append({'filename': name, 'display': display,
                       'date': date_part, 'size': size})
    return jsonify({'code': 200, 'data': result,
                    'keep_days': BACKUP_KEEP_DAYS, 'cleaned': cleaned})


@app.route('/api/backup/delete', methods=['POST'])
@require_admin
def delete_backups():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        data = {}
    before_date = str(data.get('before_date', '') or '').strip()
    if not before_date:
        return jsonify({'code': 400, 'msg': '请选择日期'})
    cutoff = before_date.replace('-', '')
    _ensure_backup_dir()
    auto_cleaned = _prune_and_audit_backups()
    deleted, errors = 0, []
    for f in glob.glob(os.path.join(BACKUP_DIR, 'wms_*.db')):
        name = os.path.basename(f)
        try:
            file_date = _backup_display(name, f)[1]
            if file_date and file_date < cutoff:
                os.remove(f)
                deleted += 1
        except OSError as e:
            errors.append(str(e))
    detail = f'删除 {before_date} 之前的备份 {deleted} 个'
    if auto_cleaned:
        detail += f'；另自动清理超过 {BACKUP_KEEP_DAYS} 天的过期备份 {auto_cleaned} 个'
    if errors:
        detail += f'，失败{len(errors)}个：' + '；'.join(errors[:5])
    audit('backup_delete', before_date, detail)
    if errors:
        return jsonify({'code': 500, 'msg': '部分删除失败，请稍后重试', 'deleted': deleted})
    return jsonify({'code': 200, 'msg': f'已删除 {deleted} 个备份文件', 'deleted': deleted})


# ===================== 启动 =====================
# 模块级调用：gunicorn app:app 也会执行（__name__ != '__main__' 时同样建表）。
init_db()

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=False)
