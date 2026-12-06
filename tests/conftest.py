"""corkfloat-13 共用夹具：每个测试模块一份独立 SQLite 库，复用母仓 app。

cf_f13 三个测试模块（kettle_token / mirage_kettle / race_kettle）都从这里取
``cf_client`` 与 ``login``；并发模块另用自带的中文夹具 ``双路同釜双占``
与独立连接直接驱动服务层。
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def cf_client():
    """模块级 TestClient：指向全新临时库，启动前把 app 的全局连接换掉。"""
    import app as app_mod
    from backend import identity
    from backend.db import bootstrap

    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    path = Path(tmp.name)
    os.environ["CORKFLOAT_DB"] = str(path)
    app_mod._conn = bootstrap(path)
    identity.clear_sessions_for_tests()
    client = TestClient(app_mod.app)
    try:
        with client:
            yield client
    finally:
        try:
            app_mod._conn.close()
        except Exception:  # noqa: BLE001 - 关闭失败不影响测试结论
            pass
        app_mod._conn = None
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


def login(client: TestClient, user: str = "corker", password: str = "float-demo") -> dict:
    r = client.post("/api/login", json={"username": user, "password": password})
    assert r.status_code == 200, r.text
    return {"X-Token": r.json()["token"]}
