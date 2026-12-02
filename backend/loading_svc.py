"""装窑明细：匣钵/棚板占用（独立模块，便于 H2 跨模块）。

kilnfire-12 换批闸（甲路径，与 glaze_svc 联改的第二处闸口）：
正式装窑行在同一写事务内对读现行釉批，提交的釉批号非现行即整笔拒绝，
旧批在 loading_lines 正式区零增量；换批序号回挂装窑行供联查。
不设影子旧批簿，不做旧批意图原子迁入。
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend import auth, db
from backend import glaze_svc, swap_lock

router = APIRouter(prefix="/api/loading", tags=["loading"])

_LOCK_RETRIES = 10


def ensure_tables(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS loading_lines (
          id INTEGER PRIMARY KEY,
          cart_id INTEGER NOT NULL,
          firing_id INTEGER,
          glaze_batch_id INTEGER,
          glaze_swap_seq INTEGER,
          sagger_code TEXT NOT NULL,
          tier INTEGER NOT NULL,
          piece_count INTEGER NOT NULL,
          created_at TEXT NOT NULL
        )
        """
    )
    cols = {r["name"] for r in db.rows(conn, "PRAGMA table_info(loading_lines)")}
    if "glaze_batch_id" not in cols:
        conn.execute("ALTER TABLE loading_lines ADD COLUMN glaze_batch_id INTEGER")
    if "glaze_swap_seq" not in cols:
        conn.execute("ALTER TABLE loading_lines ADD COLUMN glaze_swap_seq INTEGER")
    glaze_svc.ensure_columns(conn)
    conn.commit()


class LineIn(BaseModel):
    cart_id: int
    firing_id: int | None = None
    glaze_batch_id: int
    sagger_code: str
    tier: int = Field(ge=1, le=20)
    piece_count: int = Field(gt=0, le=500)


class StaleGlazeReject(HTTPException):
    """换批闸拒绝：携带留痕详情，路由回滚后另起事务写审计。"""

    def __init__(self, detail: dict, message: str):
        super().__init__(status_code=409, detail=message)
        self.audit_detail = detail


def _stale_error(detail: dict, message: str) -> StaleGlazeReject:
    return StaleGlazeReject(detail, message)


def add_line_conn(conn, body: LineIn, user: dict) -> dict:
    """正式装窑落库（调用方持有 conn）：现行釉批校验与插入同事务。"""
    cart = db.one(conn, "SELECT * FROM carts WHERE id=?", (body.cart_id,))
    if not cart:
        raise HTTPException(status_code=404, detail="窑车不存在")
    if body.tier > cart["shelf_tiers"]:
        raise HTTPException(status_code=400, detail="层位超过窑车层数")

    glaze = db.one(conn, "SELECT * FROM glaze_batches WHERE id=?", (body.glaze_batch_id,))
    if not glaze:
        raise HTTPException(status_code=404, detail="釉料批次不存在")

    # 换批闸：现行釉批与装窑行分册对读，旧批禁续装
    current = glaze_svc.current_glaze(conn)
    if not current:
        raise HTTPException(status_code=409, detail="尚无现行釉批，禁止正式装窑，请先换批确认")
    if glaze["id"] != current["id"]:
        # 不在本事务留痕：外层将整笔回滚保证正式区零增量，由路由回滚后独立留痕
        raise _stale_error(
            {
                "submitted_glaze_id": glaze["id"],
                "submitted_batch_no": glaze["batch_no"],
                "current_glaze_id": current["id"],
                "current_batch_no": current["batch_no"],
                "reason": "换批后旧批禁续装",
            },
            "釉批已换批，旧批号非现行釉批，禁止续装正式装窑行",
        )

    now = datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        """
        INSERT INTO loading_lines(cart_id, firing_id, glaze_batch_id, glaze_swap_seq,
          sagger_code, tier, piece_count, created_at)
        VALUES (?,?,?,?,?,?,?,?)
        """,
        (
            body.cart_id,
            body.firing_id,
            body.glaze_batch_id,
            current["activated_seq"],
            body.sagger_code,
            body.tier,
            body.piece_count,
            now,
        ),
    )
    line_id = cur.lastrowid
    db.audit(
        conn,
        user["username"],
        "loading.add",
        f"loading_line:{line_id}",
        {
            "loading_line_id": line_id,
            "cart_id": body.cart_id,
            "glaze_batch_id": body.glaze_batch_id,
            "batch_no": glaze["batch_no"],
            "glaze_swap_seq": current["activated_seq"],
        },
    )
    return db.one(conn, "SELECT * FROM loading_lines WHERE id=?", (line_id,))


@router.get("")
def list_lines(cart_id: int | None = None, _user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        ensure_tables(conn)
        conn.commit()
        if cart_id is None:
            return {"items": db.rows(conn, "SELECT * FROM loading_lines ORDER BY id DESC LIMIT 200")}
        return {
            "items": db.rows(
                conn,
                "SELECT * FROM loading_lines WHERE cart_id=? ORDER BY tier, id",
                (cart_id,),
            )
        }
    finally:
        conn.close()


@router.post("")
def add_line(body: LineIn, user=Depends(auth.current_user)):
    """正式装窑：持换批单写锁，现行釉批校验与插入同事务，旧批零增量。"""
    last_exc: Exception | None = None
    for attempt in range(_LOCK_RETRIES):
        conn = db.connect()
        closed = False
        stale_reject: StaleGlazeReject | None = None
        try:
            ensure_tables(conn)
            try:
                with swap_lock.swap_lock_held(conn, user["username"]):
                    glaze_svc.begin_write_tx(conn)  # 锁内再取写锁，两路不能无锁双成
                    try:
                        line = add_line_conn(conn, body, user)
                        conn.commit()
                    except StaleGlazeReject as exc:
                        # 先只回滚保证正式区零增量；锁由 with 退出时在活连接上释放
                        conn.rollback()
                        stale_reject = exc
            except swap_lock.SwapLockBusy as exc:
                last_exc = exc
                time.sleep(0.02 * (attempt + 1))  # 等换批先落库，再按最新现行批重试
                continue

            if stale_reject is not None:
                # 锁已释放、连接仍开：关闭后另起独立事务留拒绝痕（回滚不吞痕，可复核）
                conn.close()
                closed = True
                audit_conn = db.connect()
                try:
                    db.audit(
                        audit_conn,
                        user["username"],
                        "loading.reject_stale_glaze",
                        f"cart:{body.cart_id}",
                        stale_reject.audit_detail,
                    )
                    audit_conn.commit()
                finally:
                    audit_conn.close()
                raise stale_reject
            return line
        finally:
            if not closed:
                conn.close()
    assert last_exc is not None
    raise last_exc


@router.get("/density/{cart_id}")
def density(cart_id: int, _user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        ensure_tables(conn)
        conn.commit()
        cart = db.one(conn, "SELECT * FROM carts WHERE id=?", (cart_id,))
        if not cart:
            raise HTTPException(status_code=404, detail="窑车不存在")
        lines = db.rows(conn, "SELECT * FROM loading_lines WHERE cart_id=?", (cart_id,))
        pieces = sum(int(x["piece_count"]) for x in lines)
        return {
            "cart": cart,
            "line_count": len(lines),
            "piece_count": pieces,
            "avg_per_tier": round(pieces / max(cart["shelf_tiers"], 1), 2),
        }
    finally:
        conn.close()
