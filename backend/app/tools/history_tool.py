# backend/app/tools/history_tool.py
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class PaymentRecord:
    vendor_id: str
    invoice_no: str
    amount: int
    status: str  # "PAID" | "PARTIAL" | "CANCELLED"
    paid_amount: int


class HistoryTool:
    """
    Type2(누적/패턴) 시나리오용 이력 조회.
    - 지금은 req.history(프론트가 넘기는 최근 12개 로그)만 활용하는 '가짜' 구현.
    - 실제 운영은 DB/웨어하우스 조회로 교체.
    """

    def find_payment_records(
        self,
        vendor_id: Optional[str],
        invoice_no: Optional[str],
        history: List[Dict[str, Any]],
    ) -> List[PaymentRecord]:
        if not vendor_id or not invoice_no:
            return []

        # 데모: history 안에 payment 관련 컨텍스트 스냅샷이 있었다고 가정해 검색
        # (실제론 DB 조회)
        records: List[PaymentRecord] = []
        for h in history:
            ctx = h.get("context_snapshot") or {}
            if ctx.get("vendor_id") == vendor_id and ctx.get("invoice_no") == invoice_no:
                records.append(
                    PaymentRecord(
                        vendor_id=vendor_id,
                        invoice_no=invoice_no,
                        amount=int(ctx.get("amount") or 0),
                        status=str(ctx.get("payment_status") or "PAID"),
                        paid_amount=int(ctx.get("paid_amount") or int(ctx.get("amount") or 0)),
                    )
                )
        return records

    def tool_evidence(self, name: str, detail: Dict[str, Any]) -> str:
        return f"tool:{name}|" + ",".join([f"{k}={v}" for k, v in detail.items()])
