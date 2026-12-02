# kilnfire · 陶瓷窑炉烧成台账

## 所属领域 / 子方向

- **所属领域**：其它垂类
- **子方向**：工艺窑业 · 陶瓷窑炉烧成与出窑检选（非电力现货、非种业田间、非矿石化验、非跨链桥）

## 产品一句话

窑车编组装窑 → 烧成窑次起停与测温曲线采集 → **曲线封存** → 出窑检选分级 → 釉料批次追溯 → 成品货位入仓。  
关键不变量：曲线封存后禁改测温点；出窑检选必须对齐已封存窑次；外置测温仪/窑内湿度为空桩，未接通不得用缓存顶替；**釉料换批后旧批号禁续装正式装窑行（kilnfire-12）**。

## 技术栈

- FastAPI + SQLite + Vue 3（CDN）全中文 UI
- 单服务 Docker：`docker compose up -d --build`
- 开发回路：`uvicorn app:app --reload --port 12640` + `pytest`

## 一键起

```bash
docker compose up -d --build
# 浏览器 http://localhost:12640
# 默认账密 chief / kiln-demo（显示名：窑长）
```

## 模块

后端：`kiln_svc` / `firing_svc` / `curve_svc` / `glaze_svc` / `inspect_svc` / `cart_svc` / `warehouse_svc` / `locks_svc` / `audit_svc` / `stubs_thermo` / `stubs_humidity`  
前端页：窑次看板、测温曲线、出窑检选、釉料批次、窑车装窑、货位仓、空桩桥、操作审计

## 种子

`fixtures/seed.json` 冷启动导入；含窑炉、窑车、釉料、未封/已封窑次样例。

## kilnfire-12 釉料换批后旧批禁续装

- 现行釉批：`glaze_batches.is_current` 全册唯一，换批经 `POST /api/glazes/{id}/activate`，
  单调发 `activated_seq`，旧批同步摘冠（审计动作 `glaze.swap`）。
- 正式装窑 `POST /api/loading` 必带 `glaze_batch_id`；服务端在单写锁
  `glaze-swap-loading` 内同事务对读现行批，旧批号整笔 409 拒绝，
  `loading_lines` 正式区零增量，拒绝留痕 `loading.reject_stale_glaze`。
- 装窑行回挂 `glaze_swap_seq`，与换批审计序号联查；走甲路径，不设影子旧批簿。
- 并发对撞脚本：`python scripts/race_kf_f12_swap.py`（输出落 `scripts/race_kf_f12_swap_output.txt`）。
