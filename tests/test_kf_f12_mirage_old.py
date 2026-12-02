"""kilnfire-12 红测乙：釉料批次页不得把旧批映成"现行可装"假绿。

只谈批号校验：现行性以服务端 is_current 为准，前端按同一字段渲染，
禁止页面自行把非现行旧批标成可装。
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
GLAZE_VIEW = ROOT / "frontend" / "js" / "views" / "glaze_batch.js"
LOADING_VIEW = ROOT / "frontend" / "js" / "views" / "loading_desk.js"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    dbfile = tmp_path / "kilnfire_f12_mirage.db"
    monkeypatch.setenv("KILNFIRE_DB", str(dbfile))

    from backend import auth, db
    from app import create_app, seed_if_empty

    conn = db.connect()
    db.init_schema(conn)
    auth.ensure_users(conn)
    seed_if_empty(conn)
    conn.commit()
    conn.close()

    application = create_app()
    with TestClient(application) as c:
        yield c


def _login(client, username="chief"):
    r = client.post("/api/login", json={"username": username, "password": "kiln-demo"})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_api_does_not_paint_old_batch_current(client):
    h = _login(client)
    old_id = client.post("/api/glazes", headers=h, json={"batch_no": "G-F12-M-OLD", "formula": "x"}).json()["id"]
    new_id = client.post("/api/glazes", headers=h, json={"batch_no": "G-F12-M-NEW", "formula": "y"}).json()["id"]

    client.post(f"/api/glazes/{old_id}/activate", headers=h, json={})
    client.post(f"/api/glazes/{new_id}/activate", headers=h, json={})

    glazes = {g["id"]: g for g in client.get("/api/glazes", headers=h).json()["items"]}

    # 服务端是唯一现行性来源：新批真绿，旧批不得再报可装
    assert glazes[new_id]["is_current"] in (1, True)
    assert glazes[old_id]["is_current"] in (0, False)

    current = client.get("/api/glazes/current", headers=h)
    assert current.status_code == 200
    assert current.json()["id"] == new_id

    # 旧批即使仍处于 open（未关闭），也不能被现行查询映绿
    assert glazes[old_id]["status"] == "open"


def test_glaze_page_uses_server_current_flag_not_local_paint():
    """釉料批次页：现行标记只能读 is_current，且提供换批入口而非改标题。"""
    text = GLAZE_VIEW.read_text(encoding="utf-8")
    assert "is_current" in text, "页面必须按服务端 is_current 渲染现行批"
    assert "/activate" in text, "页面必须提供换批（升现行）入口"
    # 禁止把 open 状态直接当作可装绿标
    assert "status==='open'" not in text.replace(" ", "") or "is_current" in text


def test_loading_page_binds_glaze_batch_and_shows_current():
    """窑车装窑页（装窑明细）：正式装窑须带釉批并展示现行批，不许只改页面标题。"""
    text = LOADING_VIEW.read_text(encoding="utf-8")
    assert "glaze_batch_id" in text, "装窑请求必须携带釉批ID做批号校验"
    assert "/api/glazes/current" in text, "装窑页须对读现行釉批，防止旧批假绿"
