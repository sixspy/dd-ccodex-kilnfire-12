"""kilnfire-12 端到端人工复核脚本（非自动测试，可反复跑）。"""
import json
import os
import sys

sys.path.insert(0, "/workspace")
os.environ["KILNFIRE_DB"] = "/tmp/kf12_e2e.db"
if os.path.exists("/tmp/kf12_e2e.db"):
    os.remove("/tmp/kf12_e2e.db")

from fastapi.testclient import TestClient  # noqa: E402

from app import create_app, seed_if_empty  # noqa: E402
from backend import auth, db  # noqa: E402

conn = db.connect()
db.init_schema(conn)
auth.ensure_users(conn)
seed_if_empty(conn)
conn.commit()
conn.close()

c = TestClient(create_app())
h = {"Authorization": "Bearer " + c.post("/api/login", json={"username": "chief", "password": "kiln-demo"}).json()["token"]}
old = c.post("/api/glazes", headers=h, json={"batch_no": "G-E2E-OLD", "formula": "f"}).json()["id"]
new = c.post("/api/glazes", headers=h, json={"batch_no": "G-E2E-NEW", "formula": "f"}).json()["id"]
c.post(f"/api/glazes/{old}/activate", headers=h, json={})
c.post("/api/loading", headers=h, json={"cart_id": 1, "glaze_batch_id": old, "sagger_code": "S1", "tier": 1, "piece_count": 2})
swap = c.post(f"/api/glazes/{new}/activate", headers=h, json={}).json()
print("换批序号 activated_seq =", swap["activated_seq"])
bad = c.post("/api/loading", headers=h, json={"cart_id": 2, "glaze_batch_id": old, "sagger_code": "S-OLD", "tier": 1, "piece_count": 9})
print("旧批续装 HTTP =", bad.status_code, "| 文案 =", bad.json()["detail"])
good = c.post("/api/loading", headers=h, json={"cart_id": 2, "glaze_batch_id": new, "sagger_code": "S-NEW", "tier": 1, "piece_count": 5}).json()
print("新批装窑确认号 id =", good["id"], "| 回挂换批序号 glaze_swap_seq =", good["glaze_swap_seq"],
      "| 联查一致 =", good["glaze_swap_seq"] == swap["activated_seq"])
conn = db.connect()
old_rows = db.rows(conn, "SELECT * FROM loading_lines WHERE glaze_batch_id=?", (old,))
print("旧批正式区装窑行数 =", len(old_rows), "| 换批后零增量 =", len(old_rows) == 1)
reject = db.rows(conn, "SELECT action, detail FROM audit_events WHERE action='loading.reject_stale_glaze'")
print("拒绝审计条数 =", len(reject), "| 样例 =", reject[0]["detail"] if reject else None)
swaps = db.rows(conn, "SELECT detail FROM audit_events WHERE action='glaze.swap' ORDER BY id")
print("换批审计序号链 =", [json.loads(s["detail"])["activated_seq"] for s in swaps])
conn.close()
