"""请求/响应模型。examples 直接出现在 /docs，便于值班员按样例演示。"""

from __future__ import annotations

from pydantic import BaseModel, Field

from .logic import RACK_SLOTS

REGISTER_EXAMPLE = {
    "umbrella_no": "U007",
    "features": {"伞柄颜色": "蓝", "伞面颜色": "藏青", "伞型": "折叠", "品牌": "天堂"},
}
VERIFY_EXAMPLE = {"answers": {"伞柄颜色": "黑", "伞面颜色": "藏青"}}
RETURN_EXAMPLE = {
    "umbrella_no": "U003",
    "answers": {"伞柄颜色": "黑", "伞面颜色": "藏青", "伞型": "长柄", "品牌": "蕉下"},
}
SHELVING_EXAMPLE = {"umbrella_nos": ["U007", "U008", "U009"]}


class UmbrellaIn(BaseModel):
    umbrella_no: str = Field(min_length=1, examples=[REGISTER_EXAMPLE["umbrella_no"]])
    features: dict[str, str] = Field(
        default_factory=dict,
        examples=[REGISTER_EXAMPLE["features"]],
        description="特征名 → 特征值；留空/缺登的项视为缺项",
    )


class FeaturesUpdate(BaseModel):
    features: dict[str, str] = Field(
        examples=[{"伞柄颜色": "黑", "伞面颜色": "藏青", "伞型": "长柄", "品牌": "天堂", "刻字": "XZ"}]
    )


class UmbrellaOut(BaseModel):
    umbrella_no: str
    features: dict[str, str]
    status: str
    slot: int | None = Field(default=None, description=f"当前格号（1..{RACK_SLOTS}）；未上架为 null")
    created_at: str
    updated_at: str


class VerifyIn(BaseModel):
    answers: dict[str, str] = Field(
        default_factory=dict,
        examples=[VERIFY_EXAMPLE["answers"]],
        description="认领人已累计说出的特征；空值视为未回答",
    )


class Candidate(BaseModel):
    umbrella_no: str
    matched_count: int = Field(description="与所述特征吻合的项数（缺项不计）")


class Advice(BaseModel):
    type: str = Field(description="ask=建议追问 | manual_check=人工核对 | unique=唯一候选 | no_candidate=无候选")
    reason: str | None = None
    feature: str | None = None
    worst_case_remaining: int | None = None
    message: str


class VerifyOut(BaseModel):
    candidate_count: int
    candidates: list[Candidate]
    advice: Advice


class ReturnIn(BaseModel):
    umbrella_no: str = Field(min_length=1, examples=[RETURN_EXAMPLE["umbrella_no"]])
    answers: dict[str, str] = Field(
        default_factory=dict,
        examples=[RETURN_EXAMPLE["answers"]],
        description="发还时认领人所述全部特征，按最新登记重核",
    )


class ReturnOut(BaseModel):
    id: int
    umbrella_no: str
    answers: dict[str, str]
    matched_count: int
    returned_at: str


# ---- 伞架批量上架 ----


class ShelvingIn(BaseModel):
    umbrella_nos: list[str] = Field(
        min_length=1,
        examples=[SHELVING_EXAMPLE["umbrella_nos"]],
        description="待上架伞号；须均已登记、待领（unclaimed）且尚未上架",
    )


class ShelvedItem(BaseModel):
    slot: int = Field(description=f"格号 1..{RACK_SLOTS}")
    umbrella_no: str


class ShelvingOut(BaseModel):
    shelved: list[ShelvedItem] = Field(description="本批落位结果，按格号升序")
    occupied_slots: int = Field(description="入账后架上已占用的格数")
    free_slots: int = Field(description="入账后剩余空格数")


class RackSlot(BaseModel):
    slot: int
    umbrella_no: str | None
    status: str | None = Field(default=None, description="该格有伞时的领取状态")
    features: dict[str, str] = Field(default_factory=dict)


class RackOut(BaseModel):
    total_slots: int
    occupied_slots: int
    free_slots: int
    slots: list[RackSlot]
