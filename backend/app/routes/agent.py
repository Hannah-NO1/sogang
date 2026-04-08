from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, List, Literal, Optional, Tuple, cast

from dotenv import load_dotenv
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.core.audit_store import append_audit_event
from app.core.prompt_store import PromptStore
from app.core.rule_engine import RuleEngine, RuleHit

logger = logging.getLogger(__name__)

_dotenv_path = os.getenv("DOTENV_PATH", "").strip() or None
load_dotenv(dotenv_path=_dotenv_path, override=True)

router = APIRouter(prefix="/agent", tags=["agent"])

Stage = Literal[
    "request", "approval_review", "approval_done",
    "contract", "po", "vendor",
    "receiving", "gr",
    "invoice", "match_3way", "billing_ok", "payment",
    "done",
]

_STAGE_ORDER: Dict[str, int] = {
    "request": 0, "approval_review": 1, "approval_done": 2,
    "contract": 3, "po": 4, "vendor": 5,
    "receiving": 6, "gr": 7,
    "invoice": 8, "match_3way": 9, "billing_ok": 10, "payment": 11,
    "done": 12,
}
_VALID_STAGES: frozenset[str] = frozenset(_STAGE_ORDER)

_STAGE_AGENT: Dict[str, str] = {
    "request":         "requestor",
    "approval_review": "approval",  "approval_done": "approval",
    "contract":        "buyer",     "po": "buyer",     "vendor": "buyer",
    "receiving":       "requestor", "gr": "requestor",
    "invoice":         "payable",   "match_3way": "payable",
    "billing_ok":      "payable",   "payment": "payable",
    "done":            "auditor",
}

_STAGE_AGENT_NAME: Dict[str, str] = {
    "request":         "Request Agent",
    "approval_review": "Approval Agent", "approval_done": "Approval Agent",
    "contract":        "Buyer Agent",    "po": "Buyer Agent", "vendor": "Buyer Agent",
    "receiving":       "Request Agent",  "gr": "Request Agent",
    "invoice":         "Payable Agent",  "match_3way": "Payable Agent",
    "billing_ok":      "Payable Agent",  "payment": "Payable Agent",
    "done":            "Audit Agent",
}

_prompt_store = PromptStore()
_engine       = RuleEngine()


# ── Pydantic 모델 ──────────────────────────────────────────────────────

class AgentAction(BaseModel):
    type: str
    message: Optional[str] = None
    fields: Optional[List[str]] = None
    fields_needed: Optional[List[str]] = None


class AgentStepRequest(BaseModel):
    run_id: str
    current_stage: Stage
    context: Dict[str, Any] = Field(default_factory=dict)
    policy_text: str = ""
    history: List[Dict[str, Any]] = Field(default_factory=list)


class LlmDebug(BaseModel):
    used_llm: bool = False
    model: Optional[str] = None
    response_id: Optional[str] = None
    note: Optional[str] = None
    error: Optional[str] = None


class Check(BaseModel):
    name: str
    expected: Optional[Any] = None
    actual: Optional[Any] = None
    passed: bool
    note: Optional[str] = None


class RuleSummary(BaseModel):
    scenario_id: Optional[str] = None
    hold_stage: Optional[str] = None
    message: Optional[str] = None
    fields_needed: Optional[List[str]] = None


class Decision(BaseModel):
    allowed_next: List[Stage] = Field(default_factory=list)
    llm_suggested_next: Optional[str] = None
    final_next: Optional[Stage] = None
    invalid_choice: bool = False
    decision_type: str = "PROCEED"
    stop: bool = False
    stop_reason: Optional[str] = None
    checks: List[Check] = Field(default_factory=list)
    evidence: List[str] = Field(default_factory=list)
    rule: Optional[RuleSummary] = None
    policy_hit: bool = False
    agent_name: Optional[str] = None


class AgentStepResponse(BaseModel):
    run_id: str
    current_stage: Stage
    next_stage: Stage
    reason: str
    actions: List[AgentAction] = Field(default_factory=list)
    updated_context: Dict[str, Any] = Field(default_factory=dict)
    llm_debug: Optional[LlmDebug] = None
    decision: Optional[Decision] = None


# ── 유틸 ──────────────────────────────────────────────────────────────

def _is_missing(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, str):
        return not v.strip()
    if isinstance(v, (list, dict, tuple, set)):
        return len(v) == 0
    return False


def _missing_fields(ctx: Dict[str, Any], keys: List[str]) -> List[str]:
    return [k for k in keys if _is_missing(ctx.get(k))]


def _coerce_stage(s: Optional[str], fallback: Stage) -> Stage:
    return cast(Stage, s) if s in _VALID_STAGES else fallback


def _is_rollback(current: Stage, nxt: Stage) -> bool:
    return _STAGE_ORDER.get(str(nxt), 999) < _STAGE_ORDER.get(str(current), -1)


def _llm_model() -> str:
    return os.getenv("LLM_MODEL", "gpt-4.1-mini").strip() or "gpt-4.1-mini"


# ── stage 전이 ────────────────────────────────────────────────────────

_SIMPLE_NEXT: Dict[str, str] = {
    "request":       "approval_review",
    "approval_done": "contract", "contract": "po",       "po": "vendor",
    "vendor":        "receiving", "receiving": "gr",     "gr": "invoice",
    "invoice":       "match_3way", "billing_ok": "payment", "payment": "done",
}


def _default_next(stage: str, ctx: Dict[str, Any]) -> str:
    if stage in _SIMPLE_NEXT:
        return _SIMPLE_NEXT[stage]
    if stage == "approval_review":
        return "approval_done" if ctx.get("hasApprovalLogId") else "approval_review"
    if stage == "match_3way":
        return "billing_ok" if ctx.get("threeWayMatchPass") else "match_3way"
    return "done"


def _allowed_next(stage: Stage, ctx: Dict[str, Any]) -> List[Stage]:
    return [_coerce_stage(_default_next(stage, ctx), "done")]


# ── checks 빌드 ────────────────────────────────────────────────────────

_REQUEST_REQUIRED = ["purpose", "spec", "budget", "due_date"]


def _build_checks(stage: Stage, ctx: Dict[str, Any]) -> List[Check]:
    if stage == "request":
        missing = _missing_fields(ctx, _REQUEST_REQUIRED)
        checks = [Check(
            name="required_fields_present", expected=True,
            actual=(not missing), passed=(not missing),
            note=f"missing={missing}" if missing else None,
        )]
        for k in _REQUEST_REQUIRED:
            checks.append(Check(
                name=f"field:{k}", expected="non-empty",
                actual=ctx.get(k), passed=not _is_missing(ctx.get(k)),
            ))
        return checks
    if stage == "approval_review":
        has = bool(ctx.get("hasApprovalLogId"))
        return [Check(name="hasApprovalLogId", expected=True, actual=has, passed=has,
                      note="approval log id required to proceed")]
    if stage == "match_3way":
        ok = bool(ctx.get("threeWayMatchPass"))
        return [Check(name="threeWayMatchPass", expected=True, actual=ok, passed=ok,
                      note="3-way match must pass before billing_ok")]
    return []


# ── LLM 호출 — 항상 실행, LLM이 스스로 판단 ──────────────────────────

def _call_llm(
    *,
    current_stage: Stage,
    decision_type: str,
    candidates: List[Stage],
    fallback_next: Stage,
    ctx: Dict[str, Any],
    policy_text: str,
    history: List[Dict[str, Any]],
) -> Tuple[Optional[str], Optional[str], LlmDebug]:
    agent_name = _STAGE_AGENT_NAME.get(current_stage, "Buyer Agent")
    dbg = LlmDebug(note=f"LLM call / agent={agent_name} / stage={current_stage}")

    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        dbg.error = "OPENAI_API_KEY not set"
        return None, None, dbg

    system = _prompt_store.get_system(
        _STAGE_AGENT.get(current_stage, "buyer"), stage=current_stage
    )
    user_payload = {
        "mode": "choose_next" if decision_type == "PROCEED" else "explain_decision",
        "agent": agent_name,
        "current_stage": current_stage,
        "decision_type": decision_type,
        "allowed_next": [str(x) for x in candidates],
        "fallback_next": str(fallback_next),
        "context": ctx,
        "policy_text": policy_text or "",
        "history": history[-20:],
        "instructions": {
            "prefer_deterministic_facts": True,
            "never_choose_rollback_stage": True,
            "self_determine_evaluation_depth": True,
        },
        "output_schema": {
            "next_stage": "string|null (must be in allowed_next when mode=choose_next)",
            "reason": "string (short human-readable)",
        },
    }

    try:
        from openai import OpenAI  # type: ignore
        client = OpenAI(api_key=api_key)
        model  = _llm_model()
        resp   = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user",   "content": json.dumps(user_payload, ensure_ascii=False)},
            ],
            temperature=0,
        )
        dbg.used_llm    = True
        dbg.model       = model
        dbg.response_id = getattr(resp, "id", None)

        data   = json.loads(resp.choices[0].message.content or "{}")
        s_next = str(data.get("next_stage") or "").strip() or None
        s_why  = str(data.get("reason") or "").strip() or None
        return s_next, s_why, dbg

    except Exception as e:
        dbg.error = f"{type(e).__name__}: {e}"
        return None, None, dbg


# ── 엔진 판정 ──────────────────────────────────────────────────────────

def _apply_engine(
    req: AgentStepRequest,
    candidates: List[Stage],
    evidence: List[str],
) -> Tuple[str, Stage, List[AgentAction], Optional[RuleHit]]:
    decided       = _engine.decide(
        stage=req.current_stage, ctx=req.context,
        policy_text=req.policy_text, history=req.history,
    )
    decision_type: str     = str(decided.get("decision", "PROCEED")).upper()
    hit: Optional[RuleHit] = decided.get("hit")
    evidence.extend(decided.get("evidence") or [])

    if decision_type in ("ASK", "HOLD", "BLOCK") and hit is not None:
        next_stage = _coerce_stage(getattr(hit, "hold_stage", None), req.current_stage)
        reason     = f"{decision_type}: {hit.message or 'rule hit'}"
        actions    = [AgentAction(type=decision_type.lower(), message=reason,
                                  fields_needed=hit.fields_needed)]
    else:
        decision_type = "PROCEED"
        next_stage    = _coerce_stage(_default_next(req.current_stage, req.context), "done")
        reason        = f"transition: {req.current_stage} -> {next_stage}"
        actions       = [AgentAction(type="proceed", message=reason)]

    return decision_type, next_stage, actions, hit


# ── 감사 로그 ──────────────────────────────────────────────────────────

def _write_audit(
    *,
    req: AgentStepRequest,
    decision_type: str,
    next_stage: Stage,
    hit: Optional[RuleHit],
    candidates: List[Stage],
    checks: List[Check],
    evidence: List[str],
    actions: List[AgentAction],
    updated_context: Dict[str, Any],
    agent_name: str,
    llm_dbg: LlmDebug,
    llm_suggested_next: Optional[str],
    stop: bool,
    reason: str,
) -> None:
    payload = {
        "run_id": req.run_id, "stage": req.current_stage, "event_type": "AGENT_STEP",
        "request": {
            "current_stage": req.current_stage,
            "scenario_id": req.context.get("scenario_id"),
            "context_keys": list(req.context.keys()),
            "policy_text_len": len((req.policy_text or "").strip()),
            "history_len": len(req.history or []),
            "agent_key": _STAGE_AGENT.get(req.current_stage),
            "agent_name": agent_name,
        },
        "engine": {
            "decision_type": decision_type,
            "hit_scenario_id": getattr(hit, "scenario_id", None) if hit else None,
            "hold_stage": getattr(hit, "hold_stage", None) if hit else None,
        },
        "llm": {
            "attempted": True,
            "used_llm": llm_dbg.used_llm,
            "model": llm_dbg.model,
            "response_id": llm_dbg.response_id,
            "error": llm_dbg.error,
            "suggested_next": llm_suggested_next,
        },
        "decision": {
            "allowed_next": [str(s) for s in candidates],
            "final_next": str(next_stage),
            "stop": stop,
            "checks": [c.model_dump() for c in checks],
            "evidence": evidence,
        },
        "response": {
            "next_stage": next_stage,
            "reason": reason,
            "actions": [a.model_dump() for a in actions],
            "updated_context": updated_context,
        },
    }
    try:
        append_audit_event(payload)
    except Exception:
        logger.exception("감사 로그 기록 실패 run_id=%s stage=%s",
                         req.run_id, req.current_stage)


# ── 라우터 ────────────────────────────────────────────────────────────

@router.post("/step", response_model=AgentStepResponse)
def agent_step(req: AgentStepRequest) -> AgentStepResponse:
    if not (req.run_id or "").strip():
        raise HTTPException(status_code=400, detail="run_id is required.")

    evidence:   List[str]   = []
    candidates: List[Stage] = _allowed_next(req.current_stage, req.context)
    checks:     List[Check] = _build_checks(req.current_stage, req.context)
    agent_name: str         = _STAGE_AGENT_NAME.get(req.current_stage, "Buyer Agent")

    evidence += [
        f"agent:key={_STAGE_AGENT.get(req.current_stage)}",
        f"agent:name={agent_name}",
    ]

    # 1) 엔진 판정
    decision_type, next_stage, actions, hit = _apply_engine(req, candidates, evidence)

    # hold_stage 호환성 변환
    if hit and decision_type in ("ASK", "HOLD", "BLOCK"):
        raw_hold = getattr(hit, "hold_stage", None)
        if isinstance(raw_hold, str):
            compat = {
                "request_fix": "request",
                "po_hold": "contract",
                "mismatch_fix": "match_3way",
            }
            if raw_hold in compat:
                evidence.append(f"compat:hold_stage={raw_hold}->{compat[raw_hold]}")
                next_stage = cast(Stage, compat[raw_hold])

    # 2) LLM — 항상 호출, LLM이 스스로 판단 깊이 결정
    evidence.append("llm:attempted=true")
    llm_suggested_next, llm_reason, llm_dbg = _call_llm(
        current_stage=req.current_stage,
        decision_type=decision_type,
        candidates=candidates,
        fallback_next=next_stage,
        ctx=req.context,
        policy_text=req.policy_text,
        history=req.history,
    )

    if decision_type == "PROCEED" and llm_suggested_next in set(candidates):
        next_stage = cast(Stage, llm_suggested_next)
        actions    = [AgentAction(type="proceed",
                                  message=llm_reason or f"LLM→{llm_suggested_next}")]
        evidence.append(f"llm:chosen_next={llm_suggested_next}")
    elif llm_suggested_next:
        evidence.append(f"llm:invalid_choice={llm_suggested_next}")

    if decision_type in ("ASK", "HOLD", "BLOCK") and llm_reason:
        actions[0] = AgentAction(
            type=decision_type.lower(), message=llm_reason,
            fields_needed=getattr(hit, "fields_needed", None),
        )
        evidence.append("llm:reason_overrode=true")

    # 3) 롤백 방어
    if _is_rollback(req.current_stage, next_stage):
        evidence.append(f"guard:rollback_blocked {req.current_stage}->{next_stage}")
        decision_type = "ASK"
        next_stage    = req.current_stage
        actions       = [AgentAction(
            type="ask",
            message="ASK: rollback이 금지되어 이 단계에서 보완이 필요합니다.",
        )]

    reason = actions[0].message or f"{decision_type}: {req.current_stage}"
    stop   = decision_type in ("ASK", "HOLD", "BLOCK")

    # 4) context 업데이트
    updated_context: Dict[str, Any] = {}
    if req.current_stage == "request":
        updated_context["hasRequiredFields"] = not bool(
            _missing_fields(req.context, _REQUEST_REQUIRED)
        )

    # 5) 감사 로그
    _write_audit(
        req=req, decision_type=decision_type, next_stage=next_stage,
        hit=hit, candidates=candidates, checks=checks,
        evidence=evidence, actions=actions, updated_context=updated_context,
        agent_name=agent_name, llm_dbg=llm_dbg,
        llm_suggested_next=llm_suggested_next, stop=stop, reason=reason,
    )

    invalid_choice = bool(
        llm_suggested_next
        and llm_suggested_next not in {str(x) for x in candidates}
    )

    rule_summary = RuleSummary(
        scenario_id=getattr(hit, "scenario_id", None),
        hold_stage=getattr(hit, "hold_stage", None),
        message=getattr(hit, "message", None),
        fields_needed=getattr(hit, "fields_needed", None),
    ) if hit else None

    return AgentStepResponse(
        run_id=req.run_id,
        current_stage=req.current_stage,
        next_stage=next_stage,
        reason=reason,
        actions=actions,
        updated_context=updated_context,
        llm_debug=llm_dbg,
        decision=Decision(
            allowed_next=candidates,
            llm_suggested_next=llm_suggested_next,
            final_next=next_stage,
            invalid_choice=invalid_choice,
            decision_type=decision_type,
            stop=stop,
            stop_reason=reason if stop else None,
            checks=checks,
            evidence=["router:/agent/step", *evidence],
            rule=rule_summary,
            policy_hit=False,
            agent_name=agent_name,
        ),
    )