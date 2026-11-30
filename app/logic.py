"""认领核对核心逻辑（纯函数，便于单测）。

规则（对应需求）：
- 登记缺项：不能排除候选，也不算吻合。
- 候选多把时推荐一项未问特征，使"最不利的回答"留下的候选尽量少（minimax）。
- 无题可问，或任何特征的最坏回答仍留全部候选 → 提示人工核对。
- 发还：指定伞号仍是唯一候选且至少两项吻合才允许登记发还；已领的伞退出核对。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

#: 发还通过所需的最少吻合项数
MIN_MATCHES = 2


@dataclass
class Umbrella:
    umbrella_no: str
    features: dict[str, str]
    status: str = "unclaimed"  # unclaimed | claimed


def normalize_features(raw: dict[str, Any] | None) -> dict[str, str]:
    """清洗特征字典：键值转字符串并去空白；空值视为未登记（缺项）。"""
    cleaned: dict[str, str] = {}
    for key, value in (raw or {}).items():
        k = str(key).strip()
        v = str(value).strip()
        if k and v:
            cleaned[k] = v
    return cleaned


def is_candidate(features: dict[str, str], answers: dict[str, str]) -> bool:
    """登记与所述特征冲突才排除；登记缺项不排除。"""
    return all(k not in features or features[k] == v for k, v in answers.items())


def match_count(features: dict[str, str], answers: dict[str, str]) -> int:
    """吻合项数：仅"已登记且一致"计入；缺项不算吻合。"""
    return sum(1 for k, v in answers.items() if k in features and features[k] == v)


def find_candidates(umbrellas: list[Umbrella], answers: dict[str, str]) -> list[Umbrella]:
    return [u for u in umbrellas if is_candidate(u.features, answers)]


def _worst_case_remaining(candidates: list[Umbrella], feature: str) -> int:
    """若追问 feature，最不利回答后剩余的候选数。

    认领人回答 v 后，剩余候选 = 登记为 v 的 + 该项缺登的（缺项不能排除）。
    回答一个候选中未出现过的值时只剩缺登者，不会比已见值更糟，
    故最坏情况取所有已见回答值中的最大剩余数。
    """
    values = {u.features[feature] for u in candidates if feature in u.features}
    missing = sum(1 for u in candidates if feature not in u.features)
    if not values:
        return missing  # 全部缺登：任何回答都留下全部候选
    return max(
        sum(1 for u in candidates if feature not in u.features or u.features[feature] == v)
        for v in values
    )


def recommend_question(candidates: list[Umbrella], answers: dict[str, str]) -> dict[str, Any]:
    """在候选 >1 时推荐下一问；返回建议字典（type: ask | manual_check）。"""
    asked = set(answers)
    unasked = sorted({k for u in candidates for k in u.features} - asked)
    if not unasked:
        return {
            "type": "manual_check",
            "reason": "no_more_questions",
            "feature": None,
            "worst_case_remaining": None,
            "message": "已没有可追问的登记特征，请人工核对。",
        }
    # minimax：选最坏回答后剩余候选最少的特征；并列时优先区分度（取值数）高者，再按特征名定序
    best_feature, best_worst, best_groups = "", len(candidates) + 1, -1
    for feature in unasked:
        worst = _worst_case_remaining(candidates, feature)
        groups = len({u.features[feature] for u in candidates if feature in u.features})
        if (worst, -groups, feature) < (best_worst, -best_groups, best_feature):
            best_feature, best_worst, best_groups = feature, worst, groups
    if best_worst >= len(candidates):
        return {
            "type": "manual_check",
            "reason": "worst_case_keeps_all",
            "feature": best_feature,
            "worst_case_remaining": best_worst,
            "message": "剩余特征无法缩小范围（最不利回答仍留全部候选），请人工核对。",
        }
    return {
        "type": "ask",
        "reason": None,
        "feature": best_feature,
        "worst_case_remaining": best_worst,
        "message": f"建议追问「{best_feature}」，最不利回答后最多剩 {best_worst} 把候选。",
    }


def build_advice(candidates: list[Umbrella], answers: dict[str, str]) -> dict[str, Any]:
    """核对建议：0 / 1 / 多把候选三种情形。"""
    if not candidates:
        return {
            "type": "no_candidate",
            "reason": None,
            "feature": None,
            "worst_case_remaining": None,
            "message": "没有与所述特征相符的未领取雨伞。",
        }
    if len(candidates) == 1:
        return {
            "type": "unique",
            "reason": None,
            "feature": None,
            "worst_case_remaining": None,
            "message": "唯一候选，可凭所述特征办理发还核对。",
        }
    return recommend_question(candidates, answers)


@dataclass
class ReturnDecision:
    ok: bool
    reason: str | None
    message: str
    umbrella_no: str
    matched_count: int = 0
    candidates: list[str] = field(default_factory=list)


def evaluate_return(
    umbrellas: list[Umbrella], umbrella_no: str, answers: dict[str, str]
) -> ReturnDecision:
    """按最新登记重核指定伞号：仍是唯一候选且至少 MIN_MATCHES 项吻合才通过。

    已领的伞退出核对池；任何失败都不改动领取状态（由调用方保证不写库）。
    """
    target = next((u for u in umbrellas if u.umbrella_no == umbrella_no), None)
    if target is None:
        return ReturnDecision(False, "umbrella_not_found", f"伞号 {umbrella_no} 不存在。", umbrella_no)
    if target.status == "claimed":
        return ReturnDecision(False, "already_claimed", f"伞号 {umbrella_no} 已发还，退出核对。", umbrella_no)

    pool = [u for u in umbrellas if u.status == "unclaimed"]
    candidates = find_candidates(pool, answers)
    candidate_nos = [u.umbrella_no for u in candidates]
    matched = match_count(target.features, answers)

    if umbrella_no not in candidate_nos:
        return ReturnDecision(
            False, "excluded_by_answers",
            "所述特征与最新登记冲突，该伞已被排除。", umbrella_no, matched, candidate_nos,
        )
    if len(candidates) > 1:
        return ReturnDecision(
            False, "not_unique",
            f"候选不唯一（剩 {len(candidates)} 把），不能发还。", umbrella_no, matched, candidate_nos,
        )
    if matched < MIN_MATCHES:
        return ReturnDecision(
            False, "insufficient_matches",
            f"仅 {matched} 项吻合，不足 {MIN_MATCHES} 项，不能发还。", umbrella_no, matched, candidate_nos,
        )
    return ReturnDecision(True, None, "核对通过，准予发还。", umbrella_no, matched, candidate_nos)
