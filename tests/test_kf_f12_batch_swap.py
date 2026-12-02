"""kilnfire-12 红测甲：换批后旧釉批仍走正式装窑，必须被同事务闸口拒绝。

口径（甲路径，锁册一路）：现行批校验与正式装窑同一事务，
旧批不得在装窑正式区（loading_lines）产生任何新行。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    dbfile = tmp_path / "kilnfire_f12_swap.db"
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


def _make_batch(client, h, batch_no: str) -> int:
    r = client.post("/api/glazes", headers=h, json={"batch_no": batch_no, "formula": "F12 试配"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _formal_line_count(client, h, glaze_batch_id: int) -> int:
    rows = client.get("/api/loading", headers=h).json()["items"]
    return sum(1 for x in rows if x.get("glaze_batch_id") == glaze_batch_id)


def test_old_batch_formal_loading_rejected_after_swap(client):
    """事故复现：换批确认后，旧批号正式装窑必须 409 且正式区零增量。"""
    h = _login(client)

    old_id = _make_batch(client, h, "G-F12-OLD-01")
    new_id = _make_batch(client, h, "G-F12-NEW-01")

    # 旧批成为现行批
    r = client.post(f"/api/glazes/{old_id}/activate", headers=h, json={})
    assert r.status_code == 200, r.text
    assert r.json()["is_current"] in (1, True)

    # 现行批正式装窑：放行并留行
    ok = client.post(
        "/api/loading",
        headers=h,
        json={"cart_id": 1, "glaze_batch_id": old_id, "sagger_code": "SG-F12-1", "tier": 1, "piece_count": 4},
    )
    assert ok.status_code == 200, ok.text
    assert _formal_line_count(client, h, old_id) == 1

    # 换批：新批升为现行批，旧批落为非现行
    swap = client.post(f"/api/glazes/{new_id}/activate", headers=h, json={})
    assert swap.status_code == 200, swap.text
    assert swap.json()["is_current"] in (1, True)
    swap_seq = swap.json()["activated_seq"]
    assert swap_seq >= 1

    glazes = {g["id"]: g for g in client.get("/api/glazes", headers=h).json()["items"]}
    assert glazes[new_id]["is_current"] in (1, True)
    assert glazes[old_id]["is_current"] in (0, False)

    before = _formal_line_count(client, h, old_id)

    # 事故动作：旧批号仍提交正式装窑
    bad = client.post(
        "/api/loading",
        headers=h,
        json={"cart_id": 2, "glaze_batch_id": old_id, "sagger_code": "SG-F12-OLD", "tier": 1, "piece_count": 9},
    )
    assert bad.status_code == 409, bad.text
    assert "现行" in bad.json()["detail"] and "釉批" in bad.json()["detail"]

    # 正式装窑区旧批零增量、新批零误增
    assert _formal_line_count(client, h, old_id) == before
    assert _formal_line_count(client, h, new_id) == 0

    # 换批日志序号与装窑确认号联查：被拒动作不得生成确认号，审计可追到换批序号
    audit = client.get("/api/audit?limit=500", headers=h).json()["items"]
    swap_events = [e for e in audit if e["action"] == "glaze.swap"]
    assert swap_events and str(swap_seq) in swap_events[0]["detail"]
    reject_events = [e for e in audit if e["action"] == "loading.reject_stale_glaze"]
    assert reject_events, "旧批续装拒绝必须留审计"
    assert str(old_id) in reject_events[0]["detail"]
    # 被拒请求没有正式装窑行，自然没有确认号
    assert all("loading_line_id" not in e["detail"] for e in reject_events)

    # 新批正式装窑仍可成功，且确认号回挂换批序号（联查链）
    good = client.post(
        "/api/loading",
        headers=h,
        json={"cart_id": 2, "glaze_batch_id": new_id, "sagger_code": "SG-F12-NEW", "tier": 1, "piece_count": 7},
    )
    assert good.status_code == 200, good.text
    line = good.json()
    assert line["glaze_batch_id"] == new_id
    assert line["glaze_swap_seq"] == swap_seq
    assert _formal_line_count(client, h, new_id) == 1
