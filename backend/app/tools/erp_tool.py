from __future__ import annotations

from typing import Any, Dict, Optional


class ERPTool:
    """
    PO/GR/Invoice 조회 툴 (예시 스텁)
    """

    def get_po(self, po_id: str) -> Dict[str, Any]:
        return {"po_id": po_id, "total_amount": 1000.0, "currency": "KRW", "quantity": 1, "unit_price": 1000.0}

    def get_gr(self, gr_id: str) -> Dict[str, Any]:
        return {"gr_id": gr_id, "total_amount": 1000.0, "currency": "KRW", "quantity": 1}

    def get_invoice(self, invoice_id: str) -> Dict[str, Any]:
        return {"invoice_id": invoice_id, "total_amount": 1000.0, "currency": "KRW", "quantity": 1, "tax": 0.0}
