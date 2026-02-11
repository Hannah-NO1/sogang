from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class CheckSpec:
    id: str
    type: str  # "type0" | "type1" | "type2"
    params: Dict[str, Any]


@dataclass(frozen=True)
class Policy:
    version: str
    stage_checks: Dict[str, List[CheckSpec]]  # stage -> checks


def load_policy(policy_version: str) -> Policy:
    """
    실제로는 YAML/DB/Config 서버에서 로드하면 됨.
    여기서는 동작 예시로 하드코딩.
    """
    # NOTE: KPI/임계치는 "외부에서 주어지는 값"이라는 너의 원칙에 맞춰,
    # params에 들어가도록 설계함.
    stage_checks: Dict[str, List[CheckSpec]] = {
        "request": [
            CheckSpec(id="REQ_REQUIRED_FIELDS", type="type0", params={"required": ["item_id", "vendor_id", "total_amount"]}),
            CheckSpec(id="REQ_BLOCKED_ITEM", type="type0", params={"blocked_item_ids": ["ITEM-ILLEGAL-001"]}),
            CheckSpec(id="JUSTIFICATION_QUALITY", type="type1", params={"min_substance_score": 0.6}),
            CheckSpec(id="SINGLE_VENDOR_REASONABLENESS", type="type1", params={}),
        ],
        "billing": [
            CheckSpec(id="THREE_WAY_MATCH_WITH_DOCS", type="type1", params={"tolerance": 0.0}),
        ],
        "payment": [
            CheckSpec(id="VENDOR_ACCOUNT_MISMATCH", type="type0", params={}),  # 마스터 불일치처럼 결정적이면 type0
            CheckSpec(id="SPLIT_PURCHASE_PATTERN", type="type2", params={"window_days": 30, "max_count": 5}),
        ],
        "anomaly": [
            CheckSpec(id="SPLIT_PURCHASE_PATTERN", type="type2", params={"window_days": 30, "max_count": 5}),
        ],
    }

    return Policy(version=policy_version, stage_checks=stage_checks)


def get_checks(policy: Policy, stage: str, check_type: str) -> List[CheckSpec]:
    return [c for c in policy.stage_checks.get(stage, []) if c.type == check_type]
