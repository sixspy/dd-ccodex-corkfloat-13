"""蒸煮釜占用服务（corkfloat-13 · 收口「双路抢蒸煮釜占用」）。

裁决口径（本仓只保留这一种）：**草案派**。

1. 两路通道先各写一条并行意向（``kettle_occupations.state='意向'``），
   每条意向持一枚全局唯一的釜占用令牌 ``token`` 与釜内单调序号 ``token_seq``；
   抢占动作由锁争用服务 ``mutex.grab_record`` 登记，两路占锁双成功、各拿凭证。
2. 胜方点确认（``confirm_intention``）时，在「排他确认锁 + BEGIN IMMEDIATE」
   临界区内落下**唯一一记正式占用戳**（state='正式'）；同釜其余意向一律
   置「作废」并写 ``kettle_contention_traces`` 争用痕。
3. 败方行不删除、不整包回滚——它仍留在正式占用台账中（state='作废'），
   页面据 ``paint_class/paint_label`` 把败方涂成「已占·争用败」。
4. 存储层用部分唯一索引 ``ux_kettle_formal_once`` 保证同釜至多一枚正式戳；
   ``detect_double_formal`` 与看板 ``mirage.double_occupation_mirage`` 负责
   脏数据漂移报红。两枚正式占用同时存在即判失败。

共提交派（占用行与釜锁打成一包、败方整包失败、正式占用表不加行）不实现、
不保留第二条写路径。
"""
from __future__ import annotations

import secrets
import sqlite3
from datetime import datetime, timezone
from typing import Any

from backend import mutex
from backend.policy import audit
from backend.rules import RuleError

STATE_INTENT = "意向"
STATE_FORMAL = "正式"
STATE_VOID = "作废"

GRAB_LOCK_PREFIX = "kettle-grab"
CONFIRM_LOCK_PREFIX = "kettle-confirm"

PAINT_WINNER = ("kettle-row--winner-formal", "正式占用")
PAINT_LOSER = ("kettle-row--loser-occupied", "已占·争用败")
PAINT_INTENT = ("kettle-row--intent", "并行意向")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def kettle_row(conn: sqlite3.Connection, kettle_code: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM steam_kettles WHERE kettle_code=?", (kettle_code,)
    ).fetchone()
    if row is None:
        raise RuleError(f"蒸煮釜不存在：{kettle_code}")
    return row


def list_kettles(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM steam_kettles ORDER BY id").fetchall()
    return [dict(r) for r in rows]


def _decorate(row: dict[str, Any]) -> dict[str, Any]:
    """给占用行补页面涂色口径：蒸煮页/占用页据此把败方涂成已占。"""
    if row.get("state") == STATE_FORMAL:
        row["paint_class"], row["paint_label"] = PAINT_WINNER
    elif row.get("state") == STATE_VOID:
        row["paint_class"], row["paint_label"] = PAINT_LOSER
    else:
        row["paint_class"], row["paint_label"] = PAINT_INTENT
    return row


def list_occupations(
    conn: sqlite3.Connection,
    kettle_code: str | None = None,
    race_id: str | None = None,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM kettle_occupations WHERE 1=1"
    args: list[Any] = []
    if kettle_code:
        sql += " AND kettle_code=?"
        args.append(kettle_code)
    if race_id:
        sql += " AND race_id=?"
        args.append(race_id)
    sql += " ORDER BY id"
    return [_decorate(dict(r)) for r in conn.execute(sql, args).fetchall()]


def list_contentions(
    conn: sqlite3.Connection, kettle_code: str | None = None
) -> list[dict[str, Any]]:
    if kettle_code:
        rows = conn.execute(
            "SELECT * FROM kettle_contention_traces WHERE kettle_code=? ORDER BY id",
            (kettle_code,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM kettle_contention_traces ORDER BY id DESC LIMIT 200"
        ).fetchall()
    return [dict(r) for r in rows]


def detect_double_formal(conn: sqlite3.Connection, kettle_code: str) -> bool:
    """同釜存在两枚及以上正式占用戳 → 双占，判失败/报红。"""
    n = conn.execute(
        "SELECT COUNT(*) AS c FROM kettle_occupations WHERE kettle_code=? AND state=?",
        (kettle_code, STATE_FORMAL),
    ).fetchone()["c"]
    return int(n) > 1


def current_formal(conn: sqlite3.Connection, kettle_code: str) -> dict[str, Any] | None:
    rows = conn.execute(
        "SELECT * FROM kettle_occupations WHERE kettle_code=? AND state=? ORDER BY id",
        (kettle_code, STATE_FORMAL),
    ).fetchall()
    return dict(rows[0]) if rows else None


def grab_kettle_lock(
    conn: sqlite3.Connection,
    *,
    kettle_code: str,
    channel: str,
    operator: str = "",
    race_id: str = "",
    note: str = "",
) -> dict[str, Any]:
    """釜抢占登记：锁争用服务只管抢占，两路双成功、各发占锁凭证。"""
    kettle_row(conn, kettle_code)
    if not (channel or "").strip():
        raise RuleError("通道标识不能为空")
    holder = f"{channel}#{operator or 'channel'}#{secrets.token_hex(4)}"
    grab = mutex.grab_record(
        conn,
        f"{GRAB_LOCK_PREFIX}:{kettle_code}",
        holder,
        note or f"釜抢占 · {channel}",
        channel=channel,
        race_id=race_id,
    )
    grab["kettle_code"] = kettle_code
    return grab


def write_intention(
    conn: sqlite3.Connection,
    *,
    kettle_code: str,
    channel: str,
    operator: str = "corker",
    race_id: str = "",
    lock_token: str = "",
    note: str = "",
) -> dict[str, Any]:
    """草案派第一阶段：写一条并行意向（每路一枚唯一釜占用令牌）。"""
    kettle_row(conn, kettle_code)
    if not (channel or "").strip():
        raise RuleError("通道标识不能为空")
    now = _now()
    conn.execute("BEGIN IMMEDIATE")
    try:
        seq = int(
            conn.execute(
                "SELECT COALESCE(MAX(token_seq),0) AS s FROM kettle_occupations WHERE kettle_code=?",
                (kettle_code,),
            ).fetchone()["s"]
        ) + 1
        token = f"KT-{kettle_code}-{seq:03d}-{secrets.token_hex(4)}"
        cur = conn.execute(
            """
            INSERT INTO kettle_occupations(
                kettle_code, race_id, channel, operator, token, token_seq,
                state, is_winner, lock_token, note, created_at
            ) VALUES(?,?,?,?,?,?,?,0,?,?,?)
            """,
            (kettle_code, race_id, channel, operator, token, seq,
             STATE_INTENT, lock_token, note, now),
        )
        occ_id = int(cur.lastrowid)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    audit(conn, operator or channel, "kettle_intent", token, f"{kettle_code}/{channel}")
    return _decorate(
        dict(conn.execute("SELECT * FROM kettle_occupations WHERE id=?", (occ_id,)).fetchone())
    )


def _insert_trace_if_absent(
    conn: sqlite3.Connection,
    *,
    kettle_code: str,
    race_id: str,
    winner: sqlite3.Row | dict[str, Any],
    loser: sqlite3.Row | dict[str, Any],
    detail: str,
) -> None:
    loser_token = loser["token"]
    exists = conn.execute(
        "SELECT id FROM kettle_contention_traces WHERE loser_token=?", (loser_token,)
    ).fetchone()
    if exists:
        return
    conn.execute(
        """
        INSERT INTO kettle_contention_traces(
            race_id, kettle_code, winner_token, loser_token,
            winner_channel, loser_channel, outcome, detail, created_at
        ) VALUES(?,?,?,?,?,?, '败方意向作废留痕', ?, ?)
        """,
        (
            race_id,
            kettle_code,
            winner["token"],
            loser_token,
            winner["channel"],
            loser["channel"],
            detail,
            _now(),
        ),
    )


def _claim_confirm_lock(conn: sqlite3.Connection, kettle_code: str, operator: str) -> tuple[str, str]:
    key = f"{CONFIRM_LOCK_PREFIX}:{kettle_code}"
    holder = f"{operator}#{secrets.token_hex(6)}"
    mutex.acquire(conn, key, holder, f"正式占用戳确认 · {kettle_code}")
    return key, holder


def _release_confirm_lock(conn: sqlite3.Connection, key: str, holder: str) -> None:
    try:
        mutex.release(conn, key, holder)
    except RuleError:
        # 锁已被接管时不再二次释放，避免误删。
        pass


def confirm_intention(conn: sqlite3.Connection, *, token: str, operator: str = "") -> dict[str, Any]:
    """胜方点确认：唯一正式戳落定；败方意向作废并留争用痕（草案派裁决）。"""
    row = conn.execute("SELECT * FROM kettle_occupations WHERE token=?", (token,)).fetchone()
    if row is None:
        raise RuleError("釜占用令牌不存在，无法确认正式占用")
    if row["state"] == STATE_FORMAL:
        return _decorate(dict(row))
    if row["state"] == STATE_VOID:
        raise RuleError("该路意向已作废，败方不能再落正式占用戳")

    code = row["kettle_code"]
    op = operator or row["channel"]
    key, holder = _claim_confirm_lock(conn, code, op)
    reject_msg = ""
    formal_id = int(row["id"])
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            cur = conn.execute("SELECT * FROM kettle_occupations WHERE token=?", (token,)).fetchone()
            winners = conn.execute(
                "SELECT * FROM kettle_occupations WHERE kettle_code=? AND state=? ORDER BY id",
                (code, STATE_FORMAL),
            ).fetchall()
            now = _now()
            if winners:
                # 本路是败方：作废本路并留痕（胜方通常已在其确认事务里做过，这里幂等补记）
                winner = winners[0]
                conn.execute(
                    "UPDATE kettle_occupations SET state=?, voided_at=? WHERE id=? AND state=?",
                    (STATE_VOID, now, cur["id"], STATE_INTENT),
                )
                _insert_trace_if_absent(
                    conn,
                    kettle_code=code,
                    race_id=cur["race_id"],
                    winner=winner,
                    loser=cur,
                    detail="双路抢蒸煮釜占用：胜方已落唯一正式戳，败方整路意向作废",
                )
                conn.commit()
                reject_msg = (
                    f"蒸煮釜 {code} 已有胜方「{winner['channel']}」的唯一正式占用戳，"
                    "本路意向作废并留下争用痕"
                )
            else:
                conn.execute(
                    "UPDATE kettle_occupations SET state=?, is_winner=1, confirmed_at=? WHERE id=?",
                    (STATE_FORMAL, now, cur["id"]),
                )
                formal_id = int(cur["id"])
                others = conn.execute(
                    "SELECT * FROM kettle_occupations WHERE kettle_code=? AND state=? AND id<>?",
                    (code, STATE_INTENT, cur["id"]),
                ).fetchall()
                for other in others:
                    conn.execute(
                        "UPDATE kettle_occupations SET state=?, voided_at=? WHERE id=?",
                        (STATE_VOID, now, other["id"]),
                    )
                    _insert_trace_if_absent(
                        conn,
                        kettle_code=code,
                        race_id=other["race_id"] or cur["race_id"],
                        winner=cur,
                        loser=other,
                        detail="双路抢蒸煮釜占用：胜方确认落唯一正式戳，败方意向作废留争用痕",
                    )
                conn.commit()
        except Exception:
            conn.rollback()
            raise
    finally:
        _release_confirm_lock(conn, key, holder)

    if reject_msg:
        audit(conn, op, "kettle_contend", code, reject_msg)
        raise RuleError(reject_msg)
    audit(conn, op, "kettle_formal", token, f"{code}/{row['channel']}")
    return _decorate(
        dict(conn.execute("SELECT * FROM kettle_occupations WHERE id=?", (formal_id,)).fetchone())
    )


def kettle_board_one(conn: sqlite3.Connection, kettle_code: str) -> dict[str, Any]:
    """单釜看板：占用台账 + 锁/抢占 + 计时 + 阀位 + 三类假象标志的统一读模型。"""
    from backend import kettle_timer_flow, kettle_valve_flow

    k = kettle_row(conn, kettle_code)
    occs = list_occupations(conn, kettle_code=kettle_code)
    formal_rows = [o for o in occs if o["state"] == STATE_FORMAL]
    timer = kettle_timer_flow.timer_view(conn, kettle_code)
    valve = kettle_valve_flow.valve_view(conn, kettle_code)
    grabs = mutex.list_grabs(conn, lock_key=f"{GRAB_LOCK_PREFIX}:{kettle_code}")
    locks = [
        dict(r)
        for r in conn.execute("SELECT * FROM flow_locks ORDER BY lock_key").fetchall()
        if str(r["lock_key"]).endswith(f":{kettle_code}") and r["lock_key"].startswith("kettle-")
    ]
    return {
        "kettle_code": kettle_code,
        "name": k["name"],
        "status": k["status"],
        "capacity_l": k["capacity_l"],
        "note": k["note"],
        "formal": formal_rows[0] if formal_rows else None,
        "formal_count": len(formal_rows),
        "occupations": occs,
        "intentions": [o for o in occs if o["state"] == STATE_INTENT],
        "voided": [o for o in occs if o["state"] == STATE_VOID],
        "contentions": list_contentions(conn, kettle_code),
        "grabs": grabs,
        "locks": locks,
        "timer": timer,
        "valve": valve,
        "mirage": {
            "double_occupation_mirage": len(formal_rows) > 1,
            "timer_start_mirage": bool(timer.get("timer_start_mirage")),
            "valve_occupied_mirage": bool(valve.get("valve_occupied_mirage")),
        },
    }


def kettle_board_all(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [kettle_board_one(conn, k["kettle_code"]) for k in list_kettles(conn)]
