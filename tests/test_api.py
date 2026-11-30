"""API 集成测试：登记→核对→追问→发还全流程，以及发还冲突与缺项语义。"""

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.seed import SAMPLE_UMBRELLAS


@pytest.fixture()
def client(tmp_path):
    app = create_app(db_path=str(tmp_path / "test.db"), seed=True)
    with TestClient(app) as c:
        yield c


def verify(client, answers):
    r = client.post("/claims/verify", json={"answers": answers})
    assert r.status_code == 200
    return r.json()


# ---- 样例库与核对流程 ----

def test_seed_loaded(client):
    rows = client.get("/umbrellas").json()
    assert [r["umbrella_no"] for r in rows] == [no for no, _ in SAMPLE_UMBRELLAS]
    assert all(r["status"] == "unclaimed" for r in rows)


def test_verify_missing_field_keeps_candidate_but_not_matched(client):
    # U004 缺「伞面颜色」：说伞面颜色=藏青不能排除它，但它的吻合项只有伞柄颜色 1 项
    data = verify(client, {"伞柄颜色": "黑", "伞面颜色": "藏青"})
    assert data["candidate_count"] == 4
    cand = {c["umbrella_no"]: c["matched_count"] for c in data["candidates"]}
    assert cand == {"U001": 2, "U002": 2, "U003": 2, "U004": 1}
    # 推荐追问「伞型」：最不利回答后只剩 2 把
    assert data["advice"]["type"] == "ask"
    assert data["advice"]["feature"] == "伞型"
    assert data["advice"]["worst_case_remaining"] == 2


def test_verify_narrows_to_unique(client):
    data = verify(client, {"伞柄颜色": "黑", "伞面颜色": "藏青", "伞型": "长柄"})
    assert [c["umbrella_no"] for c in data["candidates"]] == ["U001", "U003"]
    assert data["advice"]["type"] == "ask" and data["advice"]["feature"] == "品牌"
    data = verify(client, {"伞柄颜色": "黑", "伞面颜色": "藏青", "伞型": "长柄", "品牌": "蕉下"})
    assert [c["umbrella_no"] for c in data["candidates"]] == ["U003"]
    assert data["advice"]["type"] == "unique"


def test_verify_no_more_questions_goes_manual(client):
    # U002 缺品牌、U004 缺伞面颜色：四项问完后候选特征已全部问过
    data = verify(client, {"伞柄颜色": "黑", "伞面颜色": "藏青", "伞型": "折叠", "品牌": "天堂"})
    assert {c["umbrella_no"] for c in data["candidates"]} == {"U002", "U004"}
    assert data["advice"]["type"] == "manual_check"
    assert data["advice"]["reason"] == "no_more_questions"


# ---- 发还 ----

def return_payload(client, umbrella_no, answers):
    return client.post("/returns", json={"umbrella_no": umbrella_no, "answers": answers})


def test_return_success_then_leaves_pool(client):
    answers = {"伞柄颜色": "黑", "伞面颜色": "藏青", "伞型": "长柄", "品牌": "蕉下"}
    r = return_payload(client, "U003", answers)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["umbrella_no"] == "U003" and body["matched_count"] == 4
    assert client.get("/umbrellas/U003").json()["status"] == "claimed"
    # 已领的 U003 退出核对：同样的描述不再列出它
    data = verify(client, answers)
    assert "U003" not in [c["umbrella_no"] for c in data["candidates"]]
    # 重复发还被拒
    r2 = return_payload(client, "U003", answers)
    assert r2.status_code == 409 and r2.json()["detail"]["reason"] == "already_claimed"


def test_return_conflict_not_unique_keeps_status(client):
    r = return_payload(client, "U001", {"伞柄颜色": "黑", "伞面颜色": "藏青"})
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["reason"] == "not_unique"
    assert set(detail["candidates"]) == {"U001", "U002", "U003", "U004"}
    # 状态照旧：未发还、无发还记录
    assert client.get("/umbrellas/U001").json()["status"] == "unclaimed"
    assert client.get("/returns").json() == []


def test_return_conflict_insufficient_matches_keeps_status(client):
    # U009 缺「伞面颜色」：回答伞面颜色=蓝不能排除它，但缺项不计吻合 → 唯一候选仅 1 项吻合
    client.post("/umbrellas", json={"umbrella_no": "U009", "features": {"伞柄颜色": "灰"}})
    r = return_payload(client, "U009", {"伞柄颜色": "灰", "伞面颜色": "蓝"})
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["reason"] == "insufficient_matches"
    assert detail["matched_count"] == 1
    assert client.get("/umbrellas/U009").json()["status"] == "unclaimed"
    assert client.get("/returns").json() == []


def test_return_excluded_by_latest_registration(client):
    # 更新最新登记后重核：伞柄颜色改为棕，旧描述（黑）不再成立
    r = client.put("/umbrellas/U001", json={"features": {
        "伞柄颜色": "棕", "伞面颜色": "藏青", "伞型": "长柄", "品牌": "天堂"}})
    assert r.status_code == 200
    r = return_payload(client, "U001", {"伞柄颜色": "黑", "伞面颜色": "藏青", "伞型": "长柄"})
    assert r.status_code == 409
    assert r.json()["detail"]["reason"] == "excluded_by_answers"
    assert client.get("/umbrellas/U001").json()["status"] == "unclaimed"


def test_return_unknown_umbrella(client):
    r = return_payload(client, "U999", {"伞柄颜色": "黑"})
    assert r.status_code == 404
    assert r.json()["detail"]["reason"] == "umbrella_not_found"


def test_register_duplicate_conflict(client):
    r = client.post("/umbrellas", json={"umbrella_no": "U001", "features": {"伞柄颜色": "黑"}})
    assert r.status_code == 409


def test_full_desk_flow(client):
    """值班员视角完整流程：登记 → 核对追问 → 发还 → 记录可查。"""
    client.post("/umbrellas", json={"umbrella_no": "U010", "features": {
        "伞柄颜色": "蓝", "伞面颜色": "灰", "伞型": "折叠", "品牌": "小米"}})
    data = verify(client, {"伞柄颜色": "蓝"})
    assert [c["umbrella_no"] for c in data["candidates"]] == ["U010"]
    r = return_payload(client, "U010", {"伞柄颜色": "蓝", "伞面颜色": "灰"})
    assert r.status_code == 201
    records = client.get("/returns").json()
    assert len(records) == 1 and records[0]["umbrella_no"] == "U010"
    assert records[0]["matched_count"] == 2
