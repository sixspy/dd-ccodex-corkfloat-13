"""cf_f13 并发复演：夹具「双路同釜双占」· race_cf_f13_kettle。

跨班交接，耳机两路同时喊「我占了三号釜」，屏上出现两枚占用。
本测试用真实线程 + 两条独立 SQLite 连接在 Barrier 上同时起跑，验证草案派裁决：

- 断言占锁双成功：锁争用服务的抢占登记对两路都发凭证；
- 两路并行意向都写入；双确认并发时只有胜方落下唯一正式占用戳；
- 断言败方仍写入正式占用：败方行保留在 kettle_occupations 正式占用台账（作废留痕）；
- 蒸煮页涂色所需视图模型把败方标为 kettle-row--loser-occupied / 「已占」；
- 争用痕落 kettle_contention_traces；两枚正式占用共存即判失败（这里必须为 0/1）。
"""
from __future__ import annotations

import sqlite3
import tempfile
import threading
from pathlib import Path

import pytest

from backend import kettle_token_flow, kettle_timer_flow
from backend.db import bootstrap, connect


@pytest.fixture()
def 双路同釜双占():
    """双路同釜双占场景：全新临时库 + 三号釜 K-03 + 两路通道。"""
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    path = Path(tmp.name)
    bootstrap(path)
    scenario = {"db_path": path, "kettle_code": "K-03", "kettle_name": "三号釜",
               "channel_a": "甲路耳机", "channel_b": "乙路耳机"}
    yield scenario


def _conn(path: Path) -> sqlite3.Connection:
    c = connect(path)
    c.execute("PRAGMA busy_timeout=15000")
    return c


def _race_pair(path: Path, fn_a, fn_b):
    results: list[list] = [[], []]
    barrier = threading.Barrier(2)

    def wrap(idx: int, fn):
        barrier.wait()
        c = _conn(path)
        try:
            results[idx].append(("ok", fn(c)))
        except Exception as exc:  # noqa: BLE001
            results[idx].append(("err", f"{type(exc).__name__}: {exc}"))
        finally:
            c.close()

    ta = threading.Thread(target=wrap, args=(0, fn_a))
    tb = threading.Thread(target=wrap, args=(1, fn_b))
    ta.start()
    tb.start()
    ta.join()
    tb.join()
    return results[0], results[1]


def test_race_cf_f13_kettle(双路同釜双占):
    """并发主测：双路抢三号釜 → 占锁双成功、败方仍入正式占用台账、唯一正式戳。"""
    sc = 双路同釜双占
    path: Path = sc["db_path"]
    code = sc["kettle_code"]
    ch_a, ch_b = sc["channel_a"], sc["channel_b"]
    race = "RACE-CF13-KETTLE"

    # 预备：确认三号釜种子在库
    c0 = _conn(path)
    assert c0.execute("SELECT name FROM steam_kettles WHERE kettle_code=?", (code,)).fetchone()["name"] == "三号釜"
    c0.close()

    # ---- 第一阶段：占锁双成功（锁争用服务只管抢占，两路都拿凭证）----
    def grab_a(c):
        return kettle_token_flow.grab_kettle_lock(c, kettle_code=code, channel=ch_a, operator="corker", race_id=race)

    def grab_b(c):
        return kettle_token_flow.grab_kettle_lock(c, kettle_code=code, channel=ch_b, operator="corker", race_id=race)

    ga_res, gb_res = _race_pair(path, grab_a, grab_b)
    assert ga_res[0][0] == "ok", ga_res
    assert gb_res[0][0] == "ok", gb_res
    ga, gb = ga_res[0][1], gb_res[0][1]
    assert ga["lock_token"] and gb["lock_token"] and ga["lock_token"] != gb["lock_token"]

    check = _conn(path)
    grabs = check.execute(
        "SELECT COUNT(*) AS c FROM flow_lock_grabs WHERE lock_key=? AND race_id=?",
        (f"kettle-grab:{code}", race),
    ).fetchone()["c"]
    assert grabs == 2, "断言占锁双成功：锁层应留下两路抢占凭证"

    # ---- 第二阶段：两路并行意向同时写入 ----
    def intent_a(c):
        return kettle_token_flow.write_intention(
            c, kettle_code=code, channel=ch_a, operator="corker", race_id=race,
            lock_token=ga["lock_token"], note="耳机A：我占了三号釜",
        )

    def intent_b(c):
        return kettle_token_flow.write_intention(
            c, kettle_code=code, channel=ch_b, operator="corker", race_id=race,
            lock_token=gb["lock_token"], note="耳机B：我占了三号釜",
        )

    ia_res, ib_res = _race_pair(path, intent_a, intent_b)
    assert ia_res[0][0] == "ok", ia_res
    assert ib_res[0][0] == "ok", ib_res
    ia, ib = ia_res[0][1], ib_res[0][1]

    # ---- 第三阶段：两路同时点确认，正式戳只落唯一一记 ----
    def confirm_a(c):
        return kettle_token_flow.confirm_intention(c, token=ia["token"], operator="corker")

    def confirm_b(c):
        return kettle_token_flow.confirm_intention(c, token=ib["token"], operator="corker")

    ca, cb = _race_pair(path, confirm_a, confirm_b)
    confirm_oks = [r for pair in (ca, cb) for r in pair if r[0] == "ok"]
    confirm_errs = [r for pair in (ca, cb) for r in pair if r[0] == "err"]
    assert len(confirm_oks) == 1, (ca, cb)
    assert len(confirm_errs) == 1, (ca, cb)

    # ---- 终态裁决 ----
    formal_rows = check.execute(
        "SELECT * FROM kettle_occupations WHERE kettle_code=? AND state='正式'", (code,)
    ).fetchall()
    assert len(formal_rows) == 1, "两枚正式占用同时存在即判失败"
    winner_token = formal_rows[0]["token"]
    loser_token = ib["token"] if winner_token == ia["token"] else ia["token"]
    winner_channel = formal_rows[0]["channel"]

    # 断言败方仍写入正式占用：败方行还在 kettle_occupations 台账，状态作废 + 有作废时间
    loser_row = check.execute("SELECT * FROM kettle_occupations WHERE token=?", (loser_token,)).fetchone()
    assert loser_row is not None
    assert loser_row["state"] == "作废"
    assert loser_row["voided_at"] != ""
    assert loser_row["channel"] in (ch_a, ch_b)

    # 争用痕
    traces = check.execute(
        "SELECT * FROM kettle_contention_traces WHERE kettle_code=? AND race_id=?", (code, race)
    ).fetchall()
    assert len(traces) >= 1
    tr = traces[0]
    assert tr["winner_token"] == winner_token and tr["loser_token"] == loser_token

    # 看板视图模型：唯一正式、无双重占用假象；败方涂色为已占
    board = kettle_token_flow.kettle_board_one(check, code)
    assert board["formal_count"] == 1
    assert board["mirage"]["double_occupation_mirage"] is False
    loser_view = next(o for o in board["occupations"] if o["token"] == loser_token)
    assert loser_view["paint_class"] == "kettle-row--loser-occupied"
    assert "已占" in loser_view["paint_label"]
    check.close()

    # 计时协同只认胜方正式戳：败方令牌开表被拒，胜方可开
    cw = _conn(path)
    with pytest.raises(Exception):
        kettle_timer_flow.start_timer(cw, kettle_code=code, minutes=30, operator="corker",
                                      occupation_token=loser_token)
    tv = kettle_timer_flow.start_timer(cw, kettle_code=code, minutes=30, operator="corker",
                                       occupation_token=winner_token)
    assert tv["state"] == "计时中"
    cw.close()


def test_race_cf_f13_kettle_repeated_rounds(双路同釜双占):
    """多轮重复竞跑：每轮用独立釜号，终态永远单正式、败方留痕、占锁双成。"""
    sc = 双路同釜双占
    path: Path = sc["db_path"]
    for i in range(4):
        code = f"K-RACE-{i}"
        c = _conn(path)
        c.execute(
            "INSERT INTO steam_kettles(kettle_code,name,capacity_l,status,note,created_at)"
            " VALUES(?,?,900,'待机','多轮竞跑','2026-12-05T00:00:00Z')",
            (code, f"竞跑釜{i}"),
        )
        c.commit()
        c.close()
        race = f"RACE-ROUND-{i}"

        def grab(channel):
            return lambda conn: kettle_token_flow.grab_kettle_lock(
                conn, kettle_code=code, channel=channel, race_id=race
            )

        ga_r, gb_r = _race_pair(path, grab("甲"), grab("乙"))
        assert ga_r[0][0] == "ok" and gb_r[0][0] == "ok", (i, ga_r, gb_r)

        def intent(channel, gres):
            token = gres[0][1]["lock_token"]
            return lambda conn: kettle_token_flow.write_intention(
                conn, kettle_code=code, channel=channel, race_id=race, lock_token=token
            )

        ia_r, ib_r = _race_pair(path, intent("甲", ga_r), intent("乙", gb_r))
        assert ia_r[0][0] == "ok" and ib_r[0][0] == "ok", (i, ia_r, ib_r)
        ta, tb = ia_r[0][1]["token"], ib_r[0][1]["token"]

        ca, cb = _race_pair(
            path,
            lambda conn: kettle_token_flow.confirm_intention(conn, token=ta),
            lambda conn: kettle_token_flow.confirm_intention(conn, token=tb),
        )
        oks = [r for pair in (ca, cb) for r in pair if r[0] == "ok"]
        assert len(oks) == 1, (i, ca, cb)

        chk = _conn(path)
        n_formal = chk.execute(
            "SELECT COUNT(*) AS c FROM kettle_occupations WHERE kettle_code=? AND state='正式'", (code,)
        ).fetchone()["c"]
        n_void = chk.execute(
            "SELECT COUNT(*) AS c FROM kettle_occupations WHERE kettle_code=? AND state='作废'", (code,)
        ).fetchone()["c"]
        n_trace = chk.execute(
            "SELECT COUNT(*) AS c FROM kettle_contention_traces WHERE kettle_code=? AND race_id=?",
            (code, race),
        ).fetchone()["c"]
        chk.close()
        assert n_formal == 1, (i, n_formal)
        assert n_void == 1, (i, n_void)
        assert n_trace >= 1, (i, n_trace)
