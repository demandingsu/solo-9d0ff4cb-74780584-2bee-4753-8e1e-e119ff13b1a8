"""校园失物招领 · 雨伞认领核对与伞架批量上架服务。

运行：uvicorn app.main:app --host 0.0.0.0 --port 8000
环境变量：
  UMBRELLA_DB              SQLite 路径（默认 ./umbrellas.db）
  UMBRELLA_SEED            置 "0" 关闭样例数据（默认库为空时写入样例）
  UMBRELLA_SHELVING_DELAY  批量上架"计算→入账"之间的等待秒数（默认 0，演练并发用；
                           请求头 X-Shelving-Delay-Seconds 可覆盖）
"""

from __future__ import annotations

import os

from fastapi import FastAPI, HTTPException, Request

from .db import Database
from .logic import (
    RACK_SLOTS,
    build_advice,
    find_candidates,
    match_count,
    normalize_features,
    solve_placement,
)
from .schemas import (
    Candidate,
    FeaturesUpdate,
    RackOut,
    RackSlot,
    ReturnIn,
    ReturnOut,
    ShelvedItem,
    ShelvingIn,
    ShelvingOut,
    UmbrellaIn,
    UmbrellaOut,
    VerifyIn,
    VerifyOut,
)
from .seed import SAMPLE_UMBRELLAS

DESCRIPTION = """值班员登记伞号与特征（伞柄颜色等），认领人报特征后核对候选；
另提供一排 12 格伞架的批量上架、查格与发还腾格。

- 登记**缺项**的伞不会被对应回答排除，也不计吻合；
- 候选多把时推荐一项未问特征，使最不利回答后剩余候选最少；
- 无题可问或最坏仍留全部候选时提示**人工核对**；
- 发还按最新登记重核：指定伞号须为唯一候选且至少两项吻合，失败则领取状态照旧；
- 已领取的伞退出核对；发还成功才腾出所占格号；
- **批量上架**：相邻格的两把伞须至少有一项双方都登记且取值不同的特征；
  整批能排下才一并登记格号，无解或入账时前提已变（被发还/被上架/格被占/
  最新登记下相邻不可区分）→ 整批退回、原占位不变，提示重试。
"""

#: 入账复核失败时统一提示值班员稍后重试
RETRY_HINT = "整批未登记任何格号，架上占位保持不变；请刷新最新登记后重试。"


def create_app(db_path: str | None = None, seed: bool | None = None) -> FastAPI:
    db_path = db_path or os.environ.get("UMBRELLA_DB", "umbrellas.db")
    if seed is None:
        seed = os.environ.get("UMBRELLA_SEED", "1") != "0"
    default_delay = float(os.environ.get("UMBRELLA_SHELVING_DELAY", "0"))
    db = Database(db_path)
    if seed and db.count_umbrellas() == 0:
        for no, features in SAMPLE_UMBRELLAS:
            db.insert_umbrella(no, features)

    app = FastAPI(title="校园失物招领 · 雨伞认领与伞架上架", version="1.1.0", description=DESCRIPTION)
    app.state.db = db

    @app.get("/", include_in_schema=False)
    def root():
        return {"service": "umbrella-claim-check", "docs": "/docs", "rack_slots": RACK_SLOTS}

    # ---- 登记 ----

    @app.post("/umbrellas", response_model=UmbrellaOut, status_code=201, tags=["登记"])
    def register_umbrella(payload: UmbrellaIn, request: Request):
        """值班员登记伞号与特征；伞号重复返回 409。"""
        db: Database = request.app.state.db
        if not db.insert_umbrella(payload.umbrella_no.strip(), payload.features):
            raise HTTPException(409, detail=f"伞号 {payload.umbrella_no} 已登记")
        return db.get_umbrella(payload.umbrella_no.strip())

    @app.get("/umbrellas", response_model=list[UmbrellaOut], tags=["登记"])
    def list_umbrellas(request: Request):
        """全部登记（含领取状态与当前格号）。"""
        return request.app.state.db.list_umbrellas()

    @app.get("/umbrellas/{umbrella_no}", response_model=UmbrellaOut, tags=["登记"])
    def get_umbrella(umbrella_no: str, request: Request):
        row = request.app.state.db.get_umbrella(umbrella_no)
        if row is None:
            raise HTTPException(404, detail=f"伞号 {umbrella_no} 不存在")
        return row

    @app.put("/umbrellas/{umbrella_no}", response_model=UmbrellaOut, tags=["登记"])
    def update_umbrella(umbrella_no: str, payload: FeaturesUpdate, request: Request):
        """更新登记特征（发还与上架入账复核都按最新登记）。"""
        db: Database = request.app.state.db
        if not db.update_features(umbrella_no, payload.features):
            raise HTTPException(404, detail=f"伞号 {umbrella_no} 不存在")
        return db.get_umbrella(umbrella_no)

    # ---- 认领核对 ----

    @app.post("/claims/verify", response_model=VerifyOut, tags=["认领核对"])
    def verify_claim(payload: VerifyIn, request: Request):
        """录入认领人所述特征，列出候选伞号并给出追问/人工核对建议。"""
        answers = normalize_features(payload.answers)
        pool = request.app.state.db.unclaimed_umbrellas()
        candidates = find_candidates(pool, answers)
        return VerifyOut(
            candidate_count=len(candidates),
            candidates=[
                Candidate(umbrella_no=u.umbrella_no, matched_count=match_count(u.features, answers))
                for u in candidates
            ],
            advice=build_advice(candidates, answers),
        )

    # ---- 发还 ----

    @app.post("/returns", response_model=ReturnOut, status_code=201, tags=["发还"])
    def make_return(payload: ReturnIn, request: Request):
        """按最新登记重核指定伞号：唯一候选且至少两项吻合才登记发还。

        失败返回 409/404，领取状态照旧；发还成功后该伞所占格号同步腾出；
        已领的伞退出核对。
        """
        db: Database = request.app.state.db
        answers = normalize_features(payload.answers)
        umbrella_no = payload.umbrella_no.strip()
        decision, return_id = db.apply_return(umbrella_no, answers)
        if not decision.ok:
            status = 404 if decision.reason == "umbrella_not_found" else 409
            raise HTTPException(
                status,
                detail={
                    "reason": decision.reason,
                    "message": decision.message,
                    "matched_count": decision.matched_count,
                    "candidates": decision.candidates,
                },
            )
        record = next(r for r in db.list_returns() if r["id"] == return_id)
        return record

    @app.get("/returns", response_model=list[ReturnOut], tags=["发还"])
    def list_returns(request: Request):
        """发还记录。"""
        return request.app.state.db.list_returns()

    # ---- 伞架 ----

    @app.get("/rack", response_model=RackOut, tags=["伞架上架"])
    def get_rack(request: Request):
        """一排 12 格的当前占位：逐格显示伞号、状态与特征，空格 umbrella_no 为 null。"""
        db: Database = request.app.state.db
        all_rows = {r["slot"]: r for r in db.list_umbrellas() if r["slot"] is not None}
        slots = [
            RackSlot(
                slot=slot_no,
                umbrella_no=row["umbrella_no"] if (row := all_rows.get(slot_no)) else None,
                status=row["status"] if row else None,
                features=row["features"] if row else {},
            )
            for slot_no in range(1, RACK_SLOTS + 1)
        ]
        occupied = len(all_rows)
        return RackOut(
            total_slots=RACK_SLOTS,
            occupied_slots=occupied,
            free_slots=RACK_SLOTS - occupied,
            slots=slots,
        )

    @app.post("/shelving/batches", response_model=ShelvingOut, status_code=201, tags=["伞架上架"])
    def batch_shelve(payload: ShelvingIn, request: Request):
        """批量上架：提交已登记、待领且尚未上架的伞号，整批排位后一并登记格号。

        排位在快照上计算（不持锁，计算期间其他人仍可改登记/发还/上架）；
        入账开写事务按最新数据复核，任一前提失效或相邻伞按最新登记不可区分，
        整批退回（409）并提示重试，架上原占位不变。无解同样不改动任何占位。
        """
        db: Database = request.app.state.db
        umbrella_nos = [n.strip() for n in payload.umbrella_nos if n.strip()]
        if not umbrella_nos:
            raise HTTPException(422, detail={"reason": "empty_batch", "message": "伞号列表不能为空。"})
        if len(set(umbrella_nos)) != len(umbrella_nos):
            raise HTTPException(409, detail={
                "reason": "duplicate_in_batch",
                "message": "同一批伞号不得重复。",
                "retry": False,
            })

        # 1) 快照与提交前校验（基于请求时刻的最新数据）
        snapshot = {u.umbrella_no: u for u in db.all_umbrellas()}
        missing = [n for n in umbrella_nos if n not in snapshot]
        if missing:
            raise HTTPException(404, detail={
                "reason": "umbrella_not_found",
                "message": "存在未登记伞号。",
                "umbrella_nos": missing,
                "retry": False,
            })
        claimed = [n for n in umbrella_nos if snapshot[n].status == "claimed"]
        if claimed:
            raise HTTPException(409, detail={
                "reason": "umbrella_already_claimed",
                "message": "待上架伞中已有发还记录，不能上架。",
                "umbrella_nos": claimed,
                "retry": False,
            })
        already = [n for n in umbrella_nos if snapshot[n].slot is not None]
        if already:
            raise HTTPException(409, detail={
                "reason": "umbrella_already_shelved",
                "message": "待上架伞中已有在架伞号。",
                "umbrella_nos": already,
                "retry": False,
            })

        occupied = {u.slot: u for u in snapshot.values() if u.slot is not None}
        batch = [snapshot[n] for n in umbrella_nos]
        planned = solve_placement(batch, occupied)
        if planned is None:
            raise HTTPException(409, detail={
                "reason": "no_feasible_placement",
                "message": "整批无法在满足相邻可区分规则的前提下排入 12 格伞架，"
                           "未登记任何格号，架上占位不变。",
                "retry": False,
            })

        # 2) 计算与入账之间可插入等待，演练"计算中途他人发还/改登记/上架"
        delay = default_delay
        header = request.headers.get("x-shelving-delay-seconds")
        if header is not None:
            try:
                delay = max(0.0, float(header))
            except ValueError:
                raise HTTPException(422, detail={
                    "reason": "bad_delay_header",
                    "message": "X-Shelving-Delay-Seconds 须为非负数字（秒）。",
                })

        # 3) 写事务内按最新登记复核后入账；失败整批回滚
        ok, reason, info = db.apply_shelving(umbrella_nos, planned, delay_seconds=delay)
        if not ok:
            raise HTTPException(409, detail={
                "reason": reason,
                "message": "排位计算后数据已变化，入账复核未通过。",
                "detail": info,
                "retry": True,
                "hint": RETRY_HINT,
            })

        latest = db.list_umbrellas()
        slot_of = {r["umbrella_no"]: r["slot"] for r in latest}
        shelved = sorted(
            (ShelvedItem(slot=slot_of[n], umbrella_no=n) for n in umbrella_nos),
            key=lambda item: item.slot,
        )
        occupied_count = sum(1 for r in latest if r["slot"] is not None)
        return ShelvingOut(
            shelved=shelved,
            occupied_slots=occupied_count,
            free_slots=RACK_SLOTS - occupied_count,
        )

    return app


app = create_app()
