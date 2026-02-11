from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


Verdict = Literal["PASS", "HOLD", "REQUEST_MORE_INFO", "BLOCK"]


class EvidenceItem(BaseModel):
    type: Literal["RULE", "TOOL", "DOC", "CALC", "META"] = "META"
    id: Optional[str] = None  # rule_id, doc_id, tool_name 등
    summary: str
    data: Dict[str, Any] = Field(default_factory=dict)


class Decision(BaseModel):
    verdict: Verdict
    reason_codes: List[str] = Field(default_factory=list)
    rationale: str = ""
    missing_info: List[str] = Field(default_factory=list)
    evidence: List[EvidenceItem] = Field(default_factory=list)

    def is_blocking(self) -> bool:
        return self.verdict in ("BLOCK", "REQUEST_MORE_INFO", "HOLD")


class ScenarioContext(BaseModel):
    # 최소 예시. 네 프로젝트 필드에 맞게 확장
    run_id: str
    stage: str  # request/approval/po/gr/billing/payment 등
    requester_id: Optional[str] = None

    # 구매 핵심
    item_id: Optional[str] = None
    item_name: Optional[str] = None
    quantity: Optional[float] = None
    unit_price: Optional[float] = None
    total_amount: Optional[float] = None
    currency: Optional[str] = "KRW"
    vendor_id: Optional[str] = None

    # 텍스트(=Type1에서만 의미판단)
    justification: Optional[str] = None
    urgent_reason: Optional[str] = None

    # 문서/첨부
    attachments: List[Dict[str, Any]] = Field(default_factory=list)  # {doc_id, type, title, ...}

    # 업무 문서키 (3-way)
    po_id: Optional[str] = None
    gr_id: Optional[str] = None
    invoice_id: Optional[str] = None

    # 정책/설정(외부에서 주어짐)
    policy_version: str = "v1"

    # 실행 중 누적 정보
    tool_cache: Dict[str, Any] = Field(default_factory=dict)
    audit_log: List[Dict[str, Any]] = Field(default_factory=list)


class OrchestratorOutput(BaseModel):
    run_id: str
    stage: str
    type0: Optional[Decision] = None
    type1: Optional[Decision] = None
    type2: Optional[Decision] = None
    final: Decision
    audit_log: List[Dict[str, Any]] = Field(default_factory=list)


class RunRequest(BaseModel):
    context: ScenarioContext


class RunResponse(BaseModel):
    output: OrchestratorOutput
