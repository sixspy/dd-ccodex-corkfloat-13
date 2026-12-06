"""计时协同服务：蒸煮釜计时只认胜方唯一正式占用戳。

防的是「计时可开假象」：两路并行意向、败方作废令牌、陈旧计时行都不得
让蒸煮计时看起来能开 / 正在开。开表门禁实时从 ``kettle_occupations``
推导，不信任任何缓存标志；计时凭证漂移到非胜方令牌时 ``timer_start_mirage``
报红。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.policy import audit
from backend.rules import RuleError


def _now_dt() -> datetime:
    return datetime.now(timezone.utc)


def _now() -> str:
    return _now_dt().strftime("%Y-%m-%dT%H:%M:%SZ")


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _formal_rows(conn: sqlite3.Connection, kettle_code: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM kettle_occupations WHERE kettle_code=? AND state='正式' ORDER BY id",
        (kettle_code,),
    ).fetchall()


def timer_view(conn: sqlite3.Connection, kettle_code: str) -> dict[str, Any]:
    """计时读模型：can_start 门禁与计时可开假象检测。"""
    k = conn.execute(
        "SELECT * FROM steam_kettles WHERE kettle_code=?", (kettle_code,)
    ).fetchone()
    if k is None:
        raise RuleError(f"蒸煮釜不存在：{kettle_code}")
    t = conn.execute(
        "SELECT * FROM kettle_timers WHERE kettle_code=?", (kettle_code,)
    ).fetchone()
    formals = _formal_rows(conn, kettle_code)
    formal = dict(formals[0]) if formals else None
    active = bool(t and t["state"] == "计时中")

    can_start = len(formals) == 1 and not active
    mirage = False
    reason = ""
    if active and (len(formals) != 1 or formal is None or t["occupation_token"] != formal["token"]):
        mirage = True
        reason = (
            "计时挂在非唯一正式占用戳上（计时可开假象）：计时凭证与胜方正式戳不一致，"
            "或正式占用缺失/双占"
        )

    base: dict[str, Any]
    if t is not None:
        base = dict(t)
    else:
        base = {
            "kettle_code": kettle_code,
            "occupation_token": "",
            "batch_code": "",
            "minutes": 0,
            "started_at": "",
            "ends_at": "",
            "state": "待开",
            "started_by": "",
            "updated_at": "",
        }
    base.update(
        {
            "can_start": can_start,
            "timer_start_mirage": mirage,
            "mirage_reason": reason,
            "formal_token": formal["token"] if formal else "",
            "formal_count": len(formals),
            "kettle_name": k["name"],
        }
    )
    return base


def start_timer(
    conn: sqlite3.Connection,
    *,
    kettle_code: str,
    minutes: int,
    operator: str,
    occupation_token: str = "",
    batch_code: str = "",
) -> dict[str, Any]:
    """开蒸煮计时：必须存在唯一正式占用戳，且令牌与胜方戳一致、无在跑计时。"""
    k = conn.execute(
        "SELECT * FROM steam_kettles WHERE kettle_code=?", (kettle_code,)
    ).fetchone()
    if k is None:
        raise RuleError(f"蒸煮釜不存在：{kettle_code}")
    formals = _formal_rows(conn, kettle_code)
    if len(formals) == 0:
        raise RuleError("釜尚无唯一正式占用戳，计时不得开启（计时可开假象拦截）")
    if len(formals) > 1:
        raise RuleError("釜存在两枚正式占用，两枚正式占用同时存在即判失败，禁止开计时")
    formal = dict(formals[0])
    if occupation_token and occupation_token != formal["token"]:
        raise RuleError("计时令牌与胜方唯一正式占用戳不一致，禁止开计时")
    running = conn.execute(
        "SELECT id FROM kettle_timers WHERE kettle_code=? AND state='计时中'",
        (kettle_code,),
    ).fetchone()
    if running:
        raise RuleError("该釜计时已在进行，勿重复开表")

    minutes = max(1, int(minutes))
    now_dt = _now_dt()
    now = _fmt(now_dt)
    ends = _fmt(now_dt + timedelta(minutes=minutes))
    token = occupation_token or formal["token"]
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            """
            INSERT INTO kettle_timers(
                kettle_code, occupation_token, batch_code, minutes,
                started_at, ends_at, state, started_by, updated_at
            ) VALUES(?,?,?,?,?,?, '计时中', ?, ?)
            ON CONFLICT(kettle_code) DO UPDATE SET
              occupation_token=excluded.occupation_token,
              batch_code=excluded.batch_code,
              minutes=excluded.minutes,
              started_at=excluded.started_at,
              ends_at=excluded.ends_at,
              state='计时中',
              started_by=excluded.started_by,
              updated_at=excluded.updated_at
            """,
            (kettle_code, token, batch_code, minutes, now, ends, operator, now),
        )
        conn.execute("UPDATE steam_kettles SET status='蒸煮中' WHERE kettle_code=?", (kettle_code,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    audit(conn, operator, "kettle_timer_start", kettle_code, f"{minutes}min/{token}")
    return timer_view(conn, kettle_code)


def stop_timer(conn: sqlite3.Connection, *, kettle_code: str, operator: str) -> dict[str, Any]:
    """停表并把釜状态交还占用口径（有正式戳则「占用」，否则「待机」）。"""
    t = conn.execute(
        "SELECT * FROM kettle_timers WHERE kettle_code=?", (kettle_code,)
    ).fetchone()
    if t is None:
        raise RuleError("该釜没有计时记录")
    if t["state"] != "计时中":
        raise RuleError(f"计时已处于 {t['state']}，无需停止")
    now = _now()
    conn.execute(
        "UPDATE kettle_timers SET state='已停止', updated_at=? WHERE kettle_code=?",
        (now, kettle_code),
    )
    has_formal = _formal_rows(conn, kettle_code)
    conn.execute(
        "UPDATE steam_kettles SET status=? WHERE kettle_code=?",
        ("占用" if has_formal else "待机", kettle_code),
    )
    conn.commit()
    audit(conn, operator, "kettle_timer_stop", kettle_code, t["state"])
    return timer_view(conn, kettle_code)
