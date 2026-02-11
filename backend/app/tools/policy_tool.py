# backend/app/tools/policy_tool.py
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict


@dataclass(frozen=True)
class PolicySnapshot:
    """
    '외부에서 주어진 값'의 읽기 전용 스냅샷.
    - 실제 운영에서는 DB/Config/FeatureFlag에서 불러오게 바꾸면 됨.
    """
    min_lead_days: int = 7                 # 예: 최소 처리 리드타임(일)
    budget_tier_thresholds: tuple = (5_000_000, 10_000_000, 20_000_000)  # 금액 구간 예시
    allowed_vendor_account_only: bool = True  # 벤더 마스터 계좌만 허용


class PolicyTool:
    def get_policy(self) -> PolicySnapshot:
        # 지금은 하드코딩이지만 "외부에서 세팅된 값"이라고 가정
        return PolicySnapshot()

    def as_dict(self) -> Dict[str, Any]:
        p = self.get_policy()
        return {
            "min_lead_days": p.min_lead_days,
            "budget_tier_thresholds": list(p.budget_tier_thresholds),
            "allowed_vendor_account_only": p.allowed_vendor_account_only,
        }
