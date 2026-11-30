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

#: 伞架格数（一排 12 格，格号 1..RACK_SLOTS）
RACK_SLOTS = 12


@dataclass
class Umbrella:
    umbrella_no: str
    features: dict[str, str]
    status: str = "unclaimed"  # unclaimed | claimed
    slot: int | None = None    # 已上架的格号；未上架为 None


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


# ---------------------------------------------------------------------------
# 伞架批量上架
#
# 规则：两把伞放入相邻格时，至少有一项「双方都登记且取值不同」的特征。
# 任一方缺登该项，或双方取值相同，都不算区分项。整批能一次排下才登记格号，
# 无解则不改动任何占位（由调用方保证不写库）。
# ---------------------------------------------------------------------------


def distinguishable(features_a: dict[str, str], features_b: dict[str, str]) -> bool:
    """相邻两把伞能否区分：存在一项双方都登记且取值不同的特征。"""
    return any(
        key in features_b and features_a[key] != features_b[key]
        for key in features_a
    )


def _ordered_batch(umbrellas: list[Umbrella]) -> list[Umbrella]:
    """待上架伞按伞号定序，保证求解结果可复现、便于测试断言。"""
    return sorted(umbrellas, key=lambda u: u.umbrella_no)


def greedy_first_fit(
    batch: list[Umbrella], occupied: dict[int, Umbrella]
) -> dict[str, int] | None:
    """对照用：严格按格号顺序取空格、按伞号顺序放伞的贪心。

    每把伞放进第一个「与左右邻居都可区分」的空格；放不下立即失败。
    贪心可能错过可行解——回溯求解器才是正式排位算法，本函数用于演示
    「有解、但按空格顺序摆不下」的情形和单元测试对照。
    """
    placement: dict[str, int] = {}
    free_slots = sorted(s for s in range(1, RACK_SLOTS + 1) if s not in occupied)

    def fits(slot: int, umbrella: Umbrella) -> bool:
        for neighbor_slot in (slot - 1, slot + 1):
            neighbor = occupied.get(neighbor_slot)
            if neighbor is None:
                continue
            if not distinguishable(umbrella.features, neighbor.features):
                return False
        return True

    for umbrella in _ordered_batch(batch):
        chosen = None
        for slot in free_slots:
            if slot in placement.values():
                continue
            if fits(slot, umbrella):
                chosen = slot
                break
        if chosen is None:
            return None
        placement[umbrella.umbrella_no] = chosen
        # 已占格含本批已落位的伞，供后续伞做邻居检查
        occupied = {**occupied, chosen: umbrella}
    return placement


def solve_placement(
    batch: list[Umbrella], occupied: dict[int, Umbrella]
) -> dict[str, int] | None:
    """回溯求解整批排位：返回 {伞号: 格号}；无解返回 None。

    逐把伞尝试每个空格，只接受与当前左右邻居都可区分的格；走不通就回退。
    架上原占位（occupied）保持不动。三项剪枝保证 12 格规模下快速收敛：

    - MRV：每步选可行格最少的待放伞；
    - 前向检查：任一待放伞已无可行格立即回退；
    - 失败状态记忆化：状态只取决于「本批已占格上的特征」与「剩余伞的特征多重集」，
      同特征伞互换不重复搜索。
    """
    ordered = _ordered_batch(batch)
    free_slots = sorted(s for s in range(1, RACK_SLOTS + 1) if s not in occupied)
    if len(ordered) > len(free_slots):
        return None

    fixed_slots = set(occupied)
    current = dict(occupied)  # 叠加本批已落位的伞
    placement: dict[str, int] = {}
    failed: set[tuple] = set()

    def fsig(features: dict[str, str]) -> tuple:
        return tuple(sorted(features.items()))

    def feasible_slots(umbrella: Umbrella) -> list[int]:
        slots = []
        for slot in free_slots:
            if slot in current:
                continue
            left = current.get(slot - 1)
            right = current.get(slot + 1)
            if left is not None and not distinguishable(umbrella.features, left.features):
                continue
            if right is not None and not distinguishable(umbrella.features, right.features):
                continue
            slots.append(slot)
        return slots

    def state_key() -> tuple:
        placed = tuple(
            sorted((slot, fsig(current[slot].features)) for slot in current if slot not in fixed_slots)
        )
        remaining = tuple(
            sorted(fsig(u.features) for u in ordered if u.umbrella_no not in placement)
        )
        return placed, remaining

    def backtrack() -> bool:
        if len(placement) == len(ordered):
            return True
        key = state_key()
        if key in failed:
            return False

        # MRV：可行格最少的待放伞优先；并列按伞号定序
        options: list[tuple[int, str, list[int], Umbrella]] = []
        for umbrella in ordered:
            if umbrella.umbrella_no in placement:
                continue
            slots = feasible_slots(umbrella)
            if not slots:  # 前向检查
                failed.add(key)
                return False
            options.append((len(slots), umbrella.umbrella_no, slots, umbrella))
        options.sort(key=lambda item: (item[0], item[1]))
        _, _, slots, umbrella = options[0]

        for slot in slots:
            current[slot] = umbrella
            placement[umbrella.umbrella_no] = slot
            if backtrack():
                return True
            del current[slot]
            del placement[umbrella.umbrella_no]

        failed.add(key)
        return False

    return dict(placement) if backtrack() else None


def validate_layout(occupied: dict[int, Umbrella]) -> list[dict[str, str]]:
    """提交前按最新登记复核整架布局，返回所有不可区分的相邻伞对。

    空列表表示布局合法。用于入账时确认并发改动没有让相邻两把伞变得无法区分。
    """
    conflicts: list[dict[str, str]] = []
    for slot in range(1, RACK_SLOTS):
        left, right = occupied.get(slot), occupied.get(slot + 1)
        if left is not None and right is not None and not distinguishable(
            left.features, right.features
        ):
            conflicts.append({
                "slot_a": slot,
                "umbrella_a": left.umbrella_no,
                "slot_b": slot + 1,
                "umbrella_b": right.umbrella_no,
            })
    return conflicts
