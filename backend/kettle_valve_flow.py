"""阀位服务：蒸煮釜进汽阀的物理阀位与占用归属。

防的是「阀位已占假象」：阀位是否被占只认该釜**唯一正式占用戳**的胜方通道；
并行意向、抢占登记、败方作废令牌、残留 ``claimed_token`` 都不得把阀位
渲染成已占。若阀位凭证指向缺失/非胜方令牌，``valve_occupied_mirage`` 报红，
但 ``occupied`` 仍按正式台账如实推导（不假 Occupied）。
"""
from __future__ import annotations

import sqlite3
from typing import Any

from backend.policy import audit
from backend.rules import RuleError

POSITIONS = ("开", "关")


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _formal_rows(conn: sqlite3.Connection, kettle_code: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM kettle_occupations WHERE kettle_code=? AND state='正式' ORDER BY id",
        (kettle_code,),
    ).fetchall()


def valve_view(conn: sqlite3.Connection, kettle_code: str) -> dict[str, Any]:
    k = conn.execute(
        "SELECT * FROM steam_kettles WHERE kettle_code=?", (kettle_code,)
    ).fetchone()
    if k is None:
        raise RuleError(f"蒸煮釜不存在：{kettle_code}")
    v = conn.execute(
        "SELECT * FROM kettle_valves WHERE kettle_code=?", (kettle_code,)
    ).fetchone()
    formals = _formal_rows(conn, kettle_code)
    formal = dict(formals[0]) if len(formals) == 1 else (dict(formals[0]) if formals else None)

    position = v["position"] if v is not None else "关"
    claimed = v["claimed_token"] if v is not None else ""
    occupied = len(formals) == 1 and formal is not None
    mirage = bool(claimed) and (
        len(formals) != 1 or formal is None or claimed != formal["token"]
    )
    reason = ""
    if mirage:
        reason = (
            "阀位占用凭证指向败方/作废意向或已缺失（阀位已占假象）："
            "阀位归属只认唯一正式占用戳，陈旧凭证不得显示已占"
        )
    return {
        "kettle_code": kettle_code,
        "kettle_name": k["name"],
        "position": position,
        "position_text": "阀开·进汽" if position == "开" else "阀关·断汽",
        "claimed_token": claimed,
        "occupied": occupied,
        "occupant_channel": formal["channel"] if occupied else "",
        "formal_token": formal["token"] if formal else "",
        "valve_occupied_mirage": mirage,
        "mirage_reason": reason,
        "updated_at": v["updated_at"] if v is not None else "",
        "updated_by": v["updated_by"] if v is not None else "",
    }


def set_valve_position(
    conn: sqlite3.Connection, *, kettle_code: str, position: str, operator: str
) -> dict[str, Any]:
    """手动切换物理阀位（开/关）；不改变占用归属凭证。"""
    if position not in POSITIONS:
        raise RuleError("阀位只允许「开」或「关」")
    k = conn.execute(
        "SELECT id FROM steam_kettles WHERE kettle_code=?", (kettle_code,)
    ).fetchone()
    if k is None:
        raise RuleError(f"蒸煮釜不存在：{kettle_code}")
    now = _now()
    conn.execute(
        """
        INSERT INTO kettle_valves(kettle_code, position, claimed_token, updated_at, updated_by, source)
        VALUES(?,?, '', ?, ?, '手动')
        ON CONFLICT(kettle_code) DO UPDATE SET
          position=excluded.position,
          updated_at=excluded.updated_at,
          updated_by=excluded.updated_by
        """,
        (kettle_code, position, now, operator),
    )
    conn.commit()
    audit(conn, operator, "kettle_valve_position", kettle_code, position)
    return valve_view(conn, kettle_code)


def claim_valve(
    conn: sqlite3.Connection, *, kettle_code: str, token: str, operator: str
) -> dict[str, Any]:
    """胜方正式戳认领阀位；意向/败方/他人釜令牌一律拒绝。"""
    occ = conn.execute(
        "SELECT * FROM kettle_occupations WHERE token=?", (token,)
    ).fetchone()
    if occ is None:
        raise RuleError("阀位认领所用占用令牌不存在")
    if occ["kettle_code"] != kettle_code:
        raise RuleError("阀位认领釜号与占用令牌所属釜不一致")
    if occ["state"] != "正式":
        raise RuleError("只有胜方唯一正式占用戳可认领阀位，并行意向/败方作废令牌被拒")
    now = _now()
    conn.execute(
        """
        INSERT INTO kettle_valves(kettle_code, position, claimed_token, updated_at, updated_by, source)
        VALUES(?, '关', ?, ?, ?, '占用联动')
        ON CONFLICT(kettle_code) DO UPDATE SET
          claimed_token=excluded.claimed_token,
          updated_at=excluded.updated_at,
          updated_by=excluded.updated_by,
          source=excluded.source
        """,
        (kettle_code, token, now, operator),
    )
    conn.commit()
    audit(conn, operator, "kettle_valve_claim", kettle_code, f"{token}/{occ['channel']}")
    return valve_view(conn, kettle_code)
