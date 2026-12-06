"""批次写锁与釜抢占登记：冲坯 / 浮选槽 / 垛位 / 蒸煮釜争用。

两类锁语义分开，corkfloat-13 起蒸煮釜占用把它们组合使用：

- ``acquire`` / ``release``：**排他临界锁**（flow_locks）。单条条件 UPSERT
  完成「占 / 刷 / 接管过期租约」，SQLite 写锁保证跨连接不双占；持有人不是
  自己且租约未过期时更新跳过，读回旧持有人即拒绝。正式占用戳确认、计时开表、
  阀位认领等裁决临界区用它串行化。
- ``grab_record``：**抢占登记**（flow_lock_grabs）。蒸煮釜占锁只管抢占——
  两路同时喊占三号釜时，每一路都要拿到一枚唯一占锁凭证（lock_token），
  锁层不否决第二路；「谁是唯一正式占用」由 kettle_token_flow 的正式戳
  部分唯一索引与裁决事务负责。
"""
from __future__ import annotations

import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

from backend.rules import RuleError

LEASE_SECONDS = 30


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now_dt() -> datetime:
    return datetime.now(timezone.utc)


def _expired(since: str, lease_seconds: int) -> bool:
    try:
        stamp = datetime.strptime(since, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return True
    return _now_dt() - stamp > timedelta(seconds=lease_seconds)


def acquire(
    conn: sqlite3.Connection,
    lock_key: str,
    holder: str,
    note: str = "",
    *,
    lease_seconds: int = LEASE_SECONDS,
) -> dict:
    """原子占排他锁。

    条件 UPSERT：仅当锁不存在、持有人就是自己（续租/重入）或旧租约已过期时
    才写入；否则语句影响 0 行，随后读回的持有人不是自己即抛 RuleError。
    """
    stale_before = (_now_dt() - timedelta(seconds=lease_seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute(
        """
        INSERT INTO flow_locks(lock_key, holder, note, since)
        VALUES(?,?,?,?)
        ON CONFLICT(lock_key) DO UPDATE SET
          holder=excluded.holder, note=excluded.note, since=excluded.since
        WHERE flow_locks.holder = excluded.holder OR flow_locks.since <= ?
        """,
        (lock_key, holder, note, _now(), stale_before),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM flow_locks WHERE lock_key=?", (lock_key,)).fetchone()
    if row is None or row["holder"] != holder:
        other = row["holder"] if row else "他人"
        raise RuleError(f"锁已被 {other} 占用")
    return dict(row)


def release(conn: sqlite3.Connection, lock_key: str, holder: str) -> None:
    row = conn.execute("SELECT * FROM flow_locks WHERE lock_key=?", (lock_key,)).fetchone()
    if not row:
        return
    if row["holder"] != holder:
        raise RuleError("无权释放他人持有的锁")
    conn.execute("DELETE FROM flow_locks WHERE lock_key=?", (lock_key,))
    conn.commit()


def list_locks(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM flow_locks ORDER BY lock_key")]


def touch(conn: sqlite3.Connection, lock_key: str, holder: str) -> None:
    """续租：仅持有人可刷新时间戳。"""
    row = conn.execute("SELECT * FROM flow_locks WHERE lock_key=?", (lock_key,)).fetchone()
    if not row:
        raise RuleError("锁不存在")
    if row["holder"] != holder:
        raise RuleError("非持有人无法续租")
    conn.execute("UPDATE flow_locks SET since=? WHERE lock_key=?", (_now(), lock_key))
    conn.commit()


def grab_record(
    conn: sqlite3.Connection,
    lock_key: str,
    holder: str,
    note: str = "",
    *,
    channel: str = "",
    race_id: str = "",
) -> dict:
    """抢占登记：每一路抢占都落一条凭证，互不否决（釜占锁只管抢占）。

    返回带唯一 ``lock_token`` 的登记记录；并发下 ``lock_token`` 由随机串
    保证不冲突，写入即提交，供占用意向行回链。
    """
    lock_token = f"LOCK-{lock_key.replace(':', '-')}-{secrets.token_hex(8)}"
    ts = _now()
    conn.execute(
        """
        INSERT INTO flow_lock_grabs(lock_key, holder, channel, race_id, lock_token, note, grabbed_at)
        VALUES(?,?,?,?,?,?,?)
        """,
        (lock_key, holder, channel, race_id, lock_token, note, ts),
    )
    conn.commit()
    return {
        "ok": True,
        "lock_key": lock_key,
        "holder": holder,
        "channel": channel,
        "race_id": race_id,
        "lock_token": lock_token,
        "note": note,
        "grabbed_at": ts,
    }


def list_grabs(conn: sqlite3.Connection, lock_key: str | None = None) -> list[dict]:
    if lock_key:
        rows = conn.execute(
            "SELECT * FROM flow_lock_grabs WHERE lock_key=? ORDER BY id", (lock_key,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM flow_lock_grabs ORDER BY id DESC LIMIT 200").fetchall()
    return [dict(r) for r in rows]
