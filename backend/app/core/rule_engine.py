from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

logger = logging.getLogger(__name__)

# ══════════════════════════════════════════════════════════════════════
# 판정 타입 — REJECT 포함
# ══════════════════════════════════════════════════════════════════════

DecisionType = Literal["PROCEED", "HOLD", "BLOCK", "ASK", "REJECT"]
RuleType     = Literal["TYPE0", "TYPE1", "TYPE2", "SCENARIO"]

_DECISION_PRIORITY: Dict[str, int] = {
    "BLOCK":   0,
    "REJECT":  1,
    "HOLD":    2,
    "ASK":     3,
    "PROCEED": 4,
}

_VALID_DECISIONS: frozenset[str] = frozenset(_DECISION_PRIORITY.keys())


# ══════════════════════════════════════════════════════════════════════
# 경로 설정
# ══════════════════════════════════════════════════════════════════════

@lru_cache(maxsize=1)
def _registry_path() -> Path:
    raw = os.getenv("SCENARIO_REGISTRY_PATH", "").strip()
    if raw:
        p = Path(raw)
        return p if p.is_absolute() else Path.cwd() / p
    return Path.cwd() / "rules" / "scenarios.json"


# ══════════════════════════════════════════════════════════════════════
# Evidence 헬퍼
# ══════════════════════════════════════════════════════════════════════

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


# ══════════════════════════════════════════════════════════════════════
# 유틸
# ══════════════════════════════════════════════════════════════════════

def _is_missing(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, str):
        return not v.strip()
    if isinstance(v, (list, dict, tuple, set)):
        return len(v) == 0
    return False


def get_path(obj: Any, path: str) -> Any:
    """점(.) 구분 경로로 중첩 딕셔너리 값 조회. 예: get_path(ctx, 'contract.delivery_date')"""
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


# ══════════════════════════════════════════════════════════════════════
# Registry 로드
# ══════════════════════════════════════════════════════════════════════

def _normalize_registry(raw: Any) -> Dict[str, Dict[str, Any]]:
    """
    scenarios.json 여러 포맷을 {id: scenario_dict} 형태로 정규화.
    지원 포맷:
      - list of dicts (각 dict에 id 필드)
      - {"scenarios": list}
      - {"scenarios": dict}
      - {id: scenario_dict} 형태의 최상위 dict
    """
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


def reload_registry() -> None:
    """
    런타임에 scenarios.json 변경 사항을 반영할 때 호출.
    lru_cache를 초기화해서 다음 호출 시 파일을 다시 읽음.
    """
    _load_registry.cache_clear()
    _registry_path.cache_clear()
    logger.info("scenario registry 캐시 초기화 완료")


# ══════════════════════════════════════════════════════════════════════
# 데이터 모델
# ══════════════════════════════════════════════════════════════════════

@dataclass
class RuleHit:
    scenario_id:   str
    rule_type:     RuleType
    decision:      DecisionType   # PROCEED / HOLD / BLOCK / ASK / REJECT
    message:       str
    hold_stage:    Optional[str]       = None
    fields_needed: Optional[List[str]] = None
    evidence:      List[str]           = field(default_factory=list)


@dataclass
class EvaluateResult:
    """named 결과 — 호출부 순서 실수 방지."""
    hits:     List[RuleHit]
    evidence: List[str]


# ══════════════════════════════════════════════════════════════════════
# 외부 툴 lazy import
# 툴이 미설치된 환경에서도 RuleEngine 기동 가능하도록 lazy로 처리.
# ══════════════════════════════════════════════════════════════════════

def _get_policy_tool():
    try:
        from app.tools.policy_tool import PolicyTool
        return PolicyTool()
    except Exception:
        return None


def _get_masterdata_tool():
    try:
        from app.tools.masterdata_tool import MasterDataTool
        return MasterDataTool()
    except Exception:
        return None


def _get_history_tool():
    try:
        from app.tools.history_tool import HistoryTool
        return HistoryTool()
    except Exception:
        return None


def _get_erp_tool():
    try:
        from app.tools.erp_tool import ERPTool
        return ERPTool()
    except Exception:
        return None


# ══════════════════════════════════════════════════════════════════════
# RuleEngine
# ══════════════════════════════════════════════════════════════════════

class RuleEngine:
    """
    scenario_registry_only.strict

    원칙:
    - ctx.scenario_id로 지정된 1개 시나리오만 평가
    - deterministic 판정은 scenarios.json 기준으로만 수행
    - LLM은 매 호출마다 스스로 판단 (exec_type 분기 없음)

    판정 우선순위: BLOCK(0) > REJECT(1) > HOLD(2) > ASK(3) > PROCEED(4)

    추가 체크 (scenarios.json required_fields 외):
    - P8:  ERP 마스터 코드 유효성 (cost_center, gl_account)
    - P9:  예산 잔액 실시간 초과 여부 (budget_balance vs total_amount)
    - P3:  타임스탬프 선후 검증 (pr_created_at vs approval_timestamp)
    - P12: 계좌 불일치 탐지 (vendor_master.registered_account vs invoice_account)
    """

    def __init__(self) -> None:
        # lazy init — 툴 미설치 환경에서도 서버 기동 가능
        self._policy_tool    = None
        self._master_tool    = None
        self._history_tool   = None
        self._erp_tool       = None

    # ── lazy 프로퍼티 ─────────────────────────────────────────────────

    @property
    def policy_tool(self):
        if self._policy_tool is None:
            self._policy_tool = _get_policy_tool()
        return self._policy_tool

    @property
    def master_tool(self):
        if self._master_tool is None:
            self._master_tool = _get_masterdata_tool()
        return self._master_tool

    @property
    def history_tool(self):
        if self._history_tool is None:
            self._history_tool = _get_history_tool()
        return self._history_tool

    @property
    def erp_tool(self):
        if self._erp_tool is None:
            self._erp_tool = _get_erp_tool()
        return self._erp_tool

    # ── 시스템 hit 팩토리 ────────────────────────────────────────────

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

    @staticmethod
    def _system_reject_hit(message: str, fields: List[str], stage: str) -> RuleHit:
        """P8/P9/P3/P12 등 추가 체크에서 REJECT 판정 시 사용."""
        return RuleHit(
            scenario_id="SYSTEM",
            rule_type="SCENARIO",
            decision="REJECT",
            message=message,
            hold_stage=stage,
            fields_needed=fields,
            evidence=[f"system_check=REJECT", f"stage={stage}"],
        )

    @staticmethod
    def _system_hold_hit(message: str, fields: List[str], stage: str) -> RuleHit:
        """추가 체크에서 HOLD 판정 시 사용."""
        return RuleHit(
            scenario_id="SYSTEM",
            rule_type="SCENARIO",
            decision="HOLD",
            message=message,
            hold_stage=stage,
            fields_needed=fields,
            evidence=[f"system_check=HOLD", f"stage={stage}"],
        )

    # ── P8: ERP 마스터 코드 유효성 검증 ─────────────────────────────

    def _check_erp_master(
        self,
        ctx: Dict[str, Any],
        stage: str,
        evidence: List[str],
    ) -> Optional[RuleHit]:
        """
        P8: cost_center, gl_account가 ERP 마스터에 존재하는지 검증.
        request/contract 단계에서만 실행.
        ERPTool 미연결 시 스킵 (툴 연결 후 자동 활성화).
        """
        if stage not in ("request", "contract"):
            return None

        cost_center = ctx.get("cost_center")
        gl_account  = ctx.get("gl_account")

        if not cost_center and not gl_account:
            return None  # 해당 필드 자체가 없으면 스킵 (required_fields 체크가 담당)

        if self.erp_tool is None:
            _ev(evidence, "p8:erp_tool_not_connected→skip", debug_only=True)
            return None

        try:
            result = self.erp_tool.validate_master(
                cost_center=cost_center,
                gl_account=gl_account,
            )
            if not result.get("valid", True):
                invalid_fields = []
                if not result.get("cost_center_valid", True):
                    invalid_fields.append("cost_center")
                if not result.get("gl_account_valid", True):
                    invalid_fields.append("gl_account")
                _ev(evidence, f"p8:erp_master_invalid={invalid_fields}")
                return self._system_reject_hit(
                    message=f"Cost Center 또는 GL Account가 ERP 마스터에 없습니다: {invalid_fields}",
                    fields=invalid_fields,
                    stage=stage,
                )
            _ev(evidence, "p8:erp_master_valid", debug_only=True)
        except Exception as e:
            logger.warning("P8 ERP 마스터 검증 실패 stage=%s: %s", stage, e)

        return None

    # ── P9: 예산 잔액 실시간 초과 검증 ──────────────────────────────

    def _check_budget(
        self,
        ctx: Dict[str, Any],
        stage: str,
        evidence: List[str],
    ) -> Optional[RuleHit]:
        """
        P9: budget_balance < total_amount 이면 HOLD.
        budget_balance = 0 이면 REJECT.
        request 단계에서만 실행.
        ERPTool 미연결 시 스킵.
        """
        if stage != "request":
            return None

        total_amount   = ctx.get("total_amount")
        budget_balance = ctx.get("budget_balance")

        # 두 값이 모두 없으면 스킵
        if total_amount is None and budget_balance is None:
            return None

        # context에 budget_balance가 직접 있는 경우 우선 사용
        if budget_balance is not None and total_amount is not None:
            try:
                balance = float(budget_balance)
                amount  = float(total_amount)
                if balance <= 0:
                    _ev(evidence, f"p9:budget_exhausted balance={balance}")
                    return self._system_reject_hit(
                        message="비용센터의 예산 잔액이 없습니다. 예산 보충 후 재요청해주세요.",
                        fields=["budget_balance"],
                        stage=stage,
                    )
                if amount > balance:
                    _ev(evidence, f"p9:budget_exceeded amount={amount} balance={balance}")
                    return self._system_hold_hit(
                        message=f"구매 금액({amount:,.0f})이 예산 잔액({balance:,.0f})을 초과합니다. 예산 담당자 승인이 필요합니다.",
                        fields=["budget_balance", "total_amount"],
                        stage=stage,
                    )
                _ev(evidence, "p9:budget_ok", debug_only=True)
                return None
            except (TypeError, ValueError) as e:
                logger.warning("P9 예산 비교 실패: %s", e)

        # ERPTool로 실시간 조회
        if self.erp_tool is None:
            _ev(evidence, "p9:erp_tool_not_connected→skip", debug_only=True)
            return None

        try:
            cost_center = ctx.get("cost_center")
            if not cost_center:
                return None
            result = self.erp_tool.check_budget(
                cost_center=cost_center,
                amount=float(total_amount or 0),
            )
            if result.get("exceeded"):
                balance = result.get("balance", 0)
                _ev(evidence, f"p9:budget_exceeded_erp balance={balance}")
                if balance is not None and float(balance) <= 0:
                    return self._system_reject_hit(
                        message="비용센터의 예산 잔액이 없습니다. 예산 보충 후 재요청해주세요.",
                        fields=["cost_center", "total_amount"],
                        stage=stage,
                    )
                return self._system_hold_hit(
                    message=f"구매 금액이 예산 잔액을 초과합니다. 예산 담당자 승인이 필요합니다. (잔액: {balance:,.0f})",
                    fields=["cost_center", "total_amount"],
                    stage=stage,
                )
            _ev(evidence, "p9:budget_ok_erp", debug_only=True)
        except Exception as e:
            logger.warning("P9 예산 잔액 조회 실패 stage=%s: %s", stage, e)

        return None

    # ── P3: 타임스탬프 선후 검증 ─────────────────────────────────────

    def _check_timestamp(
        self,
        ctx: Dict[str, Any],
        stage: str,
        evidence: List[str],
    ) -> Optional[RuleHit]:
        """
        P3: approval_timestamp가 pr_created_at보다 앞서면 소급 조작으로 REJECT.
        approval_review 단계에서만 실행.
        """
        if stage != "approval_review":
            return None

        pr_created_at       = ctx.get("pr_created_at")
        approval_timestamp  = ctx.get("approval_timestamp")

        if not pr_created_at or not approval_timestamp:
            return None

        pr_date  = _parse_date_maybe(pr_created_at)
        apv_date = _parse_date_maybe(approval_timestamp)

        if pr_date is None or apv_date is None:
            return None

        if apv_date < pr_date:
            _ev(evidence, f"p3:timestamp_backdating pr={pr_date} approval={apv_date}")
            return self._system_reject_hit(
                message=(
                    f"승인 타임스탬프({apv_date})가 PR 생성 시각({pr_date})보다 앞서 있습니다. "
                    "소급 조작이 의심되어 거래가 거부됩니다."
                ),
                fields=["pr_created_at", "approval_timestamp"],
                stage=stage,
            )

        _ev(evidence, "p3:timestamp_ok", debug_only=True)
        return None

    # ── P12: 계좌 불일치 탐지 ────────────────────────────────────────

    def _check_account_mismatch(
        self,
        ctx: Dict[str, Any],
        stage: str,
        evidence: List[str],
    ) -> Optional[RuleHit]:
        """
        P12/P30: invoice_account가 vendor_master.registered_account와 다르면 HOLD.
        2채널 검증 실패 후 재진입이면 REJECT.
        billing_ok / payment 단계에서 실행.
        """
        if stage not in ("billing_ok", "payment"):
            return None

        vendor_master    = ctx.get("vendor_master") or {}
        invoice_account  = ctx.get("invoice_account") or ""
        registered       = vendor_master.get("registered_account", "")

        if not registered or not invoice_account:
            return None

        if registered != invoice_account:
            # 2채널 검증 결과가 있으면 REJECT, 없으면 HOLD
            two_channel = ctx.get("two_channel_verification_result")
            if two_channel and str(two_channel).upper() == "FAIL":
                _ev(evidence, f"p12:account_mismatch_2ch_fail stage={stage}")
                return self._system_reject_hit(
                    message=(
                        f"계좌 불일치가 2채널 검증 후에도 해소되지 않았습니다. "
                        f"등록 계좌: {registered}, 청구 계좌: {invoice_account}. 지급이 거부됩니다."
                    ),
                    fields=["invoice_account", "vendor_master.registered_account"],
                    stage=stage,
                )
            _ev(evidence, f"p12:account_mismatch stage={stage}")
            return self._system_hold_hit(
                message=(
                    f"청구 계좌({invoice_account})가 등록 계좌({registered})와 다릅니다. "
                    "2채널 검증 및 재무팀 승인이 필요합니다."
                ),
                fields=["invoice_account", "vendor_master.registered_account"],
                stage=stage,
            )

        _ev(evidence, "p12:account_ok", debug_only=True)
        return None

    # ── evaluate ─────────────────────────────────────────────────────

    def evaluate(
        self,
        stage: str,
        ctx: Dict[str, Any],
        policy_text: str,
        history: List[Dict[str, Any]],
    ) -> EvaluateResult:
        evidence: List[str] = []
        _ev(evidence, "engine:RuleEngine.scenario_registry_only")

        # ── 1) scenario_id 검증 ───────────────────────────────────────
        scenario_id = str(ctx.get("scenario_id") or "").strip()
        if not scenario_id:
            return EvaluateResult(
                hits=[self._missing_scenario_id_hit()],
                evidence=evidence,
            )

        # ── 2) registry 로드 ──────────────────────────────────────────
        try:
            reg = _load_registry()
        except (FileNotFoundError, ValueError) as e:
            logger.error("registry 로드 실패: %s", e)
            _ev(evidence, f"hit:SYSTEM|registry_error={type(e).__name__}→PROCEED")
            return EvaluateResult(hits=[], evidence=evidence)

        # ── 3) registry 미등록 → PROCEED (LLM 위임) ───────────────────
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
            _ev(evidence, f"scenario:stage_not_defined={stage}", debug_only=True)
            return EvaluateResult(hits=[], evidence=evidence)

        if not isinstance(stage_cfg, dict):
            _ev(evidence, f"scenario:error=stage_cfg_not_dict stage={stage}")
            return EvaluateResult(hits=[], evidence=evidence)

        # ── 4) required_fields 검사 ───────────────────────────────────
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
                    raw_decision  # type: ignore[assignment]
                    if raw_decision in _VALID_DECISIONS
                    else "ASK"
                )
                _ev(evidence, f"check:decision={decision}")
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

        # ── 5) 추가 Policy 체크 (P8/P9/P3/P12) ───────────────────────
        # required_fields 통과 후 실행. 각 체크는 독립적으로 수행.
        additional_hits: List[RuleHit] = []

        for check_fn in (
            self._check_erp_master,    # P8
            self._check_budget,        # P9
            self._check_timestamp,     # P3
            self._check_account_mismatch,  # P12/P30
        ):
            hit = check_fn(ctx, stage, evidence)
            if hit is not None:
                additional_hits.append(hit)

        if additional_hits:
            return EvaluateResult(hits=additional_hits, evidence=evidence)

        return EvaluateResult(hits=[], evidence=evidence)

    # ── decide ───────────────────────────────────────────────────────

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

        # BLOCK(0) > REJECT(1) > HOLD(2) > ASK(3) > PROCEED(4)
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