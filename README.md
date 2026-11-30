# 校园失物招领 · 雨伞认领核对与伞架批量上架

值班员登记伞号与特征（伞柄颜色等），认领人报特征后系统列出候选伞号、推荐下一问，
发还时按最新登记重核；另支持一排 **12 格伞架**的批量上架：提交一批已登记、待领且
尚未上架的伞号，系统在满足「相邻可区分」规则下整批排位，能排下才一并登记格号，
无解或入账时数据已被他人改动则整批退回、原占位不变。FastAPI + SQLite，
Docker Compose 一键启动，Swagger UI 在 `/docs`。

## 运行

```bash
docker compose up --build      # http://localhost:8000/docs
```

环境变量：`UMBRELLA_DB`（SQLite 路径，容器内默认 `/data/umbrellas.db`，卷持久化）、
`UMBRELLA_SEED`（默认 `1`，库为空时写入 6 把样例伞；置 `0` 关闭）、
`UMBRELLA_SHELVING_DELAY`（批量上架「计算→入账」之间的等待秒数，默认 `0`，
演练并发用；也可用请求头 `X-Shelving-Delay-Seconds` 单次覆盖）。

本地开发（无需 Docker）：

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/uvicorn app.main:app --reload
.venv/bin/python -m pytest tests/ -q
```

## 伞架规则与接口

**相邻可区分**：两把伞放进相邻格时，至少有一项「双方都登记且取值不同」的特征。
任一方缺登该项、或双方该项取值相同，都不算区分项（与认领核对的缺项语义一致：
缺项不产生区分力）。整批能一次排下才登记格号，架上已有的伞留在原位不动。

- `GET  /rack`：一排 12 格的当前占位（逐格伞号、状态、特征，空格 `umbrella_no=null`）。
- `POST /shelving/batches`：请求体 `{"umbrella_nos": [...]}`，整批排位并一并登记格号；
  成功 201 返回每把伞的格号与占用/剩余格数。失败一律 409/404，**不改动任何占位**，
  `detail.reason` 区分原因，可重试的失败带 `retry=true` 与提示。
- 伞号响应（`GET /umbrellas` 等）新增 `slot` 字段：当前格号，未上架为 `null`。
- 发还（`POST /returns`）成功时同步把该伞所占格号腾出（`slot` 置 `NULL`）；
  发还核对不通过则状态与格位都不变。

入账复核失败原因（`detail.reason`）：

| reason | 含义 | 可重试 |
| --- | --- | --- |
| `umbrella_not_found` | 批次含未登记伞号 | 否（404） |
| `umbrella_already_claimed` | 计算后某把伞已被发还 | 是 |
| `umbrella_already_shelved` | 批次含已在架伞号 | 否 |
| `slot_taken` | 计划格已被他人上架占用 | 是 |
| `no_feasible_placement` | 无解，或按最新登记已排不下 | 视情况 |
| `adjacency_conflict` | 最新登记下计划中的相邻伞不再可区分 | 是 |
| `duplicate_in_batch` | 同批伞号重复 | 否 |

## 实现

```
app/logic.py    纯函数：认领规则 + 伞架相邻可区分、回溯排位、贪心对照、整架复核
app/db.py       SQLite 层：slot 列与部分唯一索引（含旧库迁移）、快照读取、
                单事务入账复核；发还在单事务内重核+落库并腾格
app/main.py     FastAPI 路由（create_app 工厂）：先在快照上算排位，再开写事务复核入账
app/schemas.py  请求/响应模型，examples 直接出现在 /docs
app/seed.py     样例伞（覆盖缺项、追问、人工核对场景）
tests/          51 项 pytest：规则单测 + API 集成 + 真实 uvicorn 并发复核
```

排位与并发落点：

- **相邻判定**（`logic.distinguishable`）：共同登记的特征里存在取值不同的一项即可；
  一方缺登或共同项全同值都判不可区分。
- **排位求解**（`logic.solve_placement`）：回溯 + 三项剪枝——MRV（每步选可行格最少的
  待放伞）、前向检查（任一待放伞无可行格立即回退）、失败状态记忆化（状态只取决于
  「本批已占格上的特征」与「剩余伞特征多重集」，同特征伞互换不重复搜索）。12 格规模
  毫秒级返回，无解也快速判定。
- **贪心对照**（`logic.greedy_first_fit`）：严格按格号顺序取空格、按伞号顺序放伞的
  first-fit，仅用于演示「有解、但按空格顺序摆不下」与单测对照，不是正式算法。
- **先算后核**（`main.batch_shelve` + `db.apply_shelving`）：排位在不持锁的快照上计算，
  计算期间其他人仍可改登记、发还、上架；入账开 `BEGIN IMMEDIATE` 写事务，按最新数据
  依次复核「伞仍待领且未上架 → 计划格仍空 → 最新登记下仍有可行解 → 计划布局相邻伞
  仍可区分」，任一不过即回滚。格号另有部分唯一索引兜底极端并发。
- **连接管理**：所有 SQLite 连接显式 `close()`，并以 `isolation_level=None` 关闭模块
  隐式事务、`BEGIN/COMMIT` 全显式；配合 WAL 与 `busy_timeout`，写锁及时释放，
  并发请求不会因连接未关而等锁。
- **发还腾格**（`db.apply_return`）：核对通过的同一事务里 `status='claimed'` 且
  `slot=NULL`；失败回滚，格位照旧。

原认领核对规则（缺项语义、minimax 追问、人工核对、发还重核）保持不变，详见下文。

### 认领核对规则

- **缺项语义**（`logic.is_candidate / match_count`）：登记缺某项时，该回答既不排除此伞，
  也不计吻合；登记与回答冲突才排除。
- **追问推荐**（`logic.recommend_question`）：对每个未问特征枚举候选中已出现的回答值，
  取最坏回答下剩余数最小的特征（minimax），并列时优先取值数多者。无未问特征
  （`no_more_questions`）或最优特征最坏回答仍留全部候选（`worst_case_keeps_all`）
  → 提示人工核对。
- **发还**（`logic.evaluate_return` + `db.apply_return`）：指定伞号须为唯一候选且
  吻合 ≥2 项（`MIN_MATCHES`）才标记 `claimed`、写 `returns` 并腾格；任一不满足即回滚。
  已领的伞退出核对，重复发还返回 `already_claimed`。

接口：`POST/GET/PUT /umbrellas`、`POST /claims/verify`、`POST/GET /returns`、
`GET /rack`、`POST /shelving/batches`（失败 409/404，`detail` 含 `reason`）。

## /docs 演示

认领核对（样例库 U001–U006）：

1. `POST /claims/verify` `{"answers": {"伞柄颜色": "黑", "伞面颜色": "藏青"}}`
   → 候选 U001/U002/U003/U004；建议追问「伞型」（最坏剩 2）。
2. 加 `"伞型": "长柄"` → 候选 U001/U003；建议追问「品牌」。
3. 加 `"品牌": "蕉下"` → 唯一候选 U003。
4. `POST /returns` 发还 U003 → 201；重复提交 → 409 `already_claimed`。

批量上架（建议 `UMBRELLA_SEED=0` 空库演示）：

1. `POST /umbrellas` 登记几把伞（特征用「颜色」最直观）。
2. `POST /shelving/batches` `{"umbrella_nos": [...]}` → 返回每把伞的格号；
   `GET /rack` 看整架占位，`GET /umbrellas/{no}` 看单伞当前格号。
3. 同色伞无法相邻，会被自动隔开；空格不够或相邻都不可区分时返回 409
   `no_feasible_placement`，架上占位不变。
4. 并发演练：请求头加 `X-Shelving-Delay-Seconds: 2`，在这 2 秒窗口内用另一会话
   发还/改登记/上架其中一把伞，原批次入账复核失败、整批退回并提示重试。

## 实测结果（2026-11-30，本机 Python 3.11 venv + 真实 uvicorn）

- `pytest tests/ -q`：**51 passed**（原认领 27 项 + 伞架规则 13 项 + 上架 API 6 项 +
  真实服务并发 5 项）。覆盖：相邻可区分的缺项/同值/共同项不同值、回溯与贪心对照、
  整架复核、无解快速判定、成功落位与查格、发还成功才腾格（失败不腾）、
  无解/已发还/已上架/格占用/重复批次整批退回、旧库迁移与格号唯一索引。
- **情形①「有解但按空格顺序摆不下」实跑**：预置格 5–12（格 5 红、其后红蓝交替），
  空段 1–4，提交 2 蓝（B1/B2）2 红（R1/R2）。`greedy_first_fit` 返回 `None`
  （B1→1、B2→3、R1→2 后 R2 仅剩格 4，与格 5 红 F05 不可区分）；`solve_placement`
  返回 `R1→1、B1→2、R2→3、B2→4`，API 返回 201，格 4 蓝与格 5 红可区分，整架无冲突。
- **情形②「计算中途发还」实跑**：`POST /shelving/batches` 带
  `X-Shelving-Delay-Seconds: 2`，窗口内另一客户端 `POST /returns` 成功发还批次中的
  CA（201）；批次入账返回 409 `umbrella_already_claimed`、`retry=true` 并附重试提示，
  整批未落任何格号，另一把 CB 仍 `unclaimed`、`slot=null`，架上 0 占用。
- 另实测窗口内改登记致 `adjacency_conflict`（含具体冲突格对）、抢先上架致
  `slot_taken`（含被占计划格），均整批退回、原占位不变；`GET /docs` 返回 200，
  `/openapi.json` 含全部 6 条路径。
- 旧库迁移：手工构造无 `slot` 列的旧版库，新版 `Database` 打开自动补列并建部分唯一
  索引，旧数据正常上架，同格重复落库被 `UNIQUE constraint` 拒绝，迁移后可重复打开。

## 余项

- 本环境无 Docker 二进制，`docker compose up` 未实机验证；Dockerfile/compose 未改动、
  仍为原配置（应用本身已用真实 uvicorn 跑通全部接口与并发），建议在有 Docker 的
  机器上执行一次 `docker compose up --build` 确认。
- 排位求解面向 12 格规模设计与测试；若日后大幅增加格数或批量大小，需重新评估回溯
  上界，必要时换成约束求解/图着色方案。
- 特征名为自由文本，未做同义词归一（如"藏青/深蓝"）；相邻可区分按字面取值比较，
  可后续加特征字典约束。
- 无鉴权与操作审计（谁登记/谁发还/谁上架）；并发安全靠单事务复核与唯一索引保证，
  未做请求级限流。`X-Shelving-Delay-Seconds` 是为演练/测试留的延迟开关，生产环境
  如需关闭可在网关过滤该请求头。
- 认领会话无状态：每轮需客户端带上累计回答；如需服务端会话可再加 session 表。
