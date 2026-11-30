"""伞架排位纯函数单测：相邻可区分规则、贪心 vs 回溯、整架复核。"""

import pytest

from app.logic import (
    RACK_SLOTS,
    Umbrella,
    distinguishable,
    greedy_first_fit,
    solve_placement,
    validate_layout,
)


def U(no, features, slot=None, status="unclaimed"):
    return Umbrella(no, features, status=status, slot=slot)


# ---- 相邻可区分：至少一项双方都登记且取值不同 ----

def test_distinguishable_requires_mutually_registered_different_value():
    assert distinguishable({"颜色": "红"}, {"颜色": "蓝"})
    # 一方缺登：不算可区分
    assert not distinguishable({"颜色": "红"}, {"颜色": "红", "伞型": "长柄"})
    # 双方都登记但取值全相同：不可区分
    assert not distinguishable({"颜色": "红", "伞型": "折叠"}, {"颜色": "红", "伞型": "折叠"})
    # 共同登记项里只要有一项不同即可
    assert distinguishable(
        {"颜色": "红", "伞型": "折叠"},
        {"颜色": "红", "伞型": "长柄"},
    )
    # 无共同登记项：不可区分
    assert not distinguishable({"颜色": "红"}, {"伞型": "长柄"})


def test_distinguishable_is_symmetric():
    a = {"伞柄颜色": "黑"}
    b = {"伞柄颜色": "黑", "伞面颜色": "藏青"}
    assert not distinguishable(a, b)
    assert not distinguishable(b, a)
    assert distinguishable({"颜色": "红"}, {"颜色": "蓝"}) == distinguishable(
        {"颜色": "蓝"}, {"颜色": "红"}
    )


# ---- 回溯求解基础行为 ----

def test_solve_empty_rack_two_distinguishable():
    batch = [U("A", {"颜色": "红"}), U("B", {"颜色": "蓝"})]
    assert solve_placement(batch, {}) == {"A": 1, "B": 2}


def test_solve_identical_umbrellas_use_non_adjacent_slots():
    # 两把完全同特征：相邻不可区分，但可隔开放
    batch = [U("A", {"颜色": "红"}), U("B", {"颜色": "红"})]
    placement = solve_placement(batch, {})
    assert placement is not None
    assert abs(placement["A"] - placement["B"]) > 1


def test_solve_identical_umbrellas_no_room_when_slots_consecutive():
    # 只剩两个连续空格，同特征伞无法相邻 → 无解
    occupied = {s: U(f"F{s:02d}", {"颜色": "蓝"}, slot=s) for s in range(1, 11)}
    batch = [U("A", {"颜色": "红"}), U("B", {"颜色": "红"})]
    assert solve_placement(batch, occupied) is None


def test_solve_batch_larger_than_free_slots():
    occupied = {s: U(f"F{s:02d}", {"颜色": "蓝"}, slot=s) for s in range(1, RACK_SLOTS)}
    batch = [U("A", {"颜色": "红"}), U("B", {"颜色": "红"})]
    assert solve_placement(batch, occupied) is None


def test_solve_respects_existing_occupied_slots():
    occupied = {1: U("F01", {"颜色": "红"}, slot=1)}
    batch = [U("A", {"颜色": "红"})]  # 与 F01 不可区分，不能进 2 格
    assert solve_placement(batch, occupied) == {"A": 3}


def test_solve_deterministic_regardless_of_input_order():
    occupied = {5: U("F05", {"颜色": "红"}, slot=5)}
    batch = [U("B", {"颜色": "蓝"}), U("A", {"颜色": "红"}), U("C", {"颜色": "蓝"})]
    first = solve_placement(batch, occupied)
    second = solve_placement(list(reversed(batch)), occupied)
    assert first == second  # 内部按伞号定序，与传入顺序无关


# ---- 关键对照：有解，但严格按空格顺序的贪心摆不下 ----

def build_greedy_trap():
    """空段为格 1..4，格 5 固定红伞 F05（格 6..12 红蓝交替补齐，自身合法）。

    批内 2 红 2 蓝、伞号顺序 B1/B2/R1/R2，只有「颜色」一个特征。
    可行排法：红 1、3，蓝 2、4（格 4 蓝与 F05 红可区分）。
    """
    occupied = {5: U("F05", {"颜色": "红"}, slot=5)}
    for slot in range(6, RACK_SLOTS + 1):
        occupied[slot] = U(
            f"F{slot:02d}",
            {"颜色": "蓝" if slot % 2 == 0 else "红"},
            slot=slot,
        )
    batch = [
        U("B1", {"颜色": "蓝"}),
        U("B2", {"颜色": "蓝"}),
        U("R1", {"颜色": "红"}),
        U("R2", {"颜色": "红"}),
    ]
    return occupied, batch


def test_greedy_first_fit_fails_but_backtracking_succeeds():
    occupied, batch = build_greedy_trap()

    # 贪心（伞号 B1→R2、空格 1→4 取第一个可放格）：
    # B1→1，B2 不能进 2（贴 B1）→3，R1→2，R2 只剩 4 但与 F05(红) 不可区分 → 失败
    assert greedy_first_fit(batch, occupied) is None

    # 同一数据，回溯有解
    placement = solve_placement(batch, occupied)
    assert placement is not None
    assert sorted(placement.values()) == [1, 2, 3, 4]

    # 独立用整架校验复核：所有相邻伞对都可区分（含与 F05 的边界）
    layout = dict(occupied)
    by_no = {u.umbrella_no: u for u in batch}
    for no, slot in placement.items():
        layout[slot] = by_no[no]
    assert validate_layout(layout) == []

    # 回溯方案：两把红伞落在 1/3（互不相邻、不贴 F05），蓝伞 2/4
    red_slots = sorted(slot for no, slot in placement.items() if by_no[no].features["颜色"] == "红")
    blue_slots = sorted(slot for no, slot in placement.items() if by_no[no].features["颜色"] == "蓝")
    assert red_slots == [1, 3]
    assert blue_slots == [2, 4]


# ---- 整架布局复核 ----

def test_validate_layout_detects_indistinguishable_neighbors():
    layout = {
        1: U("A", {"颜色": "红"}, slot=1),
        2: U("B", {"颜色": "红"}, slot=2),                    # 冲突：同色相邻
        4: U("C", {"颜色": "蓝"}, slot=4),
        5: U("D", {"颜色": "蓝", "伞型": "长柄"}, slot=5),    # 冲突：共同项同值
    }
    conflicts = validate_layout(layout)
    pairs = {(c["umbrella_a"], c["umbrella_b"]) for c in conflicts}
    assert pairs == {("A", "B"), ("C", "D")}
    assert all(1 <= c["slot_a"] < c["slot_b"] <= RACK_SLOTS for c in conflicts)


def test_validate_layout_clean_with_empty_gap():
    layout = {
        1: U("A", {"颜色": "红"}, slot=1),
        2: U("B", {"颜色": "蓝"}, slot=2),
        4: U("C", {"颜色": "红"}, slot=4),  # 格 3 空，C 与 B 不相邻
    }
    assert validate_layout(layout) == []


def test_full_rack_alternating_is_feasible():
    # 12 把红蓝交替：整架摆满且无冲突
    batch = [U(f"U{i:02d}", {"颜色": "红" if i % 2 else "蓝"}) for i in range(1, 13)]
    placement = solve_placement(batch, {})
    assert placement is not None and len(placement) == 12
    layout = {
        slot: next(u for u in batch if u.umbrella_no == no)
        for no, slot in placement.items()
    }
    assert validate_layout(layout) == []


def test_too_many_same_color_makes_full_rack_impossible():
    # 7 红 5 蓝放 12 格：红伞必须被蓝伞隔断，12 格最多放 6 红 → 无解
    batch = [U(f"R{i}", {"颜色": "红"}) for i in range(7)] + [
        U(f"B{i}", {"颜色": "蓝"}) for i in range(5)
    ]
    assert solve_placement(batch, {}) is None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
