# backend/app/tools/masterdata_tool.py
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Dict, Any


@dataclass(frozen=True)
class VendorMaster:
    vendor_id: str
    registered_account: str
    is_registered: bool = True


class MasterDataTool:
    """
    실제 운영에서는 ERP/MDM 조회를 하게 될 자리.
    지금은 데모용으로 context 기반/고정값 반환.
    """

    def get_vendor_master(self, vendor_id: Optional[str]) -> Optional[VendorMaster]:
        if not vendor_id:
            return None
        # 데모: vendor_id가 있으면 등록된 것으로 가정
        return VendorMaster(vendor_id=vendor_id, registered_account="111-222-333")

    def required_approval_role_by_budget(self, budget: int) -> str:
        # 데모: 금액에 따라 요구 역할이 달라진다고 가정
        if budget >= 20_000_000:
            return "HQ_HEAD"
        if budget >= 10_000_000:
            return "DIVISION_HEAD"
        if budget >= 5_000_000:
            return "DEPT_HEAD"
        return "TEAM_LEAD"

    def tool_evidence(self, name: str, detail: Dict[str, Any]) -> str:
        # evidence 문자열 포맷(로그용)
        return f"tool:{name}|" + ",".join([f"{k}={v}" for k, v in detail.items()])
