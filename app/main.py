"""校园失物招领 · 雨伞认领核对服务。

运行：uvicorn app.main:app --host 0.0.0.0 --port 8000
环境变量：
  UMBRELLA_DB   SQLite 路径（默认 ./umbrellas.db）
  UMBRELLA_SEED 置 "0" 关闭样例数据（默认库为空时写入样例）
"""

from __future__ import annotations

import os

from fastapi import FastAPI, HTTPException, Request

from .db import Database
from .logic import build_advice, find_candidates, match_count, normalize_features
from .schemas import (
    Candidate,
    FeaturesUpdate,
    ReturnIn,
    ReturnOut,
    UmbrellaIn,
    UmbrellaOut,
    VerifyIn,
    VerifyOut,
)
from .seed import SAMPLE_UMBRELLAS

DESCRIPTION = """值班员登记伞号与特征（伞柄颜色等），认领人报特征后核对候选。

- 登记**缺项**的伞不会被对应回答排除，也不计吻合；
- 候选多把时推荐一项未问特征，使最不利回答后剩余候选最少；
- 无题可问或最坏仍留全部候选时提示**人工核对**；
- 发还按最新登记重核：指定伞号须为唯一候选且至少两项吻合，失败则领取状态照旧；
- 已领取的伞退出核对。
"""


def create_app(db_path: str | None = None, seed: bool | None = None) -> FastAPI:
    db_path = db_path or os.environ.get("UMBRELLA_DB", "umbrellas.db")
    if seed is None:
        seed = os.environ.get("UMBRELLA_SEED", "1") != "0"
    db = Database(db_path)
    if seed and db.count_umbrellas() == 0:
        for no, features in SAMPLE_UMBRELLAS:
            db.insert_umbrella(no, features)

    app = FastAPI(title="校园失物招领 · 雨伞认领核对", version="1.0.0", description=DESCRIPTION)
    app.state.db = db

    @app.get("/", include_in_schema=False)
    def root():
        return {"service": "umbrella-claim-check", "docs": "/docs"}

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
        """全部登记（含领取状态）。"""
        return request.app.state.db.list_umbrellas()

    @app.get("/umbrellas/{umbrella_no}", response_model=UmbrellaOut, tags=["登记"])
    def get_umbrella(umbrella_no: str, request: Request):
        row = request.app.state.db.get_umbrella(umbrella_no)
        if row is None:
            raise HTTPException(404, detail=f"伞号 {umbrella_no} 不存在")
        return row

    @app.put("/umbrellas/{umbrella_no}", response_model=UmbrellaOut, tags=["登记"])
    def update_umbrella(umbrella_no: str, payload: FeaturesUpdate, request: Request):
        """更新登记特征（发还按最新登记重核）。"""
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

        失败返回 409/404，领取状态照旧；已领的伞退出核对。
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

    return app


app = create_app()
