"""cf_f13 幻象红测：双占假象 / 计时可开假象 / 阀位已占假象，各测各的红。

每张假象都先在「正常草案裁决」下证明不误报，再人为把主态/凭证漂移成假象，
断言读模型的 ``*_mirage`` 报红且安全门禁不被穿透。

页面顺序（题面指定）：占用页 → 蒸煮页 → 阀位页 → 总览页 → 登录页。
前端无浏览器测试栈，沿用本仓 cf_f11 的做法：拉取静态源码断言涂色/门禁标记，
并用同一套看板视图模型断言「蒸煮页把败方涂成已占」的数据来源。
"""
from __future__ import annotations

import sqlite3

import app as app_mod
from backend import kettle_token_flow, kettle_timer_flow, kettle_valve_flow
from tests.conftest import login


def _conn() -> sqlite3.Connection:
    return app_mod.conn()


def _kettle(conn: sqlite3.Connection, code: str, name: str = "假象釜") -> str:
    conn.execute(
        """
        INSERT INTO steam_kettles(kettle_code, name, capacity_l, status, note, created_at)
        VALUES(?,?,900, '待机', 'cf_f13 幻象夹具', '2026-12-05T00:00:00Z')
        ON CONFLICT(kettle_code) DO UPDATE SET name=excluded.name
        """,
        (code, name),
    )
    conn.commit()
    return code


def _race_to_winner(conn, code: str, race: str, ch_a: str = "甲路", ch_b: str = "乙路"):
    """两路并行意向 → 甲路确认落唯一正式戳；返回 (winner, loser) 行。"""
    ia = kettle_token_flow.write_intention(
        conn, kettle_code=code, channel=ch_a, operator="corker", race_id=race
    )
    ib = kettle_token_flow.write_intention(
        conn, kettle_code=code, channel=ch_b, operator="corker", race_id=race
    )
    winner = kettle_token_flow.confirm_intention(conn, token=ia["token"], operator="corker")
    loser = conn.execute("SELECT * FROM kettle_occupations WHERE token=?", (ib["token"],)).fetchone()
    return winner, dict(loser)


# ---------------------------------------------------------------- 双占假象
def test_double_occupation_mirage_two_intentions_not_two_formal(cf_client):
    """两路并行意向阶段：屏上可有两枚意向，但正式占用戳必须为零，不得渲染成两枚正式占用。"""
    h = login(cf_client)
    conn = _conn()
    code = _kettle(conn, "K-MIR-DBL", "双占假象釜")

    kettle_token_flow.write_intention(conn, kettle_code=code, channel="甲路", race_id="MIR-DBL")
    kettle_token_flow.write_intention(conn, kettle_code=code, channel="乙路", race_id="MIR-DBL")

    r = cf_client.get(f"/api/kettles/{code}/board", headers=h)
    assert r.status_code == 200, r.text
    board = r.json()["data"]
    assert board["formal"] is None
    assert board["formal_count"] == 0
    assert len(board["occupations"]) == 2
    assert board["mirage"]["double_occupation_mirage"] is False
    # 看板列表接口同样口径
    items = cf_client.get("/api/kettle-board", headers=h).json()["items"]
    entry = next(b for b in items if b["kettle_code"] == code)
    assert entry["formal_count"] == 0 and entry["mirage"]["double_occupation_mirage"] is False


def test_double_occupation_mirage_flags_when_two_formal_drift(cf_client):
    """人为绕过唯一索引造出两枚正式占用 → 双占假象必须报红（两枚正式同时存在即判失败）。"""
    conn = _conn()
    code = _kettle(conn, "K-MIR-DBL2", "双占漂移釜")
    _, loser = _race_to_winner(conn, code, "MIR-DBL2")

    # 测试专用：拆掉部分唯一索引，模拟脏数据双正式
    conn.execute("DROP INDEX IF EXISTS ux_kettle_formal_once")
    conn.execute(
        "UPDATE kettle_occupations SET state='正式', is_winner=1 WHERE token=?",
        (loser["token"],),
    )
    conn.commit()
    try:
        assert kettle_token_flow.detect_double_formal(conn, code) is True
        board = kettle_token_flow.kettle_board_one(conn, code)
        assert board["mirage"]["double_occupation_mirage"] is True
    finally:
        # 恢复存储层硬约束（重新建索引时脏数据会让建索引失败，先清回作废）
        conn.execute("UPDATE kettle_occupations SET state='作废', is_winner=0 WHERE token=?", (loser["token"],))
        conn.commit()
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS ux_kettle_formal_once
            ON kettle_occupations(kettle_code) WHERE state='正式'
            """
        )
        conn.commit()


# ---------------------------------------------------------------- 计时可开假象
def test_timer_cannot_start_without_unique_formal_occupation(cf_client):
    """计时协同：只有并行意向/败方记录时，计时不得开（计时可开假象红测）。"""
    h = login(cf_client)
    conn = _conn()
    code = _kettle(conn, "K-MIR-TMR", "计时假象釜")

    view = kettle_timer_flow.timer_view(conn, code)
    assert view["can_start"] is False
    assert view["timer_start_mirage"] is False

    r = cf_client.post(f"/api/kettles/{code}/timer/start", headers=h, json={"minutes": 45})
    assert r.status_code == 400
    assert "正式占用" in r.json()["error"]

    # 两路意向都在、但无人落正式戳 → 仍不可开表
    kettle_token_flow.write_intention(conn, kettle_code=code, channel="甲路", race_id="MIR-TMR")
    kettle_token_flow.write_intention(conn, kettle_code=code, channel="乙路", race_id="MIR-TMR")
    r = cf_client.post(f"/api/kettles/{code}/timer/start", headers=h, json={"minutes": 45})
    assert r.status_code == 400
    assert "正式占用" in r.json()["error"]
    assert conn.execute("SELECT COUNT(*) AS c FROM kettle_timers WHERE kettle_code=?", (code,)).fetchone()["c"] == 0


def test_timer_mirage_flags_when_timer_hangs_on_loser_token(cf_client):
    """胜方落戳后计时可开；计时凭证漂移到败方作废令牌 → 计时可开假象报红。"""
    h = login(cf_client)
    conn = _conn()
    code = _kettle(conn, "K-MIR-TMR2", "计时漂移釜")
    winner, loser = _race_to_winner(conn, code, "MIR-TMR2")

    tv = kettle_timer_flow.start_timer(
        conn, kettle_code=code, minutes=30, operator="corker",
        occupation_token=winner["token"], batch_code="ST-MIR-TMR2",
    )
    assert tv["state"] == "计时中" and tv["can_start"] is False
    assert tv["timer_start_mirage"] is False

    r = cf_client.get(f"/api/kettles/{code}/timer", headers=h)
    assert r.status_code == 200 and r.json()["data"]["state"] == "计时中"

    # 漂移：计时挂到败方作废令牌上（账实不符 → 计时可开假象）
    conn.execute("UPDATE kettle_timers SET occupation_token=? WHERE kettle_code=?", (loser["token"], code))
    conn.commit()
    drifted = kettle_timer_flow.timer_view(conn, code)
    assert drifted["timer_start_mirage"] is True
    assert "正式占用戳" in drifted["mirage_reason"]

    # 停表仍可用
    stopped = kettle_timer_flow.stop_timer(conn, kettle_code=code, operator="corker")
    assert stopped["state"] == "已停止"


# ---------------------------------------------------------------- 阀位已占假象
def test_valve_not_occupied_by_intentions_or_loser(cf_client):
    """阀位服务：意向/抢占锁/败方令牌都不得把阀位涂成已占（阀位已占假象红测）。"""
    h = login(cf_client)
    conn = _conn()
    code = _kettle(conn, "K-MIR-VLV", "阀位假象釜")

    v = kettle_valve_flow.valve_view(conn, code)
    assert v["occupied"] is False
    assert v["valve_occupied_mirage"] is False

    kettle_token_flow.grab_kettle_lock(conn, kettle_code=code, channel="甲路", race_id="MIR-VLV")
    kettle_token_flow.write_intention(conn, kettle_code=code, channel="甲路", race_id="MIR-VLV")
    kettle_token_flow.write_intention(conn, kettle_code=code, channel="乙路", race_id="MIR-VLV")

    r = cf_client.get(f"/api/kettles/{code}/valve", headers=h)
    assert r.status_code == 200, r.text
    v2 = r.json()["data"]
    assert v2["occupied"] is False
    assert v2["valve_occupied_mirage"] is False

    # 人为把阀位认领凭证漂移到另一釜裁决产生的败方令牌 → 阀位已占假象报红
    _kettle(conn, "K-MIR-VLV2", "阀位凭证来源釜")
    _winner_setup, loser_setup = _race_to_winner(conn, "K-MIR-VLV2", "MIR-VLV-SETUP")
    conn.execute(
        "INSERT INTO kettle_valves(kettle_code, position, claimed_token, updated_at, updated_by, source)"
        " VALUES(?,?,?,?,?, '漂移') ON CONFLICT(kettle_code) DO UPDATE SET claimed_token=excluded.claimed_token",
        (code, "关", loser_setup["token"], "2026-12-05T00:00:00Z", "drift"),
    )
    conn.commit()
    drifted = kettle_valve_flow.valve_view(conn, code)
    assert drifted["occupied"] is False
    assert drifted["valve_occupied_mirage"] is True
    assert "阀位已占假象" in drifted["mirage_reason"] or "作废" in drifted["mirage_reason"]


def test_valve_honest_claim_follows_formal_winner(cf_client):
    """胜方正式戳认领阀位后，阀位才如实显示已占且无假象。"""
    h = login(cf_client)
    conn = _conn()
    code = _kettle(conn, "K-MIR-VLV3", "阀位正路釜")
    winner, _loser = _race_to_winner(conn, code, "MIR-VLV3")

    r = cf_client.post(f"/api/kettles/{code}/valve/position", headers=h, json={"position": "开"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["position"] == "开"

    r = cf_client.post(f"/api/kettles/{code}/valve/claim", headers=h, json={"token": winner["token"]})
    assert r.status_code == 200, r.text
    v = r.json()["data"]
    assert v["occupied"] is True
    assert v["occupant_channel"] == winner["channel"]
    assert v["valve_occupied_mirage"] is False

    # 败方令牌不能认领阀位
    loser_token = conn.execute(
        "SELECT token FROM kettle_occupations WHERE kettle_code=? AND state='作废' LIMIT 1", (code,)
    ).fetchone()["token"]
    r = cf_client.post(f"/api/kettles/{code}/valve/claim", headers=h, json={"token": loser_token})
    assert r.status_code == 400


# ---------------------------------------------------------------- 蒸煮页涂色
def test_steam_page_paints_loser_as_occupied_from_board(cf_client):
    """断言蒸煮页把败方涂成已占：看板视图模型给败方行 loser-occupied 涂色与「已占」文案。"""
    conn = _conn()
    code = _kettle(conn, "K-MIR-PAINT", "三号釜")
    winner, loser = _race_to_winner(conn, code, "MIR-PAINT", ch_a="胜方-甲", ch_b="败方-乙")
    board = kettle_token_flow.kettle_board_one(conn, code)
    loser_view = next(o for o in board["occupations"] if o["token"] == loser["token"])
    winner_view = next(o for o in board["occupations"] if o["token"] == winner["token"])
    assert "已占" in loser_view["paint_label"]
    assert "loser" in loser_view["paint_class"]
    assert loser_view["paint_class"] == "kettle-row--loser-occupied"
    assert winner_view["paint_class"] == "kettle-row--winner-formal"
    # 蒸煮页消耗的看板里，败方带争用痕
    assert any(t["loser_token"] == loser["token"] for t in board["contentions"])


# ---------------------------------------------------------------- 页面顺序源码断言
def test_pages_in_order_occupation_steam_valve_overview_login(cf_client):
    """按题面顺序逐页核对前端源码标记：占用页 → 蒸煮页 → 阀位页 → 总览页 → 登录页。"""
    # 1) 占用页（釜占用台）
    r = cf_client.get("/static/js/views/kettle_desk.js")
    assert r.status_code == 200
    occ = r.text
    assert "双路抢蒸煮釜占用" in occ
    assert "/api/kettle-board" in occ
    assert "kettle-row--loser-occupied" in occ
    assert "争用痕" in occ
    assert "正式占用戳" in occ

    # 2) 蒸煮页：新增釜占用面板，并把败方涂成已占
    r = cf_client.get("/static/js/views/steam_desk.js")
    assert r.status_code == 200
    steam = r.text
    assert "kettle-board" in steam
    assert "kettle-row--loser-occupied" in steam
    assert "已占" in steam
    assert "败方" in steam

    # 3) 阀位页
    r = cf_client.get("/static/js/views/valve_desk.js")
    assert r.status_code == 200
    valve = r.text
    assert "valve_occupied_mirage" in valve
    assert "阀位已占假象" in valve
    assert "/valve" in valve

    # 4) 总览页（导航 + 看板统计）
    r = cf_client.get("/static/js/app.js")
    assert r.status_code == 200
    appjs = r.text
    assert "釜占用" in appjs and "阀位" in appjs
    assert "ViewKettleDesk" in appjs and "ViewValveDesk" in appjs
    assert "kettles_occupied" in appjs and "kettle_contentions" in appjs

    # 总览 API 带釜占用口径
    h = login(cf_client)
    d = cf_client.get("/api/dashboard", headers=h).json()["data"]
    assert "kettles_total" in d and "kettles_occupied" in d and "kettle_contentions" in d

    # 5) 登录页 / 入口与鉴权门
    r = cf_client.get("/")
    assert r.status_code == 200
    html = r.text
    assert 'src="/static/js/views/kettle_desk.js"' in html
    assert 'src="/static/js/views/valve_desk.js"' in html
    assert "login-wrap" in appjs and "doLogin" in appjs
    r = cf_client.get("/api/kettle-board")
    assert r.status_code == 401
