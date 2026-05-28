from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from app.tools.history_tool import HistoryTool
from app.tools.masterdata_tool import MasterDataTool
from app.tools.policy_tool import PolicySnapshot, PolicyTool

logger = logging.getLogger(__name__)

DecisionType = Literal["PROCEED", "HOLD", "BLOCK", "ASK"]
RuleType     = Literal["TYPE0", "TYPE1", "TYPE2", "SCENARIO"]

_DECISION_PRIORITY: Dict[str, int] = {"BLOCK": 0, "HOLD": 1, "ASK": 2, "PROCEED": 3}


# ── 경로 설정 ──────────────────────────────────────────────────────────

@lru_cache(maxsize=1)
def _registry_path() -> Path:
    raw = os.getenv("SCENARIO_REGISTRY_PATH", "").strip()
    if raw:
        p = Path(raw)
        return p if p.is_absolute() else Path.cwd() / p
    return Path.cwd() / "rules" / "scenarios.json"


# ── evidence 헬퍼 ──────────────────────────────────────────────────────

@lru_cache(maxsize=1)
def _debug_evidence() -> bool:
    v = os.getenv("DEBUG_EVIDENCE", "").strip().lower()
    return v in ("1", "true", "yes", "y", "on")


def _ev(
    evidence: List[str],
    msg: str,
    *,
    debug_only: bool = False,
) -> None:
    if debug_only and not _debug_evidence():
        return
    s = msg.strip()
    if s:
        evidence.append(s)


# ── 유틸 ──────────────────────────────────────────────────────────────

def _is_missing(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, str):
        return not v.strip()
    if isinstance(v, (list, dict, tuple, set)):
        return len(v) == 0
    return False


def get_path(obj: Any, path: str) -> Any:
    cur = obj
    for part in (path.split(".") if "." in path else [path]):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _missing_fields_by_path(ctx: Dict[str, Any], required: List[str]) -> List[str]:
    return [k for k in required if _is_missing(get_path(ctx, k))]


def _parse_date_maybe(v: Any) -> Optional[date]:
    if v is None or isinstance(v, (int, float)):
        return None
    try:
        return datetime.fromisoformat(str(v).strip()).date()
    except Exception:
        return None


def _normalize_hold_stage(hold_stage: Optional[str]) -> str:
    hs = (hold_stage or "").strip()
    return "request" if (not hs or hs == "request_fix") else hs


# ── Registry 로드 ──────────────────────────────────────────────────────

def _normalize_registry(raw: Any) -> Dict[str, Dict[str, Any]]:
    def _index_list(items: list) -> Dict[str, Dict[str, Any]]:
        return {
            str(item["id"]).strip(): item
            for item in items
            if isinstance(item, dict) and str(item.get("id") or "").strip()
        }

    def _index_dict(d: dict) -> Dict[str, Dict[str, Any]]:
        out = {}
        for k, v in d.items():
            if isinstance(v, dict):
                sid = str(v.get("id") or k).strip()
                if sid:
                    out[sid] = v
        return out

    if isinstance(raw, list):
        return _index_list(raw)
    if isinstance(raw, dict):
        sc = raw.get("scenarios", raw)
        if isinstance(sc, list):
            return _index_list(sc)
        if isinstance(sc, dict):
            return _index_dict(sc)
    return {}


@lru_cache(maxsize=1)
def _load_registry() -> Dict[str, Dict[str, Any]]:
    fp = _registry_path()
    if not fp.exists():
        raise FileNotFoundError(
            f"scenarios.json을 찾을 수 없습니다: {fp}\n"
            "SCENARIO_REGISTRY_PATH 환경변수로 절대경로를 지정하거나 "
            "실행 디렉터리 아래 rules/scenarios.json을 확인하세요."
        )
    try:
        raw = json.loads(fp.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ValueError(f"scenarios.json 파싱 실패: {e}") from e

    reg = _normalize_registry(raw)
    if not reg:
        raise ValueError(
            f"scenarios.json 형식이 올바르지 않습니다: {fp}\n"
            "지원 포맷: list / {{scenarios: list}} / {{scenarios: dict}} / {{id: obj}}"
        )
    logger.debug("scenario registry 로드 완료: %d개", len(reg))
    return reg


# ── 데이터 모델 ────────────────────────────────────────────────────────

@dataclass
class RuleHit:
    scenario_id: str
    rule_type: RuleType
    decision: DecisionType
    message: str
    hold_stage: Optional[str] = None
    fields_needed: Optional[List[str]] = None
    evidence: List[str] = field(default_factory=list)


@dataclass
class EvaluateResult:
    """named 결과 — 호출부 순서 실수 방지."""
    hits: List[RuleHit]
    evidence: List[str]


# ── RuleEngine ─────────────────────────────────────────────────────────

class RuleEngine:
    """
    scenario_registry_only.strict

    원칙:
    - ctx.scenario_id로 지정된 1개 시나리오만 평가
    - deterministic 판정은 scenarios.json 기준으로만 수행
    - exec_type 제거 — LLM이 매 호출마다 스스로 판단
    - RAG/MCP 없음
    """

    def __init__(self) -> None:
        self.policy_tool  = PolicyTool()
        self.master_tool  = MasterDataTool()
        self.history_tool = HistoryTool()

    @staticmethod
    def _missing_scenario_id_hit() -> RuleHit:
        """scenario_id 자체가 없을 때만 사용 — registry 미등록과 구분."""
        return RuleHit(
            scenario_id="SYSTEM",
            rule_type="SCENARIO",
            decision="ASK",
            message="scenario_id가 없습니다. context.scenario_id에 지정해주세요.",
            hold_stage="request",
            fields_needed=["scenario_id"],
            evidence=["missing=scenario_id"],
        )

    def evaluate(
        self,
        stage: str,
        ctx: Dict[str, Any],
        policy_text: str,
        history: List[Dict[str, Any]],
    ) -> EvaluateResult:
        evidence: List[str] = []
        _ev(evidence, "engine:RuleEngine.scenario_registry_only")

        # ── scenario_id 검증 ──────────────────────────────────────────
        scenario_id = str(ctx.get("scenario_id") or "").strip()
        if not scenario_id:
            return EvaluateResult(
                hits=[self._missing_scenario_id_hit()],
                evidence=evidence,
            )

        # ── registry 로드 ─────────────────────────────────────────────
        try:
            reg = _load_registry()
        except (FileNotFoundError, ValueError) as e:
            logger.error("registry 로드 실패: %s", e)
            # registry 자체를 읽지 못하면 판단 불가 → PROCEED로 LLM에 위임
            _ev(evidence, f"hit:SYSTEM|registry_error={type(e).__name__}→PROCEED")
            return EvaluateResult(hits=[], evidence=evidence)

        # ── 핵심 수정: registry에 없는 scenario_id → PROCEED ──────────
        # 시나리오 미등록은 "이상 거래"가 아니라 "판단 근거 없음"
        # → ASK/HOLD 대신 PROCEED로 통과시키고 LLM에 판단 위임
        s = reg.get(scenario_id)
        if not s:
            _ev(evidence, f"hit:SYSTEM|scenario_id={scenario_id}")
            _ev(evidence, "hit:SYSTEM|registry_not_found=true→PROCEED")
            return EvaluateResult(hits=[], evidence=evidence)

        sid = str(s.get("id") or scenario_id).strip()
        _ev(evidence, f"scenario:selected={sid}")

        stages_cfg = s.get("stages") or {}
        if not isinstance(stages_cfg, dict):
            _ev(evidence, "scenario:error=stages_not_dict")
            return EvaluateResult(hits=[], evidence=evidence)

        stage_cfg = stages_cfg.get(stage)
        if stage_cfg is None:
            # 해당 stage에 대한 규칙 없음 → PROCEED
            _ev(evidence, f"scenario:stage_not_defined={stage}", debug_only=True)
            return EvaluateResult(hits=[], evidence=evidence)

        if not isinstance(stage_cfg, dict):
            _ev(evidence, f"scenario:error=stage_cfg_not_dict stage={stage}")
            return EvaluateResult(hits=[], evidence=evidence)

        # ── required_fields 검사 ──────────────────────────────────────
        required = [str(x) for x in (stage_cfg.get("required_fields") or []) if x]
        if required:
            missing = _missing_fields_by_path(ctx, required)
            _ev(evidence, f"scenario:{sid}|required_check")
            if missing:
                _ev(evidence, f"check:missing={missing}")
                raw_decision = str(
                    stage_cfg.get("decision_on_missing") or "ASK"
                ).upper()
                decision: DecisionType = (
                    raw_decision if raw_decision in _DECISION_PRIORITY else "ASK"
                )  # type: ignore[assignment]
                return EvaluateResult(
                    hits=[RuleHit(
                        scenario_id=sid,
                        rule_type="SCENARIO",
                        decision=decision,
                        message=str(
                            stage_cfg.get("missing_message")
                            or "시나리오 실행에 필요한 필드가 누락되었습니다."
                        ),
                        hold_stage=_normalize_hold_stage(stage_cfg.get("hold_stage")),
                        fields_needed=missing,
                        evidence=[f"missing={missing}", "cause=required_fields"],
                    )],
                    evidence=evidence,
                )

        return EvaluateResult(hits=[], evidence=evidence)

    def decide(
        self,
        stage: str,
        ctx: Dict[str, Any],
        policy_text: str,
        history: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        result = self.evaluate(
            stage=stage, ctx=ctx,
            policy_text=policy_text, history=history,
        )

        if not result.hits:
            return {
                "decision":   "PROCEED",
                "hit":        None,
                "evidence":   result.evidence,
                "policy_hit": False,
            }

        top = min(result.hits, key=lambda h: _DECISION_PRIORITY[h.decision])

        for x in top.evidence:
            _ev(result.evidence, f"hit:{top.scenario_id}|{x}")

        return {
            "decision":   top.decision,
            "hit":        top,
            "evidence":   result.evidence,
            "policy_hit": False,
        }


RulesEngine = RuleEngine  # alias