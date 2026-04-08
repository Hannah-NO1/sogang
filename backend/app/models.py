from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field, model_validator


Verdict = Literal["PASS", "HOLD", "REQUEST_MORE_INFO", "BLOCK"]


# ── Evidence ──────────────────────────────────────────────────────────

class EvidenceItem(BaseModel):
    type: Literal["RULE", "TOOL", "DOC", "CALC", "META"] = "META"
    id: Optional[str] = None
    summary: str
    data: Dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _id_required_for_typed(self) -> EvidenceItem:
        if self.type in ("RULE", "TOOL", "DOC") and not (self.id or "").strip():
            raise ValueError(f"EvidenceItem.id는 type='{self.type}'일 때 필수입니다.")
        return self


# ── Decision ──────────────────────────────────────────────────────────

class Decision(BaseModel):
    verdict: Verdict
    reason_codes: List[str] = Field(default_factory=list)
    rationale: str = ""
    missing_info: List[str] = Field(default_factory=list)
    evidence: List[EvidenceItem] = Field(default_factory=list)

    def is_blocking(self) -> bool:
        """BLOCK / HOLD — 워크플로우를 즉시 중단해야 하는 경우."""
        return self.verdict in ("BLOCK", "HOLD")

    def needs_more_info(self) -> bool:
        """REQUEST_MORE_INFO — 보완 요청. hard block과 구분."""
        return self.verdict == "REQUEST_MORE_INFO"

    def is_stopped(self) -> bool:
        """PASS 외 모든 경우 — 다음 단계로 진행 불가."""
        return self.verdict != "PASS"


# ── ScenarioContext (입력 전용) ────────────────────────────────────────

class ScenarioContext(BaseModel):
    # 실행 식별
    run_id: str
    stage: str  # request / approval / po / gr / billing / payment

    # 요청자
    requester_id: Optional[str] = None

    # 구매 핵심
    item_id:      Optional[str]   = None
    item_name:    Optional[str]   = None
    quantity:     Optional[float] = Field(default=None, gt=0)
    unit_price:   Optional[float] = Field(default=None, ge=0)
    total_amount: Optional[float] = Field(default=None, ge=0)
    currency:     str             = "KRW"
    vendor_id:    Optional[str]   = None

    # 텍스트 (Type1 의미 판단용)
    justification: Optional[str] = None
    urgent_reason: Optional[str] = None

    # 문서/첨부
    attachments: List[Dict[str, Any]] = Field(default_factory=list)

    # 업무 문서 키 (3-way match)
    po_id:      Optional[str] = None
    gr_id:      Optional[str] = None
    invoice_id: Optional[str] = None

    # 정책/설정 (외부에서 주어짐)
    policy_version: str = "v1"

    # ── 실행 상태는 RunState로 분리 ──
    # 하위 호환을 위해 필드는 유지하되 RunState 사용을 권장
    tool_cache: Dict[str, Any] = Field(default_factory=dict)
    audit_log:  List[Dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_total_amount(self) -> ScenarioContext:
        """
        unit_price와 quantity가 모두 있을 때 total_amount 일관성 검증.
        허용 오차: 1원 (부동소수점 오차 흡수).
        total_amount가 없으면 자동 계산.
        """
        if self.unit_price is not None and self.quantity is not None:
            calculated = round(self.unit_price * self.quantity, 2)
            if self.total_amount is None:
                object.__setattr__(self, "total_amount", calculated)
            elif abs(self.total_amount - calculated) > 1.0:
                raise ValueError(
                    f"total_amount({self.total_amount}) ≠ "
                    f"unit_price({self.unit_price}) × quantity({self.quantity}) "
                    f"= {calculated}"
                )
        return self


# ── RunState (실행 상태 — ScenarioContext와 분리) ──────────────────────

class RunState(BaseModel):
    """
    Orchestrator가 실행 중에 누적하는 상태.
    ScenarioContext(입력)와 분리해 각 모델의 역할을 명확히.
    """
    tool_cache: Dict[str, Any] = Field(default_factory=dict)
    audit_log:  List[Dict[str, Any]] = Field(default_factory=list)


# ── PhaseDecisions ────────────────────────────────────────────────────

class PhaseDecisions(BaseModel):
    """
    type0/1/2 결과를 묶어 유효한 조합을 강제.
    최소 하나는 있어야 final Decision을 만들 수 있음.
    """
    type0: Optional[Decision] = None
    type1: Optional[Decision] = None
    type2: Optional[Decision] = None

    @model_validator(mode="after")
    def _at_least_one(self) -> PhaseDecisions:
        if not any([self.type0, self.type1, self.type2]):
            raise ValueError("type0 / type1 / type2 중 최소 하나는 있어야 합니다.")
        return self


# ── OrchestratorOutput ────────────────────────────────────────────────

class OrchestratorOutput(BaseModel):
    run_id: str
    stage:  str
    phases: PhaseDecisions
    final:  Decision
    audit_log: List[Dict[str, Any]] = Field(default_factory=list)

    # 하위 호환 접근자 — 기존 코드가 .type0/.type1/.type2를 참조하는 경우
    @property
    def type0(self) -> Optional[Decision]:
        return self.phases.type0

    @property
    def type1(self) -> Optional[Decision]:
        return self.phases.type1

    @property
    def type2(self) -> Optional[Decision]:
        return self.phases.type2


# ── API 요청/응답 ──────────────────────────────────────────────────────

class RunRequest(BaseModel):
    context: ScenarioContext


class RunResponse(BaseModel):
    output: OrchestratorOutput