"""伞架批量上架 API 集成测试：成功落位、查格、发还腾格、无解与非法批次整批退回。

真实多客户端的并发复核见 test_rack_concurrency.py（用 uvicorn + 双 httpx 客户端）。
"""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.db import Database
from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    app = create_app(db_path=str(tmp_path / "test.db"), seed=True)
    with TestClient(app) as c:
        yield c


def register(client, no, features):
    r = client.post("/umbrellas", json={"umbrella_no": no, "features": features})
    assert r.status_code == 201, r.text
    return r.json()


def shelve(client, nos, delay=None):
    headers = {"X-Shelving-Delay-Seconds": str(delay)} if delay is not None else {}
    return client.post("/shelving/batches", json={"umbrella_nos": nos}, headers=headers)


def slot_map(client):
    return {
        s["umbrella_no"]: s["slot"]
        for s in client.get("/rack").json()["slots"]
        if s["umbrella_no"]
    }


# ---- 成功路径与查格 ----

def test_batch_shelve_success_and_rack_view(client):
    register(client, "A", {"颜色": "红"})
    register(client, "B", {"颜色": "蓝"})
    register(client, "C", {"颜色": "红"})

    r = shelve(client, ["A", "B", "C"])
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["occupied_slots"] == 3 and body["free_slots"] == 9
    got = {item["umbrella_no"]: item["slot"] for item in body["shelved"]}
    # 红伞 A/C 不得相邻，蓝伞 B 隔在中间
    assert got == {"A": 1, "B": 2, "C": 3}
    assert [item["slot"] for item in body["shelved"]] == sorted(got.values())

    rack = client.get("/rack").json()
    assert rack["total_slots"] == 12
    assert rack["occupied_slots"] == 3 and rack["free_slots"] == 9
    by_slot = {s["slot"]: s for s in rack["slots"]}
    assert by_slot[1]["umbrella_no"] == "A" and by_slot[1]["status"] == "unclaimed"
    assert by_slot[2]["umbrella_no"] == "B"
    assert by_slot[5]["umbrella_no"] is None and by_slot[5]["features"] == {}

    # 查伞显示当前格号
    assert client.get("/umbrellas/B").json()["slot"] == 2


def test_existing_umbrellas_stay_in_place(client):
    register(client, "F", {"颜色": "红"})
    assert shelve(client, ["F"]).status_code == 201
    register(client, "G", {"颜色": "蓝"})
    r = shelve(client, ["G"])
    assert r.status_code == 201
    # F 留在原格 1，G 落在格 2（蓝贴红可区分）
    assert slot_map(client) == {"F": 1, "G": 2}


# ---- 发还成功才腾格 ----

def test_return_frees_slot_only_on_success(client):
    register(client, "H", {"伞柄颜色": "紫", "伞面颜色": "橙"})
    assert shelve(client, ["H"]).status_code == 201
    assert client.get("/umbrellas/H").json()["slot"] == 1

    # 核对不通过（吻合不足）→ 状态与格位照旧
    bad = client.post("/returns", json={"umbrella_no": "H", "answers": {"伞柄颜色": "紫"}})
    assert bad.status_code == 409
    assert client.get("/umbrellas/H").json()["slot"] == 1
    assert client.get("/rack").json()["occupied_slots"] == 1

    # 核对通过 → 发还成功，腾出格子
    ok = client.post(
        "/returns",
        json={"umbrella_no": "H", "answers": {"伞柄颜色": "紫", "伞面颜色": "橙"}},
    )
    assert ok.status_code == 201, ok.text
    row = client.get("/umbrellas/H").json()
    assert row["status"] == "claimed" and row["slot"] is None
    rack = client.get("/rack").json()
    assert rack["occupied_slots"] == 0 and rack["free_slots"] == 12


# ---- 无解与非法批次：整批退回、占位不变 ----

def test_no_feasible_placement_rolls_back(client):
    # 先占掉格 1..10（红蓝交替合法），只剩连续的 11/12
    for i in range(10):
        register(client, f"P{i:02d}", {"颜色": "红" if i % 2 == 0 else "蓝"})
    assert shelve(client, [f"P{i:02d}" for i in range(10)]).status_code == 201
    register(client, "X", {"颜色": "红"})
    register(client, "Y", {"颜色": "红"})  # 同色、仅余相邻两格 → 无法隔开

    r = shelve(client, ["X", "Y"])
    assert r.status_code == 409
    assert r.json()["detail"]["reason"] == "no_feasible_placement"
    # 原占位不变，新伞均未上架
    assert client.get("/umbrellas/X").json()["slot"] is None
    assert client.get("/umbrellas/Y").json()["slot"] is None
    assert client.get("/rack").json()["occupied_slots"] == 10


def test_reject_claimed_shelved_unknown_and_duplicate(client):
    # A/B 在「伞柄颜色」上与 H 的答案冲突，保证发还核对时 H 是唯一候选
    register(client, "A", {"颜色": "红", "伞柄颜色": "黑"})
    register(client, "B", {"颜色": "蓝", "伞柄颜色": "黑"})
    # 唯一特征组合，保证 H 能通过发还核对（其余候选被冲突项排除）
    register(client, "H", {"伞柄颜色": "紫", "伞面颜色": "橙", "刻字": "H-ONLY"})
    assert shelve(client, ["A"]).status_code == 201
    ret = client.post(
        "/returns",
        json={"umbrella_no": "H", "answers": {
            "伞柄颜色": "紫", "伞面颜色": "橙", "刻字": "H-ONLY"}},
    )
    assert ret.status_code == 201, ret.text

    r = shelve(client, ["NOPE"])
    assert r.status_code == 404 and r.json()["detail"]["reason"] == "umbrella_not_found"

    r = shelve(client, ["H"])
    assert r.status_code == 409 and r.json()["detail"]["reason"] == "umbrella_already_claimed"

    r = shelve(client, ["A", "B"])
    assert r.status_code == 409 and r.json()["detail"]["reason"] == "umbrella_already_shelved"
    assert client.get("/umbrellas/B").json()["slot"] is None  # B 未被连带落位

    r = shelve(client, ["B", "B"])
    assert r.status_code == 409 and r.json()["detail"]["reason"] == "duplicate_in_batch"


def test_legacy_db_without_slot_column_migrates(tmp_path):
    """旧版库（无 slot 列、无索引）打开时自动补列，旧数据可继续上架，格号唯一约束生效。"""
    db_path = tmp_path / "legacy.db"
    raw = sqlite3.connect(db_path)
    raw.executescript(
        """
        CREATE TABLE umbrellas (
            umbrella_no TEXT PRIMARY KEY, features TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'unclaimed',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        INSERT INTO umbrellas VALUES ('OLD1', '{"颜色":"红"}', 'unclaimed', 't', 't');
        """
    )
    raw.commit()
    raw.close()

    db = Database(str(db_path))  # 不应抛错
    assert db.get_umbrella("OLD1")["slot"] is None
    ok, reason, _ = db.apply_shelving(["OLD1"], {"OLD1": 1})
    assert ok and reason is None
    assert db.get_umbrella("OLD1")["slot"] == 1

    # 部分唯一索引：第二把伞不能落到已占用的格 1
    db.insert_umbrella("OLD2", {"颜色": "蓝"})
    ok2, reason2, _ = db.apply_shelving(["OLD2"], {"OLD2": 1})
    assert not ok2 and reason2 == "slot_taken"

    # 迁移后的库可重复打开
    Database(str(db_path))
