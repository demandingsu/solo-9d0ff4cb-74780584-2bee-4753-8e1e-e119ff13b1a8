# 校园失物招领 · 雨伞认领核对

值班员登记伞号与特征（伞柄颜色等），认领人报特征后系统列出候选伞号、推荐下一问，
发还时按最新登记重核。FastAPI + SQLite，Docker Compose 一键启动，Swagger UI 在 `/docs`。

## 运行

```bash
docker compose up --build      # http://localhost:8000/docs
```

环境变量：`UMBRELLA_DB`（SQLite 路径，容器内默认 `/data/umbrellas.db`，卷持久化）、
`UMBRELLA_SEED`（默认 `1`，库为空时写入 6 把样例伞；置 `0` 关闭）。

本地开发（无需 Docker）：

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/uvicorn app.main:app --reload
.venv/bin/python -m pytest tests/ -q
```

## 实现

```
app/logic.py    纯函数规则：候选过滤、吻合计数、minimax 追问、发还判定
app/db.py       SQLite 层：登记/状态/发还记录；发还在单事务内重核+落库
app/main.py     FastAPI 路由（create_app 工厂，便于测试换库）
app/schemas.py  请求/响应模型，examples 直接出现在 /docs
app/seed.py     样例伞（覆盖缺项、追问、人工核对场景）
tests/          27 项 pytest：规则单测 + API 集成测试
```

规则落点：

- **缺项语义**（`logic.is_candidate / match_count`）：登记缺某项时，该回答既不排除此伞，
  也不计吻合；登记与回答冲突才排除。登记和回答里的空值一律按"未登记/未回答"处理。
- **追问推荐**（`logic.recommend_question`）：对每个未问特征，枚举候选中已出现的回答值，
  剩余候选 = 登记为该值的 + 该项缺登的（缺项不能排除）；取最坏回答下剩余数最小的特征
  （minimax），并列时优先取值数多者。无未问特征（`no_more_questions`）或最优特征的最坏
  回答仍留全部候选（`worst_case_keeps_all`）→ 提示人工核对。
- **发还**（`logic.evaluate_return` + `db.apply_return`）：在 `BEGIN IMMEDIATE` 事务内
  读最新登记重核——指定伞号须为唯一候选且吻合 ≥2 项（`MIN_MATCHES`）才标记 `claimed`
  并写 `returns` 记录；任一不满足即回滚，领取状态照旧。核对池只含 `unclaimed`，
  已领的伞退出核对，重复发还返回 `already_claimed`。

接口：`POST/GET/PUT /umbrellas`、`POST /claims/verify`、`POST/GET /returns`
（失败 409/404，`detail` 含 `reason`、当前候选与吻合数）。

## /docs 演示（样例库 U001–U006）

1. `POST /claims/verify` `{"answers": {"伞柄颜色": "黑", "伞面颜色": "藏青"}}`
   → 候选 U001/U002/U003/U004（U004 缺伞面颜色：不排除，吻合仅 1）；建议追问「伞型」（最坏剩 2）。
2. 加 `"伞型": "长柄"` → 候选 U001/U003；建议追问「品牌」。
3. 加 `"品牌": "蕉下"` → 唯一候选 U003。
4. `POST /returns` `{"umbrella_no": "U003", "answers": {上述四项}}` → 201 发还成功；
   重复提交 → 409 `already_claimed`；同一描述再核对 → U003 已退出候选池。
5. 冲突演示：`POST /returns` `{"umbrella_no": "U001", "answers": {"伞柄颜色": "黑", "伞面颜色": "藏青"}}`
   → 409 `not_unique`，U001 状态仍为 `unclaimed`。
6. 人工核对演示：`answers` 四项 `{"伞柄颜色": "黑", "伞面颜色": "藏青", "伞型": "折叠", "品牌": "天堂"}`
   → 候选 U002/U004，特征问尽，提示人工核对。

## 实测结果（2026-11-29，本机 Python 3.11 venv）

- `pytest tests/ -q`：**27 passed**（缺项不排除/不计吻合、minimax 选「伞型」最坏剩 2、
  最坏留全部与无题可问转人工、发还成功/不唯一/吻合不足/被最新登记排除/重复发还、
  已领退出候选池、冲突后状态照旧无发还记录、更新登记后按最新特征重核）。
- uvicorn 实跑样例库冒烟（curl 逐步执行上方演示流程 1–6）：返回与预期一致——
  第 1 步 4 候选且 U004 `matched_count=1`、建议问「伞型」；第 4 步 201，重复发还 409
  `already_claimed`；第 5 步 409 `not_unique` 且 `GET /umbrellas/U001` 仍 `unclaimed`、
  `GET /returns` 仅含 U003 一条；发还后同描述核对的候选池不再含 U003。

## 余项

- 本环境无 Docker，`docker compose up` 未实机验证；Dockerfile/compose 为常规配置，
  建议在有 Docker 的机器上跑一次 `docker compose up --build` 确认。
- 特征名为自由文本，未做同义词归一（如"藏青/深蓝"）；可后续加特征字典约束。
- 无鉴权与操作审计（谁登记/谁发还）；多值班员并发发还靠单事务保证不错发，
  但未做请求级限流。
- 认领会话无状态：每轮需客户端带上累计回答；如需服务端会话可再加 session 表。
