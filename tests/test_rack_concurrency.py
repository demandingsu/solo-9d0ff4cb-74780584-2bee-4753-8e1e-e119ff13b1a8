"""并发场景集成测试：真实 uvicorn 服务 + 两个 httpx 客户端（每用例独立库）。

TestClient 的 anyio portal 是单线程的，无法在一个请求在途时从另一线程再发 HTTP；
这里直接起 uvicorn（同步路由走线程池），用两个独立客户端模拟两位值班员同时操作，
真正验证「排位计算期间他人发还/改登记/上架，入账事务复核整批退回」。
"""

from __future__ import annotations

import os
import socket
import tempfile
import threading
import time

import httpx
import pytest
import uvicorn

from app.main import create_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def server():
    db_dir = tempfile.mkdtemp(prefix="rack-conc-")
    db_path = os.path.join(db_dir, "conc.db")
    app = create_app(db_path=db_path, seed=False)
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server_obj = uvicorn.Server(config)
    thread = threading.Thread(target=server_obj.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"

    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            with httpx.Client(timeout=2) as probe:
                if probe.get(base + "/").status_code == 200:
                    break
        except httpx.TransportError:
            time.sleep(0.1)
    else:  # pragma: no cover
        pytest.skip("本机 uvicorn 未能在限时内启动")

    with httpx.Client(base_url=base, timeout=15) as client:
        yield client

    server_obj.should_exit = True
    thread.join(timeout=5)


def register(client, no, features):
    r = client.post("/umbrellas", json={"umbrella_no": no, "features": features})
    assert r.status_code == 201, r.text


def shelve(client, nos, delay=None):
    headers = {"X-Shelving-Delay-Seconds": str(delay)} if delay is not None else {}
    return client.post("/shelving/batches", json={"umbrella_nos": nos}, headers=headers)


def slot_map(client):
    return {
        s["umbrella_no"]: s["slot"]
        for s in client.get("/rack").json()["slots"]
        if s["umbrella_no"]
    }


def test_concurrent_claim_mid_calculation_rejects_batch(server):
    # CA 给足 2 项可吻合特征；CB 在「伞柄颜色」上与答案冲突，保证发还核对时 CA 唯一
    register(server, "CA", {"伞柄颜色": "紫", "伞面颜色": "橙"})
    register(server, "CB", {"伞柄颜色": "灰", "颜色": "蓝"})

    holder = {}

    def worker():
        holder["r"] = shelve(server, ["CA", "CB"], delay=1.0)

    t = threading.Thread(target=worker)
    t.start()
    t.join(0.35)
    # 计算等待期间，另一客户端把 CA 发还
    ret = server.post(
        "/returns",
        json={"umbrella_no": "CA", "answers": {"伞柄颜色": "紫", "伞面颜色": "橙"}},
    )
    assert ret.status_code == 201, ret.text
    t.join()

    r = holder["r"]
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["reason"] == "umbrella_already_claimed"
    assert detail["retry"] is True and "重试" in detail["hint"]
    assert slot_map(server) == {}
    assert server.get("/umbrellas/CB").json()["slot"] is None


def test_concurrent_slot_taken_mid_calculation_rejects_batch(server):
    register(server, "SX", {"颜色": "红"})
    register(server, "SY", {"颜色": "蓝"})
    register(server, "SW", {"颜色": "绿"})

    holder = {}

    def worker():
        holder["r"] = shelve(server, ["SX", "SY"], delay=1.0)

    t = threading.Thread(target=worker)
    t.start()
    t.join(0.35)
    # 另一客户端把 SW 抢先上架（占掉计划中的格 1）
    assert shelve(server, ["SW"]).status_code == 201
    t.join()

    r = holder["r"]
    assert r.status_code == 409
    assert r.json()["detail"]["reason"] == "slot_taken"
    assert slot_map(server) == {"SW": 1}


def test_concurrent_feature_change_adjacency_conflict_rejects_batch(server):
    register(server, "SF", {"颜色": "红"})
    assert shelve(server, ["SF"]).status_code == 201  # SF 在格 1
    register(server, "SA", {"颜色": "蓝"})             # 计划 SA→格 2（蓝贴红可分）

    holder = {}

    def worker():
        holder["r"] = shelve(server, ["SA"], delay=1.0)

    t = threading.Thread(target=worker)
    t.start()
    t.join(0.35)
    # 等待期间把 SF 的登记改成蓝：SF(蓝,1) 与 SA(蓝,2) 不再可区分
    upd = server.put("/umbrellas/SF", json={"features": {"颜色": "蓝"}})
    assert upd.status_code == 200
    t.join()

    r = holder["r"]
    assert r.status_code == 409
    assert r.json()["detail"]["reason"] == "adjacency_conflict"
    assert slot_map(server) == {"SF": 1}


def test_concurrent_feature_change_makes_batch_unsolvable(server):
    # 红蓝交替占掉格 1..10，只剩相邻的 11/12
    for i in range(10):
        register(server, f"PP{i:02d}", {"颜色": "红" if i % 2 == 0 else "蓝"})
    assert shelve(server, [f"PP{i:02d}" for i in range(10)]).status_code == 201
    register(server, "PX", {"颜色": "红"})
    register(server, "PY", {"颜色": "蓝"})

    holder = {}

    def worker():
        holder["r"] = shelve(server, ["PX", "PY"], delay=1.0)

    t = threading.Thread(target=worker)
    t.start()
    t.join(0.35)
    # 等待期间把 PY 改成与 PX 同色：仅剩相邻两格、同色不可区分 → 最新登记下无解
    assert server.put("/umbrellas/PY", json={"features": {"颜色": "红"}}).status_code == 200
    t.join()

    r = holder["r"]
    assert r.status_code == 409
    assert r.json()["detail"]["reason"] == "no_feasible_placement"
    assert server.get("/umbrellas/PX").json()["slot"] is None
    assert server.get("/umbrellas/PY").json()["slot"] is None
    assert server.get("/rack").json()["occupied_slots"] == 10


def test_retry_after_concurrent_change_succeeds(server):
    register(server, "RX", {"颜色": "红"})
    register(server, "RY", {"颜色": "蓝"})
    register(server, "RW", {"颜色": "绿"})

    holder = {}

    def worker():
        holder["r"] = shelve(server, ["RX", "RY"], delay=1.0)

    t = threading.Thread(target=worker)
    t.start()
    t.join(0.35)
    assert shelve(server, ["RW"]).status_code == 201  # RW 占格 1
    t.join()
    assert holder["r"].status_code == 409

    # 按最新架位重试：RW(绿,1) 之后 RX→2、RY→3
    r = shelve(server, ["RX", "RY"])
    assert r.status_code == 201, r.text
    assert slot_map(server) == {"RW": 1, "RX": 2, "RY": 3}
