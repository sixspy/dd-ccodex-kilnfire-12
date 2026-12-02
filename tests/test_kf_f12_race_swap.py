"""kilnfire-12 红测丙（争用）：换批与旧批正式装窑并发，两路不得无锁双成。

断言"换批装窑互斥"：换批提交之后，旧批在正式装窑区不得再产生任何新行；
换批提交之前旧批仍是现行批，其装窑行合法、不计违例。
直连服务层公开入口（自带连接/单写锁/重试），真线程对撞。
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest

from backend.swap_lock import SWAP_LOAD_LOCK

USER = {"username": "chief", "role": "chief", "display_name": "窑长"}


@pytest.fixture()
def dbsetup(tmp_path, monkeypatch):
    monkeypatch.setenv("KILNFIRE_DB", str(tmp_path / "kilnfire_f12_race.db"))
    from backend import auth, db, glaze_svc, loading_svc
    from app import seed_if_empty

    conn = db.connect()
    db.init_schema(conn)
    auth.ensure_users(conn)
    seed_if_empty(conn)
    conn.commit()
    conn.close()
    # 直连服务层函数，需先完成与 HTTP 路由等价的建表/加列
    prep = db.connect()
    glaze_svc.ensure_columns(prep)
    loading_svc.ensure_tables(prep)
    prep.close()
    return db


def _fresh_pair(db, seq: int):
    conn = db.connect()
    try:
        old_id = conn.execute(
            "INSERT INTO glaze_batches(batch_no, formula, status, note) VALUES (?,?, 'open', '')",
            (f"G-RACE-{seq}-OLD", "race"),
        ).lastrowid
        new_id = conn.execute(
            "INSERT INTO glaze_batches(batch_no, formula, status, note) VALUES (?,?, 'open', '')",
            (f"G-RACE-{seq}-NEW", "race"),
        ).lastrowid
        conn.commit()
    finally:
        conn.close()
    return old_id, new_id


def test_swap_and_stale_load_are_mutually_exclusive(dbsetup):
    from backend import glaze_svc, loading_svc
    from backend.glaze_svc import ActivateIn
    from backend.loading_svc import LineIn

    db = dbsetup
    rounds = 12
    violations = []
    barrier = threading.Barrier(2)

    def one_round(i: int):
        old_id, new_id = _fresh_pair(db, i)
        glaze_svc.activate_glaze(old_id, ActivateIn(), USER)  # 旧批先升现行

        def do_swap():
            c = db.connect()
            try:
                barrier.wait(timeout=10)
            finally:
                c.close()
            try:
                glaze_svc.activate_glaze(new_id, ActivateIn(), USER)
                return "swap-ok"
            except Exception as exc:
                return f"swap-busy:{type(exc).__name__}"

        def do_stale_load():
            barrier.wait(timeout=10)
            try:
                loading_svc.add_line(
                    LineIn(
                        cart_id=1,
                        glaze_batch_id=old_id,
                        sagger_code=f"SG-RACE-{i}",
                        tier=1,
                        piece_count=3,
                    ),
                    USER,
                )
                return "load-ok"
            except Exception as exc:  # 被互斥闸口拒绝即正确
                return f"load-rejected:{type(exc).__name__}"

        with ThreadPoolExecutor(max_workers=2) as ex:
            f_swap = ex.submit(do_swap)
            f_load = ex.submit(do_stale_load)
            r_swap = f_swap.result(timeout=40)
            r_load = f_load.result(timeout=40)

        conn = db.connect()
        try:
            current = db.one(conn, "SELECT id FROM glaze_batches WHERE is_current=1")
            swap_event = db.one(
                conn,
                "SELECT created_at FROM audit_events WHERE action='glaze.swap' AND entity=? ORDER BY id DESC LIMIT 1",
                (f"glaze:{new_id}",),
            )
            stale_rows = db.rows(
                conn,
                "SELECT created_at FROM loading_lines WHERE glaze_batch_id=?",
                (old_id,),
            )
        finally:
            conn.close()

        # 换批落库是本轮既定结果
        assert r_swap == "swap-ok"
        assert current and current["id"] == new_id
        swap_ts = datetime.fromisoformat(swap_event["created_at"])

        # 违例：换批提交之后仍出现旧批正式装窑行（无锁双成）
        late_stale = [r for r in stale_rows if datetime.fromisoformat(r["created_at"]) >= swap_ts]
        if late_stale:
            violations.append({"round": i, "r_load": r_load, "late_stale_rows": len(late_stale)})

    for i in range(rounds):
        one_round(i)

    assert not violations, f"换批装窑互斥被破坏（无锁双成）：{violations}"

    # 互斥锁确有争用留痕，证明不是"恰好没撞上"
    conn = db.connect()
    try:
        traces = db.rows(
            conn,
            "SELECT result, COUNT(*) AS c FROM contention_traces WHERE lock_key=? GROUP BY result",
            (SWAP_LOAD_LOCK,),
        )
        assert traces, "换批装窑单写锁应留下争用/持锁痕迹"

        # 收尾：现行批正式装窑在锁保护下仍可成功
        current = db.one(conn, "SELECT id FROM glaze_batches WHERE is_current=1")
    finally:
        conn.close()
    line = loading_svc.add_line(
        LineIn(cart_id=2, glaze_batch_id=current["id"], sagger_code="SG-RACE-FINAL", tier=1, piece_count=2),
        USER,
    )
    assert line["glaze_batch_id"] == current["id"]


def test_repeated_swap_advances_audit_seq(dbsetup):
    """换批日志序号单调递增，供装窑确认号联查。"""
    db = dbsetup
    from backend import glaze_svc
    from backend.glaze_svc import ActivateIn

    old_id, new_id = _fresh_pair(db, 99)
    r1 = glaze_svc.activate_glaze(old_id, ActivateIn(), USER)
    r2 = glaze_svc.activate_glaze(new_id, ActivateIn(), USER)
    assert r2["activated_seq"] > r1["activated_seq"]

    conn = db.connect()
    try:
        currents = db.rows(conn, "SELECT id FROM glaze_batches WHERE is_current=1")
        assert len(currents) == 1 and currents[0]["id"] == new_id
        audit_rows = db.rows(conn, "SELECT * FROM audit_events WHERE action='glaze.swap' ORDER BY id")
        assert len(audit_rows) == 2
        assert datetime.fromisoformat(audit_rows[0]["created_at"]) <= datetime.fromisoformat(audit_rows[1]["created_at"])
    finally:
        conn.close()
