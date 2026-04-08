from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from functools import lru_cache
from typing import Any

import yaml


# ── CheckType ─────────────────────────────────────────────────────────

class CheckType(str, Enum):
    TYPE0 = "type0"  # 결정적 규칙 (필드 검증, 블랙리스트)
    TYPE1 = "type1"  # LLM 의미 판단
    TYPE2 = "type2"  # 누적/패턴 탐지


# ── CheckSpec ─────────────────────────────────────────────────────────

@dataclass(frozen=True)
class CheckSpec:
    id: str
    type: CheckType
    params: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise ValueError("CheckSpec.id는 비어 있을 수 없습니다.")
        object.__setattr__(self, "type", CheckType(self.type))


# ── Policy ────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Policy:
    version: str
    _index: dict[str, dict[CheckType, list[CheckSpec]]] = field(
        default_factory=dict, compare=False, repr=False
    )

    @staticmethod
    def build(version: str, stage_checks: dict[str, list[CheckSpec]]) -> Policy:
        index: dict[str, dict[CheckType, list[CheckSpec]]] = {}
        for stage, checks in stage_checks.items():
            by_type: dict[CheckType, list[CheckSpec]] = {}
            for c in checks:
                by_type.setdefault(c.type, []).append(c)
            index[stage] = by_type
        return Policy(version=version, _index=index)

    def get_checks(self, stage: str, check_type: CheckType) -> list[CheckSpec]:
        return self._index.get(stage, {}).get(check_type, [])

    def stages(self) -> list[str]:
        return list(self._index.keys())


# ── 중복 CheckSpec 팩토리 ──────────────────────────────────────────────

def _make_split_purchase(window_days: int = 30, max_count: int = 5) -> CheckSpec:
    return CheckSpec(
        id="SPLIT_PURCHASE_PATTERN",
        type=CheckType.TYPE2,
        params={"window_days": window_days, "max_count": max_count},
    )


# ── 기본 Policy (하드코딩) ─────────────────────────────────────────────

DEFAULT_POLICY = Policy.build(
    version="dev",
    stage_checks={
        "request": [
            CheckSpec(id="REQ_REQUIRED_FIELDS", type=CheckType.TYPE0,
                      params={"required": ["item_id", "vendor_id", "total_amount"]}),
            CheckSpec(id="REQ_BLOCKED_ITEM",    type=CheckType.TYPE0,
                      params={"blocked_item_ids": ["ITEM-ILLEGAL-001"]}),
            CheckSpec(id="JUSTIFICATION_QUALITY",        type=CheckType.TYPE1,
                      params={"min_substance_score": 0.6}),
            CheckSpec(id="SINGLE_VENDOR_REASONABLENESS", type=CheckType.TYPE1, params={}),
        ],
        "billing": [
            CheckSpec(id="THREE_WAY_MATCH_WITH_DOCS", type=CheckType.TYPE1,
                      params={"tolerance": 0.0}),
        ],
        "payment": [
            CheckSpec(id="VENDOR_ACCOUNT_MISMATCH", type=CheckType.TYPE0, params={}),
            _make_split_purchase(),
        ],
        "anomaly": [
            _make_split_purchase(),
        ],
    },
)


# ── load_policy ───────────────────────────────────────────────────────

@lru_cache(maxsize=8)
def load_policy(policy_version: str) -> Policy:
    """
    policy_version에 해당하는 Policy를 반환.
    현재는 모든 버전에서 DEFAULT_POLICY 반환.
    실제 운영에서는 YAML/DB에서 버전별로 로드하도록 확장.
    """
    return DEFAULT_POLICY


# ── get_checks (모듈 레벨 함수 — 하위 호환) ───────────────────────────

def get_checks(
    policy: Policy,
    stage: str,
    check_type: str | CheckType,
) -> list[CheckSpec]:
    """
    policy.get_checks()의 모듈 레벨 래퍼.
    check_type은 CheckType enum 또는 문자열("type0" 등) 모두 허용.
    """
    return policy.get_checks(stage, CheckType(check_type))