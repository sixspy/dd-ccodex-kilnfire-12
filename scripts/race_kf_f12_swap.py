#!/usr/bin/env python3
"""kilnfire-12 并发双请求脚本：换批装窑互斥对撞。

两路真实 HTTP 请求同时打：
  A 路 POST /api/glazes/{new}/activate   （换批落库）
  B 路 POST /api/loading                  （旧釉批正式装窑）
每轮结束复核不变量：换批已落库后，旧批在正式装窑区零行（无锁双成即失败）。

用法：
  python scripts/race_kf_f12_swap.py
独立临时库，不触碰 data/kilnfire.db；输出同时打印并落盘 scripts/race_kf_f12_swap_output.txt。
"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ROUNDS = 15
OUT_PATH = ROOT / "scripts" / "race_kf_f12_swap_output.txt"
_lines: list[str] = []


def log(msg: str) -> None:
    print(msg)
    _lines.append(msg)


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def request(base: str, method: str, path: str, token: str | None = None, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def main() -> int:
    tmpdir = tempfile.mkdtemp(prefix="kf_f12_race_")
    os.environ["KILNFIRE_DB"] = str(Path(tmpdir) / "race.db")

    import uvicorn

    from backend import auth, db
    from app import create_app, seed_if_empty

    conn = db.connect()
    db.init_schema(conn)
    auth.ensure_users(conn)
    seed_if_empty(conn)
    conn.commit()
    conn.close()

    port = _free_port()
    config = uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            status, _ = request(base, "GET", "/api/health")
            if status == 200:
                break
        except OSError:
            pass
        threading.Event().wait(0.1)

    status, login = request(base, "POST", "/api/login", body={"username": "chief", "password": "kiln-demo"})
    assert status == 200, login
    token = login["token"]

    violations: list[dict] = []
    both_attempted = 0
    swap_wins = 0
    load_rejects = 0

    for i in range(ROUNDS):
        _, old = request(base, "POST", "/api/glazes", token, {"batch_no": f"G-RACE-{i}-OLD", "formula": "r"})
        _, new = request(base, "POST", "/api/glazes", token, {"batch_no": f"G-RACE-{i}-NEW", "formula": "r"})
        old_id, new_id = old["id"], new["id"]
        request(base, "POST", f"/api/glazes/{old_id}/activate", token, {})

        barrier = threading.Barrier(2)

        def do_swap():
            barrier.wait(timeout=10)
            return request(base, "POST", f"/api/glazes/{new_id}/activate", token, {})

        def do_stale_load():
            barrier.wait(timeout=10)
            return request(
                base,
                "POST",
                "/api/loading",
                token,
                {
                    "cart_id": 1,
                    "glaze_batch_id": old_id,
                    "sagger_code": f"SG-RACE-{i}",
                    "tier": 1,
                    "piece_count": 3,
                },
            )

        with ThreadPoolExecutor(max_workers=2) as ex:
            f_swap = ex.submit(do_swap)
            f_load = ex.submit(do_stale_load)
            s_swap, b_swap = f_swap.result(timeout=40)
            s_load, b_load = f_load.result(timeout=40)

        both_attempted += 1
        if s_swap == 200:
            swap_wins += 1

        check = db.connect()
        try:
            current = db.one(check, "SELECT id FROM glaze_batches WHERE is_current=1")
            swap_event = db.one(
                check,
                "SELECT created_at FROM audit_events WHERE action='glaze.swap' AND entity=? ORDER BY id DESC LIMIT 1",
                (f"glaze:{new_id}",),
            )
            stale_rows = db.rows(check, "SELECT created_at FROM loading_lines WHERE glaze_batch_id=?", (old_id,))
        finally:
            check.close()

        swap_ts = datetime.fromisoformat(swap_event["created_at"]) if swap_event else None
        late_stale = [r for r in stale_rows if swap_ts and datetime.fromisoformat(r["created_at"]) >= swap_ts]

        # 互斥不变量：换批提交后，旧批正式装窑行不得再有新增
        if current and current["id"] == new_id and late_stale:
            violations.append({"round": i, "swap": s_swap, "load": s_load, "late_stale_rows": len(late_stale)})
        if s_load == 409:
            load_rejects += 1

        log(
            f"轮次 {i:02d} | 换批 HTTP {s_swap} | 旧批装窑 HTTP {s_load} "
            f"| 换批后旧批新增行 {len(late_stale)} | 现行批ID {current['id'] if current else None}"
        )

    # 收尾：现行批正式装窑应放行
    conn = db.connect()
    try:
        current = db.one(conn, "SELECT id FROM glaze_batches WHERE is_current=1")
    finally:
        conn.close()
    s_ok, b_ok = request(
        base,
        "POST",
        "/api/loading",
        token,
        {"cart_id": 2, "glaze_batch_id": current["id"], "sagger_code": "SG-RACE-FINAL", "tier": 1, "piece_count": 2},
    )
    final_ok = s_ok == 200 and b_ok.get("glaze_batch_id") == current["id"]

    server.should_exit = True
    thread.join(timeout=10)

    log("")
    log(f"对撞轮次: {both_attempted}/{ROUNDS}（两路真并发）")
    log(f"换批成功: {swap_wins} 轮；旧批装窑被 409 拒绝: {load_rejects} 轮")
    log(f"无锁双成违例: {len(violations)} {violations if violations else ''}")
    log(f"收尾现行批正式装窑放行: {final_ok}")
    log("结论: " + ("PASS 换批装窑互斥成立，旧批正式区零增量" if not violations and final_ok else "FAIL"))

    OUT_PATH.write_text("\n".join(_lines) + "\n", encoding="utf-8")
    print(f"\n输出已留存: {OUT_PATH}")
    return 0 if not violations and final_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
