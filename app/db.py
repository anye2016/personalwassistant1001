"""SQLite 存储：本地单文件库，全部数据留在本机。"""

import sqlite3
import threading
from datetime import datetime

from . import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ops_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    at        TEXT NOT NULL,
    action    TEXT NOT NULL,
    kind      TEXT NOT NULL,
    result    TEXT NOT NULL,
    summary   TEXT NOT NULL DEFAULT '',
    detail    TEXT NOT NULL DEFAULT '{}',
    undoable  INTEGER NOT NULL DEFAULT 0,
    undone_at TEXT,
    undo_error TEXT
);

CREATE INDEX IF NOT EXISTS idx_ops_log_kind ON ops_log(kind, id DESC);

CREATE TABLE IF NOT EXISTS model_calls (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    at              TEXT NOT NULL,
    task            TEXT NOT NULL,
    channel         TEXT NOT NULL,
    provider        TEXT NOT NULL,
    model           TEXT NOT NULL,
    degraded        INTEGER NOT NULL DEFAULT 0,
    degrade_reasons TEXT NOT NULL DEFAULT '[]',
    input_tokens    INTEGER NOT NULL DEFAULT 0,
    output_tokens   INTEGER NOT NULL DEFAULT 0,
    cost_cny        REAL NOT NULL DEFAULT 0,
    duration_ms     INTEGER NOT NULL DEFAULT 0,
    result          TEXT NOT NULL,
    error_kind      TEXT,
    error_message   TEXT,
    session_id      TEXT
);

CREATE INDEX IF NOT EXISTS idx_model_calls_at ON model_calls(at);

CREATE TABLE IF NOT EXISTS scan_jobs (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    work_dir       TEXT NOT NULL,
    status         TEXT NOT NULL,
    phase          TEXT NOT NULL DEFAULT 'enumerating',
    batch_size     INTEGER NOT NULL DEFAULT 25,
    use_model      INTEGER NOT NULL DEFAULT 0,
    total          INTEGER NOT NULL DEFAULT 0,
    supported      INTEGER NOT NULL DEFAULT 0,
    unsupported    INTEGER NOT NULL DEFAULT 0,
    excluded       INTEGER NOT NULL DEFAULT 0,
    excluded_dirs  INTEGER NOT NULL DEFAULT 0,
    processed      INTEGER NOT NULL DEFAULT 0,
    classified     INTEGER NOT NULL DEFAULT 0,
    model_used     INTEGER NOT NULL DEFAULT 0,
    model_fallback INTEGER NOT NULL DEFAULT 0,
    current_file   TEXT NOT NULL DEFAULT '',
    error          TEXT,
    started_at     TEXT NOT NULL,
    finished_at    TEXT,
    updated_at     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_scan_jobs_dir ON scan_jobs(work_dir, id DESC);

CREATE TABLE IF NOT EXISTS scan_files (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id     INTEGER NOT NULL,
    rel_path   TEXT NOT NULL,
    ext        TEXT NOT NULL DEFAULT '',
    size       INTEGER NOT NULL DEFAULT 0,
    mtime      TEXT,
    status     TEXT NOT NULL,
    reason     TEXT NOT NULL DEFAULT '',
    category   TEXT NOT NULL DEFAULT '',
    method     TEXT NOT NULL DEFAULT '',
    confidence REAL,
    error      TEXT,
    UNIQUE(job_id, rel_path)
);

CREATE INDEX IF NOT EXISTS idx_scan_files_job ON scan_files(job_id, status, id);

CREATE TABLE IF NOT EXISTS profile_versions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT NOT NULL,
    version    INTEGER NOT NULL,
    content    TEXT NOT NULL,
    source     TEXT NOT NULL DEFAULT 'manual',
    summary    TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(kind, version)
);

CREATE INDEX IF NOT EXISTS idx_profile_kind ON profile_versions(kind, version DESC);
"""

# 对话与文档产出的表单独导出，自检可用临时库复用同一份结构
CHAT_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_sessions (
    id            TEXT PRIMARY KEY,
    title         TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    message_count INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_chat_sessions_updated ON chat_sessions(updated_at DESC);

CREATE TABLE IF NOT EXISTS chat_messages (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id   TEXT NOT NULL,
    role         TEXT NOT NULL,
    content      TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'ok',
    source_type  TEXT NOT NULL DEFAULT 'chat',
    channel      TEXT NOT NULL DEFAULT '',
    model        TEXT NOT NULL DEFAULT '',
    degraded     INTEGER NOT NULL DEFAULT 0,
    mock         INTEGER NOT NULL DEFAULT 0,
    context_used TEXT NOT NULL DEFAULT '{}',
    meta         TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id, id);

CREATE TABLE IF NOT EXISTS doc_outputs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT,
    title       TEXT NOT NULL,
    path        TEXT NOT NULL,
    backup      TEXT,
    target_role TEXT NOT NULL,
    outline     TEXT NOT NULL DEFAULT '{}',
    bytes       INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);
"""

# 待办闭环的表单独导出，自检可用临时库复用同一份结构
TODO_SCHEMA = """
CREATE TABLE IF NOT EXISTS todos (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    name           TEXT NOT NULL,
    folder_name    TEXT NOT NULL,
    created_date   TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'active',
    disk_state     TEXT NOT NULL DEFAULT 'missing',
    dir_path       TEXT NOT NULL DEFAULT '',
    archived_path  TEXT,
    session_id     TEXT NOT NULL DEFAULT '',
    doc_paths      TEXT NOT NULL DEFAULT '[]',
    note           TEXT NOT NULL DEFAULT '',
    merged         INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL,
    done_at        TEXT,
    updated_at     TEXT NOT NULL,
    last_checked_at TEXT,
    due_date       TEXT
);

CREATE INDEX IF NOT EXISTS idx_todos_status ON todos(status, created_date DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_todos_folder ON todos(folder_name, status);
"""

# 每日情报的表单独导出，自检可用临时库复用同一份结构
INTEL_SCHEMA = """
CREATE TABLE IF NOT EXISTS intel_batches (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_date     TEXT NOT NULL UNIQUE,
    status         TEXT NOT NULL DEFAULT 'running',
    trigger        TEXT NOT NULL DEFAULT 'scheduled',
    is_catchup     INTEGER NOT NULL DEFAULT 0,
    scheduled_for  TEXT NOT NULL DEFAULT '08:30',
    started_at     TEXT NOT NULL,
    finished_at    TEXT,
    generated_at   TEXT,
    sources_total  INTEGER NOT NULL DEFAULT 0,
    sources_ok     INTEGER NOT NULL DEFAULT 0,
    sources_failed INTEGER NOT NULL DEFAULT 0,
    candidates     INTEGER NOT NULL DEFAULT 0,
    merged         INTEGER NOT NULL DEFAULT 0,
    item_count     INTEGER NOT NULL DEFAULT 0,
    model_state    TEXT NOT NULL DEFAULT '',
    model_label    TEXT NOT NULL DEFAULT '',
    model_note     TEXT NOT NULL DEFAULT '',
    model_input_tokens  INTEGER NOT NULL DEFAULT 0,
    model_output_tokens INTEGER NOT NULL DEFAULT 0,
    model_cost_cny      REAL NOT NULL DEFAULT 0,
    model_duration_ms   INTEGER NOT NULL DEFAULT 0,
    model_estimate_cny  REAL NOT NULL DEFAULT 0,
    failure_note   TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_intel_batches_date ON intel_batches(batch_date DESC);

CREATE TABLE IF NOT EXISTS intel_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id    INTEGER NOT NULL,
    title       TEXT NOT NULL,
    points      TEXT NOT NULL DEFAULT '',
    advice      TEXT NOT NULL DEFAULT '',
    source_name TEXT NOT NULL,
    source_tier INTEGER NOT NULL DEFAULT 3,
    topic       TEXT NOT NULL DEFAULT '',
    source_url  TEXT NOT NULL DEFAULT '',
    fetched_at  TEXT NOT NULL,
    event_key   TEXT NOT NULL DEFAULT '',
    links       TEXT NOT NULL DEFAULT '[]',
    seen        INTEGER NOT NULL DEFAULT 0,
    withdrawn   INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_intel_items_batch ON intel_items(batch_id, id);
"""

# 收集箱：随手记的文字与链接，本地持久化，可转为待办或带入对话
INBOX_SCHEMA = """
CREATE TABLE IF NOT EXISTS inbox (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    kind              TEXT NOT NULL DEFAULT 'text',
    content           TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    converted_todo_id INTEGER,
    converted_at      TEXT
);

CREATE INDEX IF NOT EXISTS idx_inbox_created ON inbox(created_at DESC, id DESC);
"""

# 模板库：内置 4 条 + 用户本地新增，全部存在本机数据库
TEMPLATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS templates (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    category   TEXT NOT NULL DEFAULT '通用',
    summary    TEXT NOT NULL DEFAULT '',
    prompt     TEXT NOT NULL,
    builtin    INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_templates_sort ON templates(sort_order, id);

CREATE TABLE IF NOT EXISTS app_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

_SCHEMA = _SCHEMA + CHAT_SCHEMA + TODO_SCHEMA + INTEL_SCHEMA + INBOX_SCHEMA + TEMPLATE_SCHEMA

# 旧版本升级：只做「加列」，不重建表，已有数据原样保留
_MIGRATIONS = {
    "intel_batches": [
        ("model_input_tokens", "INTEGER NOT NULL DEFAULT 0"),
        ("model_output_tokens", "INTEGER NOT NULL DEFAULT 0"),
        ("model_cost_cny", "REAL NOT NULL DEFAULT 0"),
        ("model_duration_ms", "INTEGER NOT NULL DEFAULT 0"),
        ("model_estimate_cny", "REAL NOT NULL DEFAULT 0"),
    ],
    "intel_items": [
        ("topic", "TEXT NOT NULL DEFAULT ''"),
    ],
    "todos": [
        ("due_date", "TEXT"),
    ],
}

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None


def _migrate(conn: sqlite3.Connection) -> None:
    for table, columns in _MIGRATIONS.items():
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, ddl in columns:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def now_iso() -> str:
    """本机时区的 ISO 时间，带偏移，便于用户直接阅读。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    global _conn
    with _lock:
        if _conn is None:
            config.DATA_DIR.mkdir(parents=True, exist_ok=True)
            config.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
            _conn = sqlite3.connect(config.DB_PATH, check_same_thread=False)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA journal_mode=WAL")
            _conn.executescript(_SCHEMA)
            _migrate(_conn)
            _conn.commit()
        return _conn


def init() -> None:
    connect()


def query(sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    with _lock:
        return connect().execute(sql, params).fetchall()


def execute(sql: str, params: tuple = ()) -> int:
    with _lock:
        conn = connect()
        cur = conn.execute(sql, params)
        conn.commit()
        return cur.lastrowid


def executemany(sql: str, rows: list[tuple]) -> None:
    """批量写入：扫描清点阶段一次提交，避免逐条提交拖慢进度。"""
    if not rows:
        return
    with _lock:
        conn = connect()
        conn.executemany(sql, rows)
        conn.commit()
