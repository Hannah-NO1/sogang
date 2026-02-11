from __future__ import annotations

from typing import List

from app.models import Decision, EvidenceItem, ScenarioContext
from app.core.policy import CheckSpec
from app.core.audit_logger import tool_evidence
from app.tools.history_tool import HistoryTool


class AnomalyDetector:
    """
    Type2 ONLY (누적/기간/패턴 기반)
    - 히스토리 조회 툴을 호출하여 패턴 탐지
    - 결과는 구조화 + evidence
    """

    def __init__(self, history: HistoryTool):
        self.history = history

    def run(self, ctx: ScenarioContext, checks: List[CheckSpec]) -> Decision:
        evidence: List[EvidenceItem] = []
        for c in checks:
            if c.id == "SPLIT_PURCHASE_PATTERN":
                window_days = int(c.params.get("window_days", 30))
                max_count = int(c.params.get("max_count", 5))

                purchases = self.history.get_purchases(
                    requester_id=ctx.requester_id,
                    vendor_id=ctx.vendor_id,
                    item_id=ctx.item_id,
                    window_days=window_days,
                )
                evidence.append(tool_evidence("history.get_purchases", "Fetched purchase history", {"window_days": window_days, "count": len(purchases), "items": purchases}))

                if len(purchases) >= max_count:
                    return Decision(
                        verdict="HOLD",
                        reason_codes=["SPLIT_PURCHASE_SUSPECTED"],
                        rationale=f"{window_days}일 내 동일 품목/벤더 구매가 {len(purchases)}건으로 임계치({max_count}) 이상입니다.",
                        evidence=evidence,
                    )
            else:
                return Decision(
                    verdict="HOLD",
                    reason_codes=["TYPE2_CHECK_MISCONFIGURED"],
                    rationale=f"Type2 체크 정의에 알 수 없는 항목이 포함됨: {c.id}",
                    evidence=evidence + [tool_evidence("type2", "unknown check id", {"check_id": c.id})],
                )

        return Decision(verdict="PASS", rationale="Type2 탐지 항목에서 이상 징후가 없습니다.", evidence=evidence)
