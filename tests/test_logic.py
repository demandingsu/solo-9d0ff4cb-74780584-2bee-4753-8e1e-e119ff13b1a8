"""核心规则单测：缺项语义、minimax 追问、人工核对、发还判定。"""

from app.logic import (
    Umbrella,
    build_advice,
    evaluate_return,
    find_candidates,
    is_candidate,
    match_count,
    normalize_features,
    recommend_question,
)


def U(no, features, status="unclaimed"):
    return Umbrella(no, features, status)


# ---- 缺项：不排除、不吻合 ----

def test_missing_field_does_not_exclude():
    assert is_candidate({"伞柄颜色": "黑"}, {"伞面颜色": "藏青"})


def test_conflicting_field_excludes():
    assert not is_candidate({"伞柄颜色": "黑"}, {"伞柄颜色": "棕"})


def test_missing_field_does_not_count_as_match():
    assert match_count({"伞柄颜色": "黑"}, {"伞柄颜色": "黑", "伞面颜色": "藏青"}) == 1


def test_empty_answer_is_treated_as_unasked():
    answers = normalize_features({"伞柄颜色": "黑", "伞面颜色": "  "})
    assert answers == {"伞柄颜色": "黑"}


def test_find_candidates_mixed():
    pool = [
        U("A", {"伞柄颜色": "黑", "伞面颜色": "藏青"}),
        U("B", {"伞柄颜色": "黑"}),                 # 缺伞面颜色 → 保留
        U("C", {"伞柄颜色": "棕", "伞面颜色": "藏青"}),  # 冲突 → 排除
    ]
    got = [u.umbrella_no for u in find_candidates(pool, {"伞柄颜色": "黑", "伞面颜色": "藏青"})]
    assert got == ["A", "B"]


# ---- 追问推荐（minimax）----

def test_recommend_prefers_even_split():
    # 与 README/样例库同构：伞型 把 4 把均分（最坏 2），品牌 最坏 3
    candidates = [
        U("U001", {"伞柄颜色": "黑", "伞面颜色": "藏青", "伞型": "长柄", "品牌": "天堂"}),
        U("U002", {"伞柄颜色": "黑", "伞面颜色": "藏青", "伞型": "折叠"}),
        U("U003", {"伞柄颜色": "黑", "伞面颜色": "藏青", "伞型": "长柄", "品牌": "蕉下"}),
        U("U004", {"伞柄颜色": "黑", "伞型": "折叠", "品牌": "天堂"}),
    ]
    answers = {"伞柄颜色": "黑", "伞面颜色": "藏青"}
    advice = recommend_question(candidates, answers)
    assert advice["type"] == "ask"
    assert advice["feature"] == "伞型"
    assert advice["worst_case_remaining"] == 2


def test_recommend_worst_case_keeps_all_goes_manual():
    # 两把登记完全一致：任何未问特征的最坏回答都留全部
    candidates = [
        U("A", {"伞柄颜色": "黑", "伞面颜色": "藏青"}),
        U("B", {"伞柄颜色": "黑", "伞面颜色": "藏青"}),
    ]
    advice = recommend_question(candidates, {"伞柄颜色": "黑"})
    assert advice["type"] == "manual_check"
    assert advice["reason"] == "worst_case_keeps_all"
    assert advice["worst_case_remaining"] == 2


def test_recommend_no_more_questions_goes_manual():
    candidates = [U("A", {"伞柄颜色": "黑"}), U("B", {"伞柄颜色": "黑"})]
    advice = recommend_question(candidates, {"伞柄颜色": "黑"})
    assert advice["type"] == "manual_check"
    assert advice["reason"] == "no_more_questions"


def test_missing_heavy_feature_is_bad_question():
    # 「图案」全部缺登（最坏 3），「伞型」可分（最坏 1）
    candidates = [
        U("A", {"伞型": "长柄"}),
        U("B", {"伞型": "折叠"}),
        U("C", {"伞型": "长柄", "图案": "格子"}),
    ]
    advice = recommend_question(candidates, {})
    assert advice["type"] == "ask"
    assert advice["feature"] == "伞型"


def test_build_advice_zero_and_one():
    assert build_advice([], {})["type"] == "no_candidate"
    assert build_advice([U("A", {})], {})["type"] == "unique"


# ---- 发还判定 ----

def test_return_ok_unique_and_two_matches():
    pool = [
        U("A", {"伞柄颜色": "黑", "伞面颜色": "藏青", "伞型": "长柄"}),
        U("B", {"伞柄颜色": "棕", "伞面颜色": "藏青"}),
    ]
    d = evaluate_return(pool, "A", {"伞柄颜色": "黑", "伞面颜色": "藏青"})
    assert d.ok and d.matched_count == 2


def test_return_fails_when_not_unique():
    pool = [
        U("A", {"伞柄颜色": "黑", "伞面颜色": "藏青"}),
        U("B", {"伞柄颜色": "黑", "伞面颜色": "藏青"}),
    ]
    d = evaluate_return(pool, "A", {"伞柄颜色": "黑", "伞面颜色": "藏青"})
    assert not d.ok and d.reason == "not_unique" and d.candidates == ["A", "B"]


def test_return_fails_when_excluded_by_latest_registration():
    pool = [U("A", {"伞柄颜色": "棕"})]
    d = evaluate_return(pool, "A", {"伞柄颜色": "黑"})
    assert not d.ok and d.reason == "excluded_by_answers"


def test_return_fails_with_fewer_than_two_matches():
    # 唯一候选但只靠缺项"幸存"：0 项吻合
    pool = [U("A", {"伞柄颜色": "灰"})]
    d = evaluate_return(pool, "A", {"伞面颜色": "蓝"})
    assert not d.ok and d.reason == "insufficient_matches" and d.matched_count == 0


def test_claimed_umbrella_leaves_pool_and_cannot_return_again():
    pool = [
        U("A", {"伞柄颜色": "黑", "伞面颜色": "藏青"}, status="claimed"),
        U("B", {"伞柄颜色": "黑", "伞面颜色": "藏青"}),
    ]
    # 已领的 A 退出核对：B 成为唯一候选
    d = evaluate_return(pool, "B", {"伞柄颜色": "黑", "伞面颜色": "藏青"})
    assert d.ok
    # A 重复发还被拒
    d2 = evaluate_return(pool, "A", {"伞柄颜色": "黑", "伞面颜色": "藏青"})
    assert not d2.ok and d2.reason == "already_claimed"


def test_return_unknown_umbrella():
    d = evaluate_return([], "ZZZ", {})
    assert not d.ok and d.reason == "umbrella_not_found"
