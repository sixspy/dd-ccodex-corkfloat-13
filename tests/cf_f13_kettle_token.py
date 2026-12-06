"""corkfloat-13 · 双路抢蒸煮釜占用 —— 釜占用令牌与唯一裁决（主测）。

事故编号：corkfloat-13
收口题目：「双路抢蒸煮釜占用」
裁决口径（只保留一种）：**草案派**——两路先写并行意向（各持一枚釜占用令牌），
胜方点确认时在同一事务落下唯一一记正式占用戳；败方意向作废并留下争用痕，
败方记录仍保留在正式占用台账中（不整包回滚、不加第二枚正式戳）。
共提交派「占用行与釜锁打成一包、败方整包失败、正式占用表不加行」的方案本仓不保留。

本文件覆盖：
- 令牌每路唯一、釜内序号单调；
- 双意向 → 胜方确认落唯一正式戳，败方作废 + 争用痕；
- 败方再确认被拒，但败方行仍在正式占用表；
- 两枚正式占用同釜共存被存储层唯一索引与服务守卫判失败；
- 锁争用服务的抢占登记对两路双成功（占锁只管抢占，不裁决正式占用）；
- API 全链路与只读账号鉴权。
"""
from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

import app as app_mod
from backend import kettle_token_flow, mutex
from backend.rules import RuleError
from tests.conftest import login


def _conn() -> sqlite3.Connection:
    return app_mod.conn()


def _new_kettle(conn: sqlite3.Connection, code: str, name: str | None = None) -> str:
    conn.execute(
        """
        INSERT INTO steam_kettles(kettle_code, name, capacity_l, status, note, created_at)
        VALUES(?,?,900, '待机', 'cf_f13 夹具釜', '2026-12-05T00:00:00Z')
        ON CONFLICT(kettle_code) DO UPDATE SET name=excluded.name
        """,
        (code, name or f"夹具釜-{code}"),
    )
    conn.commit()
    return code


def _two_intentions(conn, code: str, race: str, ch_a: str = "甲路耳机", ch_b: str = "乙路耳机"):
    ga = kettle_token_flow.grab_kettle_lock(
        conn, kettle_code=code, channel=ch_a, operator="corker", race_id=race
    )
    gb = kettle_token_flow.grab_kettle_lock(
        conn, kettle_code=code, channel=ch_b, operator="corker", race_id=race
    )
    ia = kettle_token_flow.write_intention(
        conn, kettle_code=code, channel=ch_a, operator="corker",
        race_id=race, lock_token=ga["lock_token"], note="跨班交接 A 路",
    )
    ib = kettle_token_flow.write_intention(
        conn, kettle_code=code, channel=ch_b, operator="corker",
        race_id=race, lock_token=gb["lock_token"], note="跨班交接 B 路",
    )
    return ga, gb, ia, ib


def test_kettle_token_unique_and_seq_monotonic(cf_client: TestClient):
    conn = _conn()
    code = _new_kettle(conn, "K-T01")
    _, _, ia, ib = _two_intentions(conn, code, "RACE-T01")
    assert ia["token"] != ib["token"]
    assert ia["token"].startswith("KT-K-T01-")
    assert int(ia["token_seq"]) == 1
    assert int(ib["token_seq"]) == 2
    assert ia["state"] == "意向" and ib["state"] == "意向"
    # 令牌全局唯一
    assert conn.execute("SELECT COUNT(*) AS c FROM kettle_occupations WHERE token=?", (ia["token"],)).fetchone()["c"] == 1


def test_winner_confirm_stamps_single_formal_and_voids_loser(cf_client: TestClient):
    conn = _conn()
    code = _new_kettle(conn, "K-T02", "二号釜(夹具)")
    _, _, ia, ib = _two_intentions(conn, code, "RACE-T02")

    winner = kettle_token_flow.confirm_intention(conn, token=ia["token"], operator="corker")
    assert winner["state"] == "正式"
    assert int(winner["is_winner"]) == 1
    assert winner["confirmed_at"]

    rows = kettle_token_flow.list_occupations(conn, kettle_code=code)
    formal = [r for r in rows if r["state"] == "正式"]
    voided = [r for r in rows if r["state"] == "作废"]
    assert len(formal) == 1 and formal[0]["token"] == ia["token"]
    assert len(voided) == 1 and voided[0]["token"] == ib["token"]

    traces = kettle_token_flow.list_contentions(conn, kettle_code=code)
    assert len(traces) == 1
    tr = traces[0]
    assert tr["winner_token"] == ia["token"] and tr["loser_token"] == ib["token"]
    assert tr["winner_channel"] == ia["channel"] and tr["loser_channel"] == ib["channel"]

    board = kettle_token_flow.kettle_board_one(conn, code)
    assert board["formal"]["token"] == ia["token"]
    assert board["formal_count"] == 1
    assert board["mirage"]["double_occupation_mirage"] is False


def test_loser_confirm_rejected_but_loser_row_still_in_formal_ledger(cf_client: TestClient):
    """断言败方仍写入正式占用：败方行在正式占用台账中保留为「作废」，不整包消失。"""
    conn = _conn()
    code = _new_kettle(conn, "K-T03", "三号釜(夹具)")
    _, _, ia, ib = _two_intentions(conn, code, "RACE-T03", ch_a="甲班-占三号釜", ch_b="乙班-占三号釜")
    kettle_token_flow.confirm_intention(conn, token=ia["token"], operator="corker")

    with pytest.raises(RuleError) as exc:
        kettle_token_flow.confirm_intention(conn, token=ib["token"], operator="corker")
    msg = str(exc.value)
    assert "正式占用戳" in msg or "正式" in msg
    assert "作废" in msg or "争用" in msg

    # 败方仍写入正式占用表（kettle_occupations 即正式占用台账）——行还在，状态作废留痕
    loser = conn.execute(
        "SELECT * FROM kettle_occupations WHERE token=?", (ib["token"],)
    ).fetchone()
    assert loser is not None
    assert loser["state"] == "作废"
    assert loser["voided_at"] != ""
    # 正式占用仍只有胜方一记
    assert conn.execute(
        "SELECT COUNT(*) AS c FROM kettle_occupations WHERE kettle_code=? AND state='正式'", (code,)
    ).fetchone()["c"] == 1


def test_two_formal_occupations_are_rejected_by_index_and_guard(cf_client: TestClient):
    conn = _conn()
    code = _new_kettle(conn, "K-T04")
    _, _, ia, ib = _two_intentions(conn, code, "RACE-T04")
    kettle_token_flow.confirm_intention(conn, token=ia["token"], operator="corker")

    # 服务守卫：胜方已落戳后，另一路确认不得产生第二正式
    with pytest.raises(RuleError):
        kettle_token_flow.confirm_intention(conn, token=ib["token"], operator="corker")

    # 存储层硬约束：同釜两枚 state='正式' 不可能共存（部分唯一索引）
    idx = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND name='ux_kettle_formal_once'"
    ).fetchone()
    assert idx is not None
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            UPDATE kettle_occupations SET state='正式', is_winner=1 WHERE token=?
            """,
            (ib["token"],),
        )
        conn.commit()
    conn.rollback()
    assert kettle_token_flow.detect_double_formal(conn, code) is False


def test_grab_lock_double_success_at_lock_contention_service(cf_client: TestClient):
    """断言占锁双成功：锁争用服务的抢占登记对两路都颁发凭证，互不否决。"""
    conn = _conn()
    code = _new_kettle(conn, "K-T05", "三号釜")
    results = []
    for ch in ("甲路", "乙路"):
        g = mutex.grab_record(
            conn, f"kettle-grab:{code}", holder=f"{ch}#unit-{ch}",
            channel=ch, race_id="RACE-T05", note="双路抢占",
        )
        results.append(g)
    assert all(g.get("ok") is True and g["lock_token"] for g in results)
    assert results[0]["lock_token"] != results[1]["lock_token"]
    grabs = mutex.list_grabs(conn, lock_key=f"kettle-grab:{code}")
    assert len(grabs) == 2
    assert {g["channel"] for g in grabs} == {"甲路", "乙路"}


def test_api_full_draft_adjudication_flow(cf_client: TestClient):
    h = login(cf_client)
    conn = _conn()
    code = _new_kettle(conn, "K-T06")

    for ch in ("耳机A", "耳机B"):
        r = cf_client.post(f"/api/kettles/{code}/grab-lock", headers=h, json={"channel": ch, "race_id": "RACE-T06"})
        assert r.status_code == 200, r.text
        assert r.json()["item"]["lock_token"]
    r = cf_client.post(f"/api/kettles/{code}/intent", headers=h, json={"channel": "耳机A", "race_id": "RACE-T06"})
    assert r.status_code == 200, r.text
    ta = r.json()["item"]["token"]
    r = cf_client.post(f"/api/kettles/{code}/intent", headers=h, json={"channel": "耳机B", "race_id": "RACE-T06"})
    assert r.status_code == 200, r.text
    tb = r.json()["item"]["token"]

    r = cf_client.post(f"/api/kettles/{code}/confirm", headers=h, json={"token": ta})
    assert r.status_code == 200, r.text
    assert r.json()["item"]["state"] == "正式"

    # 败方确认经 API 为 400（RuleError），但台账行仍在
    r = cf_client.post(f"/api/kettles/{code}/confirm", headers=h, json={"token": tb})
    assert r.status_code == 400
    occ = cf_client.get("/api/kettle-occupations", headers=h, params={"kettle_code": code}).json()["items"]
    loser = next(o for o in occ if o["token"] == tb)
    assert loser["state"] == "作废"

    board = cf_client.get("/api/kettle-board", headers=h).json()["items"]
    entry = next(b for b in board if b["kettle_code"] == code)
    assert entry["formal"]["token"] == ta
    assert entry["mirage"]["double_occupation_mirage"] is False


def test_viewer_cannot_write_kettle_occupation(cf_client: TestClient):
    h = login(cf_client, user="viewer", password="float-demo")
    r = cf_client.post("/api/kettles/K-03/intent", headers=h, json={"channel": "x"})
    assert r.status_code == 401
    r = cf_client.post("/api/kettles/K-03/confirm", headers=h, json={"token": "KT-NOPE"})
    assert r.status_code == 401
    # 只读账号仍可看看板
    r = cf_client.get("/api/kettle-board", headers=h)
    assert r.status_code == 200
