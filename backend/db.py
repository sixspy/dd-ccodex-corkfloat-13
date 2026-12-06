"""SQLite 建表、种子导入与启动引导。"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "data" / "corkfloat.db"
FIXTURES = ROOT / "fixtures" / "seed.json"


def db_path() -> Path:
    raw = os.environ.get("CORKFLOAT_DB")
    return Path(raw) if raw else DEFAULT_DB


def connect(path: Path | None = None) -> sqlite3.Connection:
    p = path or db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  username TEXT NOT NULL UNIQUE,
  password TEXT NOT NULL,
  display_name TEXT NOT NULL,
  role TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cork_blanks (
  id INTEGER PRIMARY KEY,
  batch_code TEXT NOT NULL UNIQUE,
  forest_lot TEXT NOT NULL,
  grain_count INTEGER NOT NULL,
  nominal_mm REAL NOT NULL,
  status TEXT NOT NULL DEFAULT '登记',
  float_sealed INTEGER NOT NULL DEFAULT 0,
  note TEXT DEFAULT '',
  created_at TEXT NOT NULL,
  operator TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS float_tanks (
  id INTEGER PRIMARY KEY,
  tank_code TEXT NOT NULL UNIQUE,
  medium TEXT NOT NULL,
  target_density REAL NOT NULL,
  volume_l REAL NOT NULL,
  status TEXT NOT NULL DEFAULT '待机',
  note TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS float_runs (
  id INTEGER PRIMARY KEY,
  run_code TEXT NOT NULL UNIQUE,
  blank_id INTEGER NOT NULL REFERENCES cork_blanks(id),
  tank_id INTEGER NOT NULL REFERENCES float_tanks(id),
  status TEXT NOT NULL DEFAULT '浮选中',
  started_at TEXT NOT NULL,
  ended_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS float_seals (
  id INTEGER PRIMARY KEY,
  seal_code TEXT NOT NULL UNIQUE,
  run_id INTEGER NOT NULL REFERENCES float_runs(id),
  blank_id INTEGER NOT NULL REFERENCES cork_blanks(id),
  measured_rd REAL NOT NULL,
  density_grade TEXT NOT NULL,
  sealed INTEGER NOT NULL DEFAULT 0,
  sealed_at TEXT DEFAULT '',
  operator TEXT DEFAULT '',
  note TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS aperture_picks (
  id INTEGER PRIMARY KEY,
  pick_code TEXT NOT NULL UNIQUE,
  blank_id INTEGER NOT NULL REFERENCES cork_blanks(id),
  mode TEXT NOT NULL DEFAULT '草稿',
  target_mm REAL NOT NULL,
  measured_mm REAL NOT NULL,
  ovality_pct REAL NOT NULL,
  grade TEXT NOT NULL,
  sealed_density REAL NOT NULL,
  operator TEXT DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS steam_batches (
  id INTEGER PRIMARY KEY,
  batch_code TEXT NOT NULL UNIQUE,
  blank_id INTEGER NOT NULL REFERENCES cork_blanks(id),
  pick_id INTEGER NOT NULL REFERENCES aperture_picks(id),
  minutes INTEGER NOT NULL,
  temp_c REAL NOT NULL,
  grade TEXT NOT NULL DEFAULT '合格',
  closed INTEGER NOT NULL DEFAULT 0,
  closed_at TEXT DEFAULT '',
  operator TEXT DEFAULT '',
  note TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS finish_stacks (
  id INTEGER PRIMARY KEY,
  stack_code TEXT NOT NULL UNIQUE,
  blank_id INTEGER NOT NULL REFERENCES cork_blanks(id),
  steam_batch_id INTEGER NOT NULL REFERENCES steam_batches(id),
  bay_code TEXT NOT NULL,
  grain_total INTEGER NOT NULL,
  grain_remain INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT '在垛',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ship_orders (
  id INTEGER PRIMARY KEY,
  order_code TEXT NOT NULL UNIQUE,
  stack_id INTEGER NOT NULL REFERENCES finish_stacks(id),
  grains_out INTEGER NOT NULL,
  customer TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT '已扣垛',
  created_at TEXT NOT NULL,
  operator TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS density_stub_log (
  id INTEGER PRIMARY KEY,
  device_code TEXT NOT NULL,
  requested_at TEXT NOT NULL,
  ok INTEGER NOT NULL DEFAULT 0,
  message TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS optic_stub_log (
  id INTEGER PRIMARY KEY,
  device_code TEXT NOT NULL,
  requested_at TEXT NOT NULL,
  ok INTEGER NOT NULL DEFAULT 0,
  message TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS flow_locks (
  id INTEGER PRIMARY KEY,
  lock_key TEXT NOT NULL UNIQUE,
  holder TEXT NOT NULL,
  note TEXT DEFAULT '',
  since TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS flow_lock_grabs (
  id INTEGER PRIMARY KEY,
  lock_key TEXT NOT NULL,
  holder TEXT NOT NULL,
  channel TEXT DEFAULT '',
  race_id TEXT DEFAULT '',
  lock_token TEXT NOT NULL UNIQUE,
  note TEXT DEFAULT '',
  grabbed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS steam_kettles (
  id INTEGER PRIMARY KEY,
  kettle_code TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  capacity_l INTEGER NOT NULL DEFAULT 1000,
  status TEXT NOT NULL DEFAULT '待机',
  note TEXT DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kettle_occupations (
  id INTEGER PRIMARY KEY,
  kettle_code TEXT NOT NULL,
  race_id TEXT NOT NULL DEFAULT '',
  channel TEXT NOT NULL,
  operator TEXT DEFAULT '',
  token TEXT NOT NULL UNIQUE,
  token_seq INTEGER NOT NULL DEFAULT 0,
  state TEXT NOT NULL DEFAULT '意向',
  is_winner INTEGER NOT NULL DEFAULT 0,
  lock_token TEXT DEFAULT '',
  note TEXT DEFAULT '',
  created_at TEXT NOT NULL,
  confirmed_at TEXT DEFAULT '',
  voided_at TEXT DEFAULT ''
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_kettle_formal_once
  ON kettle_occupations(kettle_code) WHERE state='正式';

CREATE TABLE IF NOT EXISTS kettle_contention_traces (
  id INTEGER PRIMARY KEY,
  race_id TEXT NOT NULL DEFAULT '',
  kettle_code TEXT NOT NULL,
  winner_token TEXT NOT NULL DEFAULT '',
  loser_token TEXT NOT NULL DEFAULT '',
  winner_channel TEXT NOT NULL DEFAULT '',
  loser_channel TEXT NOT NULL DEFAULT '',
  outcome TEXT NOT NULL DEFAULT '败方意向作废留痕',
  detail TEXT DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kettle_timers (
  id INTEGER PRIMARY KEY,
  kettle_code TEXT NOT NULL UNIQUE,
  occupation_token TEXT NOT NULL DEFAULT '',
  batch_code TEXT DEFAULT '',
  minutes INTEGER NOT NULL DEFAULT 45,
  started_at TEXT NOT NULL,
  ends_at TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT '待开',
  started_by TEXT DEFAULT '',
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kettle_valves (
  id INTEGER PRIMARY KEY,
  kettle_code TEXT NOT NULL UNIQUE,
  position TEXT NOT NULL DEFAULT '关',
  claimed_token TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL,
  updated_by TEXT DEFAULT '',
  source TEXT DEFAULT '手动'
);

CREATE TABLE IF NOT EXISTS policy_audit (
  id INTEGER PRIMARY KEY,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  ref_key TEXT NOT NULL,
  detail TEXT DEFAULT '',
  at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_blanks_status ON cork_blanks(status);
CREATE INDEX IF NOT EXISTS idx_seals_blank ON float_seals(blank_id, sealed);
CREATE INDEX IF NOT EXISTS idx_aperture_blank ON aperture_picks(blank_id, mode);
CREATE INDEX IF NOT EXISTS idx_steam_blank ON steam_batches(blank_id, closed);
CREATE INDEX IF NOT EXISTS idx_stacks_blank ON finish_stacks(blank_id);
CREATE INDEX IF NOT EXISTS idx_ship_stack ON ship_orders(stack_id);
CREATE INDEX IF NOT EXISTS idx_lock_grabs_key ON flow_lock_grabs(lock_key);
CREATE INDEX IF NOT EXISTS idx_kettle_occ_code ON kettle_occupations(kettle_code, state);
CREATE INDEX IF NOT EXISTS idx_kettle_occ_race ON kettle_occupations(race_id);
CREATE INDEX IF NOT EXISTS idx_kettle_contention_code ON kettle_contention_traces(kettle_code);
"""


def _migrate_extras(conn: sqlite3.Connection) -> None:
    """后续题面可扩展列时在此追加 ALTER。"""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(cork_blanks)")}
    if "origin_year" not in cols:
        conn.execute("ALTER TABLE cork_blanks ADD COLUMN origin_year INTEGER DEFAULT 2024")


def apply_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    _migrate_extras(conn)
    conn.commit()


def _insert_users(conn: sqlite3.Connection, users: list[dict[str, Any]]) -> None:
    for u in users:
        conn.execute(
            """
            INSERT OR IGNORE INTO users(id, username, password, display_name, role)
            VALUES(?,?,?,?,?)
            """,
            (u["id"], u["username"], u["password"], u["display_name"], u["role"]),
        )


def _insert_rows(conn: sqlite3.Connection, table: str, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    keys = list(rows[0].keys())
    cols = ",".join(keys)
    qmarks = ",".join("?" for _ in keys)
    sql = f"INSERT OR IGNORE INTO {table} ({cols}) VALUES ({qmarks})"
    for row in rows:
        conn.execute(sql, tuple(row[k] for k in keys))


def load_seed(conn: sqlite3.Connection, path: Path | None = None) -> None:
    fp = path or FIXTURES
    if not fp.is_file():
        return
    data = json.loads(fp.read_text(encoding="utf-8"))
    if conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"] == 0:
        _insert_users(conn, data.get("users", []))
    for key, table in (
        ("float_tanks", "float_tanks"),
        ("cork_blanks", "cork_blanks"),
        ("float_runs", "float_runs"),
        ("float_seals", "float_seals"),
        ("aperture_picks", "aperture_picks"),
        ("steam_batches", "steam_batches"),
        ("finish_stacks", "finish_stacks"),
        ("ship_orders", "ship_orders"),
        ("steam_kettles", "steam_kettles"),
    ):
        rows = data.get(key, [])
        if rows and conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"] == 0:
            _insert_rows(conn, table, rows)
    conn.commit()


def bootstrap(path: Path | None = None) -> sqlite3.Connection:
    conn = connect(path)
    apply_schema(conn)
    load_seed(conn)
    return conn