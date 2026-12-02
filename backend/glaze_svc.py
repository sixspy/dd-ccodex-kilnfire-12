"""釉料批次与换批（kilnfire-12：现行釉批名册 + 换批闸）。

甲路径口径：现行性以 glaze_batches.is_current 为唯一来源，
换批（activate）在写事务内串行化并单调累加 activated_seq；
正式装窑在同事务内对读现行批，旧批一律拒入正式区。
不设影子旧批簿，旧批意图不做升正迁移。
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend import auth, db
from backend import swap_lock

router = APIRouter(prefix="/api/glazes", tags=["glazes"])

_LOCK_RETRIES = 10


def ensure_columns(conn) -> None:
    cols = {r["name"] for r in db.rows(conn, "PRAGMA table_info(glaze_batches)")}
    if "is_current" not in cols:
        conn.execute("ALTER TABLE glaze_batches ADD COLUMN is_current INTEGER NOT NULL DEFAULT 0")
    if "activated_seq" not in cols:
        conn.execute("ALTER TABLE glaze_batches ADD COLUMN activated_seq INTEGER")
    conn.commit()


def current_glaze(conn) -> dict | None:
    """现行釉批（全册至多一行 is_current=1）。"""
    return db.one(conn, "SELECT * FROM glaze_batches WHERE is_current=1")


def begin_write_tx(conn) -> None:
    """立即取写锁，令换批与正式装窑在 SQLite 层串行，杜绝无锁双成。"""
    conn.execute("BEGIN IMMEDIATE")


class GlazeIn(BaseModel):
    batch_no: str
    formula: str
    note: str = ""


class ActivateIn(BaseModel):
    note: str = ""


@router.get("")
def list_glazes(_user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        ensure_columns(conn)
        return {"items": db.rows(conn, "SELECT * FROM glaze_batches ORDER BY id DESC")}
    finally:
        conn.close()


@router.get("/current")
def get_current(_user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        ensure_columns(conn)
        row = current_glaze(conn)
        if not row:
            raise HTTPException(status_code=404, detail="暂无现行釉批，请先换批确认")
        return row
    finally:
        conn.close()


@router.post("")
def create_glaze(body: GlazeIn, user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        ensure_columns(conn)
        cur = conn.execute(
            "INSERT INTO glaze_batches(batch_no, formula, status, note, is_current) VALUES (?,?,?,?,0)",
            (body.batch_no, body.formula, "open", body.note),
        )
        gid = cur.lastrowid
        db.audit(conn, user["username"], "glaze.create", f"glaze:{gid}", body.model_dump())
        conn.commit()
        return db.one(conn, "SELECT * FROM glaze_batches WHERE id=?", (gid,))
    finally:
        conn.close()


def activate_glaze_conn(conn, glaze_id: int, body: ActivateIn, user: dict) -> dict:
    """换批落库（调用方持有 conn）：同事务内摘旧冠、戴新冠、发换批序号。"""
    row = db.one(conn, "SELECT * FROM glaze_batches WHERE id=?", (glaze_id,))
    if not row:
        raise HTTPException(status_code=404, detail="釉料批次不存在")
    if row["status"] != "open":
        raise HTTPException(status_code=400, detail="釉料批次已关闭，不能换为现行批")

    prev = current_glaze(conn)
    if prev and prev["id"] == glaze_id:
        return row  # 幂等：已是现行批

    last_seq = db.one(conn, "SELECT COALESCE(MAX(activated_seq),0) AS s FROM glaze_batches")["s"]
    seq = int(last_seq) + 1

    conn.execute("UPDATE glaze_batches SET is_current=0 WHERE is_current=1")
    conn.execute(
        "UPDATE glaze_batches SET is_current=1, activated_seq=? WHERE id=?",
        (seq, glaze_id),
    )
    db.audit(
        conn,
        user["username"],
        "glaze.swap",
        f"glaze:{glaze_id}",
        {
            "activated_seq": seq,
            "new_glaze_id": glaze_id,
            "new_batch_no": row["batch_no"],
            "old_glaze_id": prev["id"] if prev else None,
            "old_batch_no": prev["batch_no"] if prev else None,
            "note": body.note,
        },
    )
    return db.one(conn, "SELECT * FROM glaze_batches WHERE id=?", (glaze_id,))


@router.post("/{glaze_id}/activate")
def activate_glaze(glaze_id: int, body: ActivateIn, user=Depends(auth.current_user)):
    """换批确认：新批号升为现行批，旧批同步摘冠，持单写锁全程一个事务。"""
    last_exc: Exception | None = None
    for attempt in range(_LOCK_RETRIES):
        conn = db.connect()
        try:
            ensure_columns(conn)
            with swap_lock.swap_lock_held(conn, user["username"]):
                begin_write_tx(conn)
                try:
                    result = activate_glaze_conn(conn, glaze_id, body, user)
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
            return result
        except swap_lock.SwapLockBusy as exc:
            last_exc = exc
            time.sleep(0.02 * (attempt + 1))  # 等另一路（换批/装窑）先落库
            continue
        finally:
            conn.close()
    assert last_exc is not None
    raise last_exc


@router.post("/{glaze_id}/close")
def close_glaze(glaze_id: int, user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        ensure_columns(conn)
        with swap_lock.swap_lock_held(conn, user["username"]):
            begin_write_tx(conn)
            try:
                row = db.one(conn, "SELECT * FROM glaze_batches WHERE id=?", (glaze_id,))
                if not row:
                    raise HTTPException(status_code=404, detail="釉料批次不存在")
                if row["is_current"]:
                    raise HTTPException(status_code=409, detail="现行釉批禁止直接关闭，请先换批")
                conn.execute("UPDATE glaze_batches SET status='closed' WHERE id=?", (glaze_id,))
                db.audit(conn, user["username"], "glaze.close", f"glaze:{glaze_id}", {})
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return db.one(conn, "SELECT * FROM glaze_batches WHERE id=?", (glaze_id,))
    finally:
        conn.close()
