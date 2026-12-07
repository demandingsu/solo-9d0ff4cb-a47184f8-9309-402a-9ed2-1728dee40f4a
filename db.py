"""SQLite 存取：核对单、袋子初始数据、倒袋记录、补记记录。

补记（measurements）支持“撤回”软删除：
- status='active'    仍有效，参与核算、放行与补记校验；
- status='withdrawn' 已被志愿者对照纸本勾选撤回，原数与步号保留，
  但不再参与任何核算、放行或校验。

旧版本数据库没有 status / withdrawn_at 列，init_db() 会自动迁移，
因此“两笔矛盾清点”这类旧单在升级后仍可打开、可诊断、可撤回修复。
"""
import os
import sqlite3

from flask import g

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS bags (
    case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    bag_no INTEGER NOT NULL,
    init_total INTEGER NOT NULL CHECK (init_total >= 0),
    init_wrong INTEGER NOT NULL CHECK (init_wrong >= 0),
    PRIMARY KEY (case_id, bag_no)
);
CREATE TABLE IF NOT EXISTS ops (
    case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    src INTEGER NOT NULL,
    dst INTEGER NOT NULL,
    amount INTEGER NOT NULL CHECK (amount >= 1),
    PRIMARY KEY (case_id, seq)
);
CREATE TABLE IF NOT EXISTS measurements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    after_step INTEGER NOT NULL CHECK (after_step >= 0),
    bag_no INTEGER NOT NULL,
    wrong INTEGER NOT NULL CHECK (wrong >= 0),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'withdrawn')),
    withdrawn_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
"""

# 旧库迁移：列名 -> 加列语句。SQLite 的 ALTER TABLE ADD COLUMN 支持
# 带常量默认值的 NOT NULL 列，旧行自动填为 'active'（即升级前全部有效）。
MIGRATIONS = (
    ("status", "ALTER TABLE measurements ADD COLUMN status TEXT NOT NULL DEFAULT 'active'"),
    ("withdrawn_at", "ALTER TABLE measurements ADD COLUMN withdrawn_at TEXT"),
)


def db_path():
    return os.environ.get(
        "DATABASE_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "app.db")
    )


def get_db():
    if "db" not in g:
        path = db_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        g.db = conn
    return g.db


def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def migrate(conn):
    """对已存在的旧表补齐新列与索引；幂等，可重复执行、可并发启动。"""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(measurements)")}
    for col, ddl in MIGRATIONS:
        if col not in cols:
            try:
                conn.execute(ddl)
            except sqlite3.OperationalError as exc:
                # 多进程同时启动时，可能另一个进程刚完成同一 ALTER。
                if "duplicate column name" not in str(exc).lower():
                    raise
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_measurements_case_status "
        "ON measurements(case_id, status)"
    )
    conn.commit()


def init_db():
    path = db_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA)
        migrate(conn)
    finally:
        conn.close()
