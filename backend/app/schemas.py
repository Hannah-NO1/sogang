from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Union
from pydantic import BaseModel, Field

# ============================
# Flow graph
# ============================
class FlowNode(BaseModel):
    id: str
    label: str
    type: str = "default"
    position: Dict[str, float]


class FlowEdge(BaseModel):
    id: str
    source: str
    target: str
    label: Optional[str] = None


class FlowGraph(BaseModel):
    nodes: List[FlowNode]
    edges: List[FlowEdge]


# ============================
# Prompt config
# ============================
class PromptConfig(BaseModel):
    prompt_id: str
    name: str
    version: int
    locked: Dict[str, bool] = Field(default_factory=dict)
    prompts: Dict[str, str] = Field(default_factory=dict)  # system/policy/behavior
    tool_whitelist: List[str] = Field(default_factory=list)
    tags: List[str] = Field(default_factory=list)


# ============================
# Runs
# ============================
class RunStartRequest(BaseModel):
    prompt_id: str = "p2p_single_agent_v1"
    mode: Literal["single", "mas"] = "single"


class RunStartResponse(BaseModel):
    run_id: str


class RunControlResponse(BaseModel):
    run_id: str
    status: Literal["RUNNING", "PAUSED", "CANCELED", "DONE"]


class Event(BaseModel):
    event: str
    run_id: str
    ts: str
    agent_id: Optional[str] = None
    node_id: Optional[str] = None
    status: Optional[str] = None
    summary: Optional[str] = None
    payload: Optional[Dict[str, Any]] = None


# ============================
# Agent step (Decision + Explainability)
# ============================
Stage = Literal[
    "request",
    "approval_review",
    "approval_done",
    "request_fix",
    "contract",
    "po_hold",
    "po",
    "vendor",
    "receiving",
    "gr",
    "invoice",
    "match_3way",
    "billing_ok",
    "mismatch_fix",
    "payment",
    "done",
]


class AgentAction(BaseModel):
    # "ask" | "hold" | "block" | "proceed" | "update"(optional)
    type: str
    message: Optional[str] = None
    fields_needed: Optional[List[str]] = None


# ✅ 서버가 사람에게 "왜 멈추고/왜 통과했는지"를 보여주기 위해
#    결정/증거/타입 선택을 별도 구조로 내려주도록 스키마 확장
DecisionType = Literal["PROCEED", "ASK", "HOLD", "BLOCK"]
DecisionMode = Literal["TYPE0", "TYPE1", "TYPE2", "SCENARIO", "UNKNOWN"]


class Decision(BaseModel):
    # 인간이 검증 가능한 핵심
    decision_type: DecisionType
    final_next: Stage

    # 설명가능성(타입 0/1/2 선택 이유)
    type_selected: Optional[int] = None  # 0/1/2
    type_reason: Optional[str] = None
    mode: DecisionMode = "UNKNOWN"  # TYPE0/1/2/SCENARIO/UNKNOWN

    # 시나리오/룰 히트 정보
    hit_scenario_id: Optional[str] = None
    hit_rule_type: Optional[str] = None  # "TYPE0"|"TYPE1"|"TYPE2"|"SCENARIO" 등
    hits_count: Optional[int] = None
    policy_hit: Optional[bool] = None

    # 로그 기반 검증(사람이 읽을 수 있게)
    evidence: List[str] = Field(default_factory=list)

    # 프론트에서 표시하던 필드 호환 (있으면 그대로 사용)
    allowed_next: Optional[List[str]] = None
    llm_suggested_next: Optional[str] = None
    invalid_choice: Optional[bool] = None
    reason: Optional[str] = None  # 예: "ASK" / "HOLD" / "BLOCK" / "PROCEED"


class LlmDebug(BaseModel):
    used_llm: bool = False
    model: Optional[str] = None
    response_id: Optional[str] = None
    note: Optional[str] = None
    error: Optional[str] = None


# ✅ Stop/Loop 관련 정보를 서버가 내려주면(선택)
#    프론트/테스트에서 "왜 멈췄는지"를 더 명확히 검증 가능
StopReason = Literal[
    "NONE",
    "ASK_REQUIRED",
    "HOLD_AT_STAGE",
    "BLOCKED",
    "LOOP_GUARD",
]


class StopInfo(BaseModel):
    should_stop: bool = False
    reason: StopReason = "NONE"
    message: Optional[str] = None
    # 예: "same_stage_hold", "same_transition_repeat>=4"
    guard: Optional[str] = None


class AgentStepRequest(BaseModel):
    # ✅ 기존 코드에서 run_id null 이 문제였으니 optional 유지하되,
    #    서버에서는 가능한 한 항상 채워서 응답/로그에 남기도록 권장
    run_id: Optional[str] = None
    current_stage: Stage
    context: Dict[str, Any] = Field(default_factory=dict)
    policy_text: str = ""
    history: List[Dict[str, Any]] = Field(default_factory=list)


class AgentStepResponse(BaseModel):
    run_id: Optional[str] = None
    current_stage: Stage
    next_stage: Stage

    # 사람이 바로 이해할 수 있는 설명(단순 문장)
    reason: str

    # 수행해야 할 액션(입력 보완 요청 / 홀드 / 차단 / 진행 등)
    actions: List[AgentAction] = Field(default_factory=list)

    # ✅ "왜 이 결정을 했는지"를 구조화해 전달
    decision: Optional[Decision] = None

    # ✅ (현재는 no-LLM 이라도) 일관된 디버그 필드 유지
    llm_debug: Optional[LlmDebug] = None

    # 점수는 선택(현재 MVP에선 없어도 됨)
    confidence: Optional[float] = None

    # context 업데이트(서버가 수정한 값만 덮어쓰기)
    updated_context: Dict[str, Any] = Field(default_factory=dict)

    # ✅ Stop/Loop 방지 관련(선택)
    stop: Optional[StopInfo] = None
