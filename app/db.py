"""SQLite 持久层：登记、状态、伞架占位与发还记录。

所有方法都显式关闭连接：SQLite 连接对象的上下文管理器只管事务提交/回滚、
不会关闭连接；写连接若不及时关闭，WAL 写锁会留到 GC 才释放，并发请求
（另一条连接 BEGIN IMMEDIATE）会一直等锁。
"""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone

from .logic import (
    RACK_SLOTS,
    ReturnDecision,
    Umbrella,
    evaluate_return,
    normalize_features,
    solve_placement,
    validate_layout,
)

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS umbrellas (
    umbrella_no TEXT PRIMARY KEY,
    features    TEXT NOT NULL DEFAULT '{{}}',
    status      TEXT NOT NULL DEFAULT 'unclaimed' CHECK (status IN ('unclaimed', 'claimed')),
    slot        INTEGER CHECK (slot IS NULL OR (slot BETWEEN 1 AND {RACK_SLOTS})),
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS returns (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    umbrella_no   TEXT NOT NULL REFERENCES umbrellas (umbrella_no),
    answers       TEXT NOT NULL,
    matched_count INTEGER NOT NULL,
    returned_at   TEXT NOT NULL
);
"""

#: 部分唯一索引单独建，确保旧库先 ALTER 补 slot 列后再创建索引
SLOT_UNIQUE_INDEX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_umbrellas_slot"
    " ON umbrellas (slot) WHERE slot IS NOT NULL"
)


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _row_to_umbrella(row: sqlite3.Row) -> Umbrella:
    return Umbrella(
        umbrella_no=row["umbrella_no"],
        features=json.loads(row["features"]),
        status=row["status"],
        slot=row["slot"],
    )


class Database:
    def __init__(self, path: str):
        self.path = path
        conn = self._connect()
        try:
            conn.executescript(SCHEMA)
            self._migrate_slot_column(conn)
            conn.execute(SLOT_UNIQUE_INDEX)
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        # isolation_level=None：关闭 sqlite3 模块的隐式事务，BEGIN/COMMIT 全部显式控制，
        # 否则显式 "BEGIN IMMEDIATE" 会撞上模块自动开启的事务
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    @staticmethod
    def _migrate_slot_column(conn: sqlite3.Connection) -> None:
        """旧库（无 slot 列）补列；部分唯一索引由调用方随后统一创建。"""
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(umbrellas)")}
        if "slot" not in columns:
            conn.execute("ALTER TABLE umbrellas ADD COLUMN slot INTEGER")

    # ---- 登记 ----

    def count_umbrellas(self) -> int:
        conn = self._connect()
        try:
            return conn.execute("SELECT COUNT(*) AS n FROM umbrellas").fetchone()["n"]
        finally:
            conn.close()

    def list_umbrellas(self) -> list[dict]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM umbrellas ORDER BY umbrella_no").fetchall()
        finally:
            conn.close()
        return [dict(r, features=json.loads(r["features"])) for r in rows]

    def all_umbrellas(self) -> list[Umbrella]:
        """全量快照（含最新特征、状态与格号），供排位计算与入账复核使用。"""
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM umbrellas").fetchall()
        finally:
            conn.close()
        return [_row_to_umbrella(r) for r in rows]

    def get_umbrella(self, umbrella_no: str) -> dict | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM umbrellas WHERE umbrella_no = ?", (umbrella_no,)
            ).fetchone()
        finally:
            conn.close()
        return dict(row, features=json.loads(row["features"])) if row else None

    def insert_umbrella(self, umbrella_no: str, features: dict) -> bool:
        """登记新伞；伞号已存在返回 False。"""
        now = _utcnow()
        conn = self._connect()
        try:
            try:
                conn.execute(
                    "INSERT INTO umbrellas (umbrella_no, features, status, slot, created_at, updated_at)"
                    " VALUES (?, ?, 'unclaimed', NULL, ?, ?)",
                    (umbrella_no, json.dumps(normalize_features(features), ensure_ascii=False), now, now),
                )
                conn.commit()
            except sqlite3.IntegrityError:
                conn.rollback()
                return False
        finally:
            conn.close()
        return True

    def update_features(self, umbrella_no: str, features: dict) -> bool:
        """更新最新登记特征；伞号不存在返回 False。"""
        conn = self._connect()
        try:
            cur = conn.execute(
                "UPDATE umbrellas SET features = ?, updated_at = ? WHERE umbrella_no = ?",
                (json.dumps(normalize_features(features), ensure_ascii=False), _utcnow(), umbrella_no),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    # ---- 核对 ----

    def unclaimed_umbrellas(self) -> list[Umbrella]:
        """核对池：仅未领取的伞（已领的退出核对）。"""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM umbrellas WHERE status = 'unclaimed' ORDER BY umbrella_no"
            ).fetchall()
        finally:
            conn.close()
        return [_row_to_umbrella(r) for r in rows]

    # ---- 批量上架 ----

    def apply_shelving(
        self,
        umbrella_nos: list[str],
        planned_placement: dict[str, int],
        delay_seconds: float = 0.0,
    ) -> tuple[bool, str | None, dict]:
        """把快照外算好的排位入账。

        入账在单事务（BEGIN IMMEDIATE）内按最新数据复核：
        - 待上架伞仍存在、未发还、未上架；
        - 计划格仍为空；
        - 按最新登记仍存在可行解，且原计划的每对相邻伞仍可区分。
        任一前提失效或唯一索引冲突 → 回滚，原占位不变，返回失败原因供客户端重试。
        delay_seconds > 0 时在开事务前等待（演练"计算中途他人改数据"，等待期间不持锁）。
        """
        if delay_seconds > 0:
            time.sleep(delay_seconds)

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute("SELECT * FROM umbrellas").fetchall()
                latest = {r["umbrella_no"]: _row_to_umbrella(r) for r in rows}

                missing = [n for n in umbrella_nos if n not in latest]
                if missing:
                    conn.rollback()
                    return False, "umbrella_not_found", {"umbrella_nos": missing}

                claimed = [n for n in umbrella_nos if latest[n].status == "claimed"]
                if claimed:
                    conn.rollback()
                    return False, "umbrella_already_claimed", {"umbrella_nos": claimed}

                already_shelved = [n for n in umbrella_nos if latest[n].slot is not None]
                if already_shelved:
                    conn.rollback()
                    return False, "umbrella_already_shelved", {"umbrella_nos": already_shelved}

                occupied_now = {u.slot: u for u in latest.values() if u.slot is not None}
                taken = {
                    no: slot
                    for no, slot in planned_placement.items()
                    if slot in occupied_now
                }
                if taken:
                    conn.rollback()
                    return False, "slot_taken", {"placement": taken}

                batch = [latest[n] for n in umbrella_nos]
                if solve_placement(batch, occupied_now) is None:
                    conn.rollback()
                    return False, "no_feasible_placement", {
                        "message": "按最新登记已无法把整批排入伞架，请调整后重试。"
                    }

                planned_layout = dict(occupied_now)
                for no, slot in planned_placement.items():
                    planned_layout[slot] = latest[no]
                conflicts = validate_layout(planned_layout)
                if conflicts:
                    conn.rollback()
                    return False, "adjacency_conflict", {"conflicts": conflicts}

                now = _utcnow()
                for no, slot in planned_placement.items():
                    conn.execute(
                        "UPDATE umbrellas SET slot = ?, updated_at = ? WHERE umbrella_no = ?",
                        (slot, now, no),
                    )
                conn.commit()
            except sqlite3.IntegrityError:
                # 极端并发下格号被抢先占用（唯一索引兜底）
                conn.rollback()
                return False, "slot_taken", {"message": "格号刚被其他上架占用，请重试。"}
            except Exception:
                conn.rollback()
                raise
        finally:
            conn.close()
        return True, None, {"placement": planned_placement}

    # ---- 发还 ----

    def apply_return(self, umbrella_no: str, answers: dict) -> tuple[ReturnDecision, int | None]:
        """单事务内按最新登记重核并登记发还；失败回滚，领取状态与格位照旧。

        发还成功时同时腾出所占格号（slot 置 NULL）。
        """
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute("SELECT * FROM umbrellas").fetchall()
            decision = evaluate_return([_row_to_umbrella(r) for r in rows], umbrella_no, answers)
            if not decision.ok:
                conn.rollback()
                return decision, None
            now = _utcnow()
            conn.execute(
                "UPDATE umbrellas SET status = 'claimed', slot = NULL, updated_at = ?"
                " WHERE umbrella_no = ?",
                (now, umbrella_no),
            )
            cur = conn.execute(
                "INSERT INTO returns (umbrella_no, answers, matched_count, returned_at)"
                " VALUES (?, ?, ?, ?)",
                (umbrella_no, json.dumps(answers, ensure_ascii=False), decision.matched_count, now),
            )
            return_id = cur.lastrowid
            conn.commit()
            return decision, return_id
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def list_returns(self) -> list[dict]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM returns ORDER BY id").fetchall()
        finally:
            conn.close()
        return [dict(r, answers=json.loads(r["answers"])) for r in rows]
