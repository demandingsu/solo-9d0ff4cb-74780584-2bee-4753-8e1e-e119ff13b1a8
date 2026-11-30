"""SQLite 持久层：登记、状态与发还记录。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

from .logic import ReturnDecision, Umbrella, evaluate_return, normalize_features

SCHEMA = """
CREATE TABLE IF NOT EXISTS umbrellas (
    umbrella_no TEXT PRIMARY KEY,
    features    TEXT NOT NULL DEFAULT '{}',
    status      TEXT NOT NULL DEFAULT 'unclaimed' CHECK (status IN ('unclaimed', 'claimed')),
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


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _row_to_umbrella(row: sqlite3.Row) -> Umbrella:
    return Umbrella(
        umbrella_no=row["umbrella_no"],
        features=json.loads(row["features"]),
        status=row["status"],
    )


class Database:
    def __init__(self, path: str):
        self.path = path
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    # ---- 登记 ----

    def count_umbrellas(self) -> int:
        with self._connect() as conn:
            return conn.execute("SELECT COUNT(*) AS n FROM umbrellas").fetchone()["n"]

    def list_umbrellas(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM umbrellas ORDER BY umbrella_no"
            ).fetchall()
        return [dict(r, features=json.loads(r["features"])) for r in rows]

    def get_umbrella(self, umbrella_no: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM umbrellas WHERE umbrella_no = ?", (umbrella_no,)
            ).fetchone()
        return dict(row, features=json.loads(row["features"])) if row else None

    def insert_umbrella(self, umbrella_no: str, features: dict) -> bool:
        """登记新伞；伞号已存在返回 False。"""
        now = _utcnow()
        with self._connect() as conn:
            try:
                conn.execute(
                    "INSERT INTO umbrellas (umbrella_no, features, status, created_at, updated_at)"
                    " VALUES (?, ?, 'unclaimed', ?, ?)",
                    (umbrella_no, json.dumps(normalize_features(features), ensure_ascii=False), now, now),
                )
            except sqlite3.IntegrityError:
                return False
        return True

    def update_features(self, umbrella_no: str, features: dict) -> bool:
        """更新最新登记特征；伞号不存在返回 False。"""
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE umbrellas SET features = ?, updated_at = ? WHERE umbrella_no = ?",
                (json.dumps(normalize_features(features), ensure_ascii=False), _utcnow(), umbrella_no),
            )
        return cur.rowcount > 0

    # ---- 核对 ----

    def unclaimed_umbrellas(self) -> list[Umbrella]:
        """核对池：仅未领取的伞（已领的退出核对）。"""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM umbrellas WHERE status = 'unclaimed' ORDER BY umbrella_no"
            ).fetchall()
        return [_row_to_umbrella(r) for r in rows]

    # ---- 发还 ----

    def apply_return(self, umbrella_no: str, answers: dict) -> tuple[ReturnDecision, int | None]:
        """单事务内按最新登记重核并登记发还；失败回滚，领取状态照旧。"""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute("SELECT * FROM umbrellas").fetchall()
            decision = evaluate_return([_row_to_umbrella(r) for r in rows], umbrella_no, answers)
            if not decision.ok:
                conn.rollback()
                return decision, None
            now = _utcnow()
            conn.execute(
                "UPDATE umbrellas SET status = 'claimed', updated_at = ? WHERE umbrella_no = ?",
                (now, umbrella_no),
            )
            cur = conn.execute(
                "INSERT INTO returns (umbrella_no, answers, matched_count, returned_at)"
                " VALUES (?, ?, ?, ?)",
                (umbrella_no, json.dumps(answers, ensure_ascii=False), decision.matched_count, now),
            )
            return decision, cur.lastrowid

    def list_returns(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM returns ORDER BY id").fetchall()
        return [dict(r, answers=json.loads(r["answers"])) for r in rows]
