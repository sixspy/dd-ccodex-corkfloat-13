"""race_cf_f13_kettle · 双路同釜双占争用复演（corkfloat-13）。

用法：
    python scripts/race_cf_f13_kettle.py [--db PATH] [--rounds N]

每轮在两条独立 SQLite 连接上以 Barrier 同时起跑，复演跨班交接
「两路同时喊占三号釜、屏上两枚占用」：
1. 占锁双成功——锁争用服务的抢占登记对两路各发唯一 lock_token；
2. 两路并行意向都写入 kettle_occupations；
3. 双确认并发——只有胜方落下唯一一记正式占用戳，败方作废并留争用痕；
4. 终态不变量：同釜正式戳恰 1 枚、败方行仍在正式占用台账、争用痕 ≥1。

退码 0 表示全部轮次单成且无双重正式；非 0 打印失败轮次与证据。
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend import kettle_token_flow, kettle_timer_flow  # noqa: E402
from backend.db import bootstrap, connect  # noqa: E402

KETTLE_CODE = "K-03"
CH_A = "甲路耳机"
CH_B = "乙路耳机"


def _conn(path: Path) -> sqlite3.Connection:
    c = connect(path)
    c.execute("PRAGMA busy_timeout=15000")
    return c


def _race_pair(path: Path, fn_a, fn_b):
    out: list[list[tuple[str, object]]] = [[], []]
    barrier = threading.Barrier(2)

    def wrap(idx: int, fn) -> None:
        barrier.wait()
        c = _conn(path)
        try:
            out[idx].append(("ok", fn(c)))
        except Exception as exc:  # noqa: BLE001 - 记录拒绝与竞争结果
            out[idx].append(("err", f"{type(exc).__name__}: {exc}"))
        finally:
            c.close()

    ta = threading.Thread(target=wrap, args=(0, fn_a))
    tb = threading.Thread(target=wrap, args=(1, fn_b))
    ta.start()
    tb.start()
    ta.join()
    tb.join()
    return out[0], out[1]


def _ok(pair) -> list[object]:
    return [payload for status, payload in pair if status == "ok"]


def race_cf_f13_kettle_round(path: Path, tag: str, kettle_code: str = KETTLE_CODE) -> list[str]:
    """单轮双路抢同一釜；返回问题列表（空 = 通过）。

    每轮使用独立釜号（首轮默认故事釜 K-03 三号釜，压测轮用 K-Rxx），
    避免上一轮的正式戳/计时行污染本轮裁决。
    """
    problems: list[str] = []
    race = f"RACE-CF13-SCRIPT-{tag}"

    # 确保本轮釜存在（种子库通常已有 K-03；自定义 db 时 bootstrap 已导种子）
    c = _conn(path)
    c.execute(
        """
        INSERT INTO steam_kettles(kettle_code,name,capacity_l,status,note,created_at)
        VALUES(?,?,900,'待机','双路同釜双占脚本','2026-12-05T00:00:00Z')
        ON CONFLICT(kettle_code) DO UPDATE SET name=excluded.name
        """,
        (kettle_code, "三号釜" if kettle_code == KETTLE_CODE else f"竞演釜-{tag}"),
    )
    c.commit()
    c.close()

    # 阶段一：占锁双成功
    ga_pair = _race_pair(
        path,
        lambda conn: kettle_token_flow.grab_kettle_lock(
            conn, kettle_code=kettle_code, channel=CH_A, operator="corker", race_id=race
        ),
        lambda conn: kettle_token_flow.grab_kettle_lock(
            conn, kettle_code=kettle_code, channel=CH_B, operator="corker", race_id=race
        ),
    )
    ga_all = ga_pair[0] + ga_pair[1]
    if len(_ok(ga_all)) != 2:
        problems.append(f"占锁应双成功，实得 {ga_all}")
        return problems
    grabs = [p for _, p in ga_all]
    if grabs[0]["lock_token"] == grabs[1]["lock_token"]:
        problems.append("两路占锁凭证不应相同")

    # 阶段二：并行意向
    ia_pair = _race_pair(
        path,
        lambda conn: kettle_token_flow.write_intention(
            conn, kettle_code=kettle_code, channel=CH_A, operator="corker",
            race_id=race, lock_token=grabs[0]["lock_token"],
        ),
        lambda conn: kettle_token_flow.write_intention(
            conn, kettle_code=kettle_code, channel=CH_B, operator="corker",
            race_id=race, lock_token=grabs[1]["lock_token"],
        ),
    )
    if len(_ok(ia_pair[0] + ia_pair[1])) != 2:
        problems.append(f"两路并行意向都应写入，实得 {ia_pair}")
        return problems
    ia = _ok(ia_pair[0])[0]
    ib = _ok(ia_pair[1])[0]

    # 阶段三：双确认并发，唯一正式戳
    ca_pair = _race_pair(
        path,
        lambda conn: kettle_token_flow.confirm_intention(conn, token=ia["token"], operator="corker"),
        lambda conn: kettle_token_flow.confirm_intention(conn, token=ib["token"], operator="corker"),
    )
    confirm_ok = _ok(ca_pair[0] + ca_pair[1])
    if len(confirm_ok) != 1:
        problems.append(f"双确认应单成，实得 {ca_pair}")

    chk = _conn(path)
    formal = chk.execute(
        "SELECT * FROM kettle_occupations WHERE kettle_code=? AND state='正式' ORDER BY id",
        (kettle_code,),
    ).fetchall()
    if len(formal) != 1:
        problems.append(f"正式占用戳数={len(formal)}，应恰为 1（两枚正式共存即判失败）")
    winner_token = formal[0]["token"] if formal else ""
    loser_token = ib["token"] if winner_token == ia["token"] else ia["token"]
    loser = chk.execute(
        "SELECT * FROM kettle_occupations WHERE token=?", (loser_token,)
    ).fetchone()
    if loser is None:
        problems.append("断言败方仍写入正式占用：败方台账行缺失")
    elif loser["state"] != "作废" or not loser["voided_at"]:
        problems.append(f"败方应作废并留时间戳，实得 state={loser['state']}")
    traces = chk.execute(
        "SELECT COUNT(*) AS c FROM kettle_contention_traces WHERE kettle_code=? AND race_id=?",
        (kettle_code, race),
    ).fetchone()["c"]
    if traces < 1:
        problems.append("缺少争用痕 kettle_contention_traces")

    # 计时门禁：败方令牌不可开表，胜方可开
    if loser_token:
        try:
            kettle_timer_flow.start_timer(
                chk, kettle_code=kettle_code, minutes=30, operator="script",
                occupation_token=loser_token,
            )
            problems.append("败方令牌竟能开启计时（计时可开假象穿透）")
        except Exception:  # noqa: BLE001 - 预期拒绝
            pass
    if winner_token:
        try:
            tv = kettle_timer_flow.start_timer(
                chk, kettle_code=kettle_code, minutes=30, operator="script",
                occupation_token=winner_token,
            )
            if tv["state"] != "计时中":
                problems.append(f"胜方开计时状态异常：{tv['state']}")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"胜方正式戳开计时被拒：{exc}")
    chk.close()
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description="cf_f13 双路同釜双占争用复演")
    ap.add_argument("--db", default="")
    ap.add_argument("--rounds", type=int, default=5)
    args = ap.parse_args()

    if args.db:
        path = Path(args.db)
    else:
        tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        tmp.close()
        path = Path(tmp.name)
    os.environ["CORKFLOAT_DB"] = str(path)
    bootstrap(path)

    failures: list[str] = []
    for i in range(args.rounds):
        # 首轮复演故事釜三号釜 K-03；压测轮各用独立釜，避免跨轮状态污染。
        code = KETTLE_CODE if i == 0 else f"K-R{i:02d}"
        failures += [f"[r{i} {code}] {p}" for p in race_cf_f13_kettle_round(path, f"{i}", code)]

    if failures:
        print("FAIL_RACE_CF_F13_KETTLE")
        for f in failures:
            print(" -", f)
        return 1
    print(f"PASS_RACE_CF_F13_KETTLE rounds={args.rounds} db={path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
