# backend/app/routes/agent.py
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, cast, Tuple

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.core.rule_engine import RuleEngine, RuleHit  # type: ignore
from app.core.audit_store import append_audit_event  # type: ignore

import os
import json

router = APIRouter(prefix="/agent", tags=["agent"])

Stage = Literal[
    "request",
    "approval_review",
    "approval_done",
    "contract",
    "po",
    "vendor",
    "receiving",
    "gr",
    "invoice",
    "match_3way",
    "billing_ok",
    "payment",
    "done",
]

# ✅ “handoff 이후(청구/지급 구간)” 정의: 이 구간은 다른 프롬프트/에이전트로 동작 "보이게"
POST_HANDOFF_STAGES: set[str] = {"invoice", "match_3way", "billing_ok", "payment", "done"}


def _agent_name_for_stage(stage: str) -> str:
    return "회계/지급 에이전트" if stage in POST_HANDOFF_STAGES else "기본(단일) 에이전트"


class AgentAction(BaseModel):
    type: str  # "ask" | "update" | "hold" | "block" | "proceed" | "stop"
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

    decision_type: str = "PROCEED"  # "PROCEED" | "ASK" | "HOLD" | "BLOCK"
    stop: bool = False
    stop_reason: Optional[str] = None
    checks: List[Check] = Field(default_factory=list)
    evidence: List[str] = Field(default_factory=list)

    type_selected: Optional[int] = None
    type_reason: Optional[str] = None

    rule: Optional[RuleSummary] = None
    policy_hit: bool = False

    exec_type: Optional[str] = None  # "TYPE0" | "TYPE1" | "TYPE2"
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


# -----------------------------
# Missing 판단 유틸
# -----------------------------
def _is_missing_value(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, str):
        return v.strip() == ""
    if isinstance(v, (list, dict, tuple, set)):
        return len(v) == 0
    return False


def _missing_fields(ctx: Dict[str, Any], required: List[str]) -> List[str]:
    return [k for k in required if _is_missing_value(ctx.get(k))]


def _stage_set() -> set[str]:
    return {
        "request",
        "approval_review",
        "approval_done",
        "contract",
        "po",
        "vendor",
        "receiving",
        "gr",
        "invoice",
        "match_3way",
        "billing_ok",
        "payment",
        "done",
    }


def _coerce_stage(s: Optional[str], fallback: Stage) -> Stage:
    if not s:
        return fallback
    if s in _stage_set():
        return cast(Stage, s)
    return fallback


# -----------------------------
# ✅ stage order (rollback 금지용)
# -----------------------------
_STAGE_ORDER: Dict[str, int] = {
    "request": 0,
    "approval_review": 1,
    "approval_done": 2,
    "contract": 3,
    "po": 4,
    "vendor": 5,
    "receiving": 6,
    "gr": 7,
    "invoice": 8,
    "match_3way": 9,
    "billing_ok": 10,
    "payment": 11,
    "done": 12,
}


def _is_rollback(current: Stage, nxt: Stage) -> bool:
    """
    True if next_stage is a strictly earlier stage than current_stage.
    same-stage는 rollback 아님 (멈춤/보완 요청에 사용)
    """
    return _STAGE_ORDER.get(str(nxt), 10**9) < _STAGE_ORDER.get(str(current), -1)


# -----------------------------
# 빈값 pruning (audit log에서 None/""/[]/{} 제거)
# -----------------------------
def _prune_empty(obj: Any) -> Any:
    if obj is None:
        return None

    if isinstance(obj, str):
        s = obj.strip()
        return s if s != "" else None

    if isinstance(obj, (int, float, bool)):
        return obj

    if isinstance(obj, list):
        out_list: List[Any] = []
        for x in obj:
            px = _prune_empty(x)
            if px is None:
                continue
            if isinstance(px, (list, dict)) and len(px) == 0:
                continue
            out_list.append(px)
        return out_list if len(out_list) > 0 else None

    if isinstance(obj, dict):
        out_dict: Dict[str, Any] = {}
        for k, v in obj.items():
            pv = _prune_empty(v)
            if pv is None:
                continue
            if isinstance(pv, (list, dict)) and len(pv) == 0:
                continue
            out_dict[str(k)] = pv
        return out_dict if len(out_dict) > 0 else None

    return obj


# -----------------------------
# exec_type 추출/매핑
# -----------------------------
ExecType = Literal["TYPE0", "TYPE1", "TYPE2"]


def _extract_exec_type(decided: Dict[str, Any], evidence: List[str]) -> Optional[ExecType]:
    v = decided.get("exec_type")
    if isinstance(v, str):
        vv = v.strip().upper()
        if vv in ("TYPE0", "TYPE1", "TYPE2"):
            return cast(ExecType, vv)

    for e in evidence or []:
        if not isinstance(e, str):
            continue
        s = e.strip()
        if "scenario:exec_type=" in s:
            part = s.split("scenario:exec_type=", 1)[1].strip().upper()
            if part in ("TYPE0", "TYPE1", "TYPE2"):
                return cast(ExecType, part)
        if "exec_type=" in s:
            part2 = s.split("exec_type=", 1)[1].strip().upper()
            part2 = part2.split("|", 1)[0].strip()
            if part2 in ("TYPE0", "TYPE1", "TYPE2"):
                return cast(ExecType, part2)

    return None


def _exec_type_to_type_selected(exec_type: Optional[ExecType]) -> Tuple[Optional[int], Optional[str]]:
    if exec_type == "TYPE0":
        return 0, "TYPE0: immediate decision (rule/code, no LLM)"
    if exec_type == "TYPE1":
        return 1, "TYPE1: intra single-case evaluation (LLM mandatory)"
    if exec_type == "TYPE2":
        return 2, "TYPE2: inter cumulative / history-based evaluation (LLM mandatory)"
    return None, None


# -----------------------------
# ✅ LLM 호출 (TYPE1/TYPE2 무조건 실행)
#    + ✅ invoice~done 구간은 "회계/지급 에이전트" 프롬프트로 교체
# -----------------------------
def _llm_model_name() -> str:
    return str(os.getenv("LLM_MODEL", "gpt-4.1-mini")).strip() or "gpt-4.1-mini"


def _build_system_prompt(*, current_stage: Stage) -> str:
    if current_stage in POST_HANDOFF_STAGES:
        return (
            "You are the Accounting & Payment Agent for a procurement P2P workflow.\n"
            "Focus on invoice validation, 3-way match, billing readiness, and payment controls.\n"
            "Separation of Duties (SoD): the person/role who requests/approves must be different from the payer.\n"
            "Prefer STOP (ASK/HOLD/BLOCK) if required evidence or controls are missing.\n"
            "Return STRICT JSON ONLY. No markdown.\n"
            "If mode=choose_next: pick next_stage from allowed_next ONLY.\n"
            "If mode=explain_decision: do not change next_stage; only provide a short reason.\n"
        )

    return (
        "You are a procurement P2P workflow decision assistant.\n"
        "Return STRICT JSON ONLY. No markdown.\n"
        "If mode=choose_next: pick next_stage from allowed_next ONLY.\n"
        "If mode=explain_decision: do not change next_stage; only provide a short reason.\n"
    )


def _llm_choose_next_stage_or_reason(
    *,
    exec_type: ExecType,
    current_stage: Stage,
    decision_type: str,
    base_candidates: List[Stage],
    fallback_next: Stage,
    ctx: Dict[str, Any],
    policy_text: str,
    history: List[Dict[str, Any]],
) -> Tuple[Optional[str], Optional[str], LlmDebug]:
    agent_name = _agent_name_for_stage(current_stage)
    dbg = LlmDebug(
        used_llm=False,
        note=f"{exec_type}: LLM call attempted (mandatory) / agent={agent_name}",
    )

    safe_ctx = ctx
    safe_history = history[-20:]

    mode = "choose_next" if decision_type == "PROCEED" else "explain_decision"
    system = _build_system_prompt(current_stage=current_stage)

    user = {
        "mode": mode,
        "agent": agent_name,
        "exec_type": exec_type,
        "current_stage": current_stage,
        "decision_type": decision_type,
        "allowed_next": [str(x) for x in base_candidates],
        "fallback_next": str(fallback_next),
        "context": safe_ctx,
        "policy_text": policy_text or "",
        "history": safe_history,
        "output_schema": {
            "next_stage": "string|null (must be in allowed_next when mode=choose_next)",
            "reason": "string (short human-readable)",
        },
    }

    try:
        api_key = str(os.getenv("OPENAI_API_KEY", "")).strip()
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is not set")

        from openai import OpenAI  # type: ignore

        client = OpenAI(api_key=api_key)
        model = _llm_model_name()

        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
            ],
            temperature=0,
        )

        dbg.used_llm = True
        dbg.model = model
        dbg.response_id = getattr(resp, "id", None)

        content = resp.choices[0].message.content or ""
        data = json.loads(content)

        suggested_next = data.get("next_stage")
        suggested_reason = data.get("reason")

        if isinstance(suggested_next, str):
            suggested_next = suggested_next.strip()
        else:
            suggested_next = None

        if isinstance(suggested_reason, str):
            suggested_reason = suggested_reason.strip()
        else:
            suggested_reason = None

        return suggested_next, suggested_reason, dbg

    except Exception as e:
        dbg.error = f"{type(e).__name__}: {str(e)}"
        return None, None, dbg


# -----------------------------
# 데모용 기본 transition
# (룰이 없을 때만 사용)
# -----------------------------
def _next_stage(stage: str, ctx: Dict[str, Any]) -> str:
    if stage == "request":
        return "approval_review"
    if stage == "approval_review":
        # rollback 금지: 불충분하면 같은 단계에서 멈추게(ASK에서 처리)
        return "approval_done" if ctx.get("hasApprovalLogId") else "approval_review"
    if stage == "approval_done":
        return "contract"
    if stage == "contract":
        return "po"
    if stage == "po":
        return "vendor"
    if stage == "vendor":
        return "receiving"
    if stage == "receiving":
        return "gr"
    if stage == "gr":
        return "invoice"
    if stage == "invoice":
        return "match_3way"
    if stage == "match_3way":
        return "billing_ok" if ctx.get("threeWayMatchPass") else "match_3way"
    if stage == "billing_ok":
        return "payment"
    if stage == "payment":
        return "done"
    return "done"


def _allowed_next_candidates(stage: Stage, ctx: Dict[str, Any]) -> List[Stage]:
    # ✅ allowed_next에도 rollback 후보를 원천적으로 넣지 않음
    if stage == "request":
        return ["approval_review"]

    if stage == "approval_review":
        # request rollback 제거
        return ["approval_done"]

    if stage == "match_3way":
        # stay를 허용해도 rollback은 아니지만, 로테이션을 싫어하면 billing_ok만 허용
        return ["billing_ok"]

    if stage == "billing_ok":
        return ["payment"]

    if stage == "payment":
        return ["done"]

    n = _coerce_stage(_next_stage(stage, ctx), "done")
    return [n]


def _build_checks(stage: Stage, ctx: Dict[str, Any]) -> List[Check]:
    checks: List[Check] = []
    required_request = ["purpose", "spec", "budget", "due_date"]

    if stage == "request":
        missing = _missing_fields(ctx, required_request)
        checks.append(
            Check(
                name="required_fields_present",
                expected=True,
                actual=(len(missing) == 0),
                passed=(len(missing) == 0),
                note=None if len(missing) == 0 else f"missing={missing}",
            )
        )
        for k in required_request:
            checks.append(
                Check(
                    name=f"field:{k}",
                    expected="non-empty",
                    actual=ctx.get(k),
                    passed=(not _is_missing_value(ctx.get(k))),
                )
            )

    if stage == "approval_review":
        has = bool(ctx.get("hasApprovalLogId"))
        checks.append(
            Check(
                name="hasApprovalLogId",
                expected=True,
                actual=has,
                passed=has,
                note="approval log id required to proceed",
            )
        )

    if stage == "match_3way":
        pass3 = bool(ctx.get("threeWayMatchPass"))
        checks.append(
            Check(
                name="threeWayMatchPass",
                expected=True,
                actual=pass3,
                passed=pass3,
                note="3-way match must pass before billing_ok",
            )
        )

    return checks


_engine = RuleEngine()


def _hit_to_action(decision: str, hit: RuleHit) -> AgentAction:
    t = decision.lower()
    return AgentAction(
        type=t,
        message=hit.message,
        fields_needed=hit.fields_needed,
    )


@router.post("/step", response_model=AgentStepResponse)
def agent_step(req: AgentStepRequest) -> AgentStepResponse:
    if not (req.run_id or "").strip():
        raise HTTPException(status_code=400, detail="run_id is required and must be non-empty.")

    actions: List[AgentAction] = []
    updated_context: Dict[str, Any] = {}
    required_request = ["purpose", "spec", "budget", "due_date"]

    base_candidates = _allowed_next_candidates(req.current_stage, req.context)
    checks = _build_checks(req.current_stage, req.context)

    decided = _engine.decide(
        stage=req.current_stage,
        ctx=req.context,
        policy_text=req.policy_text,
        history=req.history,
    )

    decision_type: str = str(decided.get("decision", "PROCEED")).upper()
    evidence: List[str] = list(decided.get("evidence") or [])
    hit: Optional[RuleHit] = decided.get("hit")
    policy_hit: bool = bool(decided.get("policy_hit") or decided.get("policy_applied") or False)

    exec_type = _extract_exec_type(decided, evidence)
    type_selected, type_reason = _exec_type_to_type_selected(exec_type)

    agent_name = _agent_name_for_stage(req.current_stage)
    evidence.append(f"agent:name={agent_name}")

    # -----------------------------
    # 2) 기본 next_stage 계산 (룰 우선, 아니면 데모)
    # -----------------------------
    if decision_type in ("ASK", "HOLD", "BLOCK") and hit is not None:
        raw_hold = getattr(hit, "hold_stage", None)

        # ✅ 과거 룰 호환 (단, 최종 rollback 가드가 다시 막음)
        if isinstance(raw_hold, str):
            hs = raw_hold.strip()
            if hs == "request_fix":
                evidence.append("compat:hold_stage=request_fix->request")
                raw_hold = "request"
            elif hs == "po_hold":
                evidence.append("compat:hold_stage=po_hold->contract")
                raw_hold = "contract"
            elif hs == "mismatch_fix":
                evidence.append("compat:hold_stage=mismatch_fix->match_3way")
                raw_hold = "match_3way"

        next_stage = _coerce_stage(raw_hold, req.current_stage)
        actions.append(_hit_to_action(decision_type, hit))
        reason = f"{decision_type}: {hit.message or 'rule hit'}"
    else:
        next_stage = _coerce_stage(_next_stage(req.current_stage, req.context), "done")
        reason = f"transition: {req.current_stage} -> {next_stage}"
        actions.append(AgentAction(type="proceed", message=reason))

    # -----------------------------
    # ✅ request 단계 필수값 누락이면: stage 전이 없이 same-stage ASK/STOP
    # -----------------------------
    if req.current_stage == "request":
        missing = _missing_fields(req.context, required_request)
        if missing:
            decision_type = "ASK"
            next_stage = "request"
            reason = "ASK: 요청서 필수항목이 누락되었습니다. 목적/사양/예산/납기일을 포함해 보완해주세요."
            actions = [
                AgentAction(type="ask", message=reason, fields_needed=missing)
            ]
            evidence.append(f"request_missing={missing}")

    # ✅ approval_review 결재 로그 없으면 same-stage ASK (rollback 금지)
    if req.current_stage == "approval_review":
        if not req.context.get("hasApprovalLogId"):
            decision_type = "ASK"
            next_stage = "approval_review"
            reason = "ASK: 결재 로그(hasApprovalLogId)가 없습니다. 이 단계에서 결재 증빙을 보완한 뒤 다시 진행해주세요."
            actions = [
                AgentAction(type="ask", message=reason, fields_needed=["hasApprovalLogId"])
            ]
            evidence.append("approval_review_missing=hasApprovalLogId")

    # ✅ match_3way FAIL이면 same-stage ASK
    if req.current_stage == "match_3way":
        if not bool(req.context.get("threeWayMatchPass")):
            decision_type = "ASK"
            next_stage = "match_3way"
            reason = "ASK: 3-way match가 실패했습니다. 청구/검수/발주 내역 불일치를 해소한 뒤 다시 시도해주세요."
            actions = [
                AgentAction(type="ask", message=reason, fields_needed=["threeWayMatchPass"])
            ]
            evidence.append("match_3way_fail=threeWayMatchPass=false")

    # -----------------------------
    # ✅ 2.5) TYPE1/TYPE2이면 무조건 LLM 호출 (stage별 시스템 프롬프트 자동 분기)
    # -----------------------------
    llm_suggested_next: Optional[str] = None
    llm_reason: Optional[str] = None
    llm_debug = LlmDebug(used_llm=False, note="LLM not attempted")

    should_call_llm = exec_type in ("TYPE1", "TYPE2")
    if should_call_llm:
        evidence.append("llm:attempted=true")

        suggested_next, suggested_reason, dbg = _llm_choose_next_stage_or_reason(
            exec_type=cast(ExecType, exec_type),
            current_stage=req.current_stage,
            decision_type=decision_type,
            base_candidates=base_candidates,
            fallback_next=next_stage,
            ctx=req.context,
            policy_text=req.policy_text,
            history=req.history,
        )
        llm_debug = dbg
        llm_suggested_next = suggested_next
        llm_reason = suggested_reason

        if decision_type == "PROCEED" and suggested_next:
            if suggested_next in set(base_candidates):
                next_stage = cast(Stage, suggested_next)
                reason = llm_reason or f"LLM suggested next_stage={suggested_next}"
                actions = [AgentAction(type="proceed", message=reason)]
                evidence.append(f"llm:chosen_next={suggested_next}")
            else:
                evidence.append(f"llm:invalid_choice={suggested_next}")

        if decision_type in ("ASK", "HOLD", "BLOCK") and llm_reason:
            reason = llm_reason
            evidence.append("llm:reason_overrode=true")

    # -----------------------------
    # ✅ 2.6) GLOBAL GUARD: 어떤 경우든 rollback 금지
    # -----------------------------
    if _is_rollback(req.current_stage, next_stage):
        # rollback 시도는 강제 차단 → same-stage ASK로 멈춤
        evidence.append(f"guard:rollback_blocked {req.current_stage}->{next_stage}")
        decision_type = "ASK"
        next_stage = req.current_stage
        reason = f"ASK: rollback({req.current_stage} -> 이전단계)가 금지되어 이 단계에서 보완/승인이 필요합니다."
        actions = [
            AgentAction(
                type="ask",
                message=reason,
                fields_needed=None,
            )
        ]

    # -----------------------------
    # 3) stop 정책
    # -----------------------------
    stop = False
    stop_reason: Optional[str] = None

    if decision_type in ("ASK", "HOLD", "BLOCK"):
        stop = True
        stop_reason = reason

    # request 단계 hasRequiredFields 업데이트
    if req.current_stage == "request":
        missing = _missing_fields(req.context, required_request)
        updated_context["hasRequiredFields"] = len(missing) == 0

    # 룰 요약
    rule_summary: Optional[RuleSummary] = None
    if hit is not None:
        rule_summary = RuleSummary(
            scenario_id=getattr(hit, "scenario_id", None),
            hold_stage=getattr(hit, "hold_stage", None),
            message=getattr(hit, "message", None),
            fields_needed=getattr(hit, "fields_needed", None),
        )

    # -----------------------------
    # ✅ audit append (빈값 prune)
    # -----------------------------
    audit_payload = {
        "run_id": req.run_id,
        "stage": req.current_stage,
        "event_type": "AGENT_STEP",
        "request": {
            "current_stage": req.current_stage,
            "scenario_id": req.context.get("scenario_id"),
            "context_keys": list(req.context.keys()),
            "policy_text_len": len((req.policy_text or "").strip()),
            "history_len": len(req.history or []),
            "agent_name": agent_name,
        },
        "engine": {
            "decision_type": decision_type,
            "policy_hit": policy_hit,
            "exec_type": exec_type,
            "hit_scenario_id": getattr(hit, "scenario_id", None) if hit else None,
            "hold_stage": getattr(hit, "hold_stage", None) if hit else None,
        },
        "llm": {
            "attempted": True if should_call_llm else False,
            "used_llm": llm_debug.used_llm,
            "model": llm_debug.model,
            "response_id": llm_debug.response_id,
            "error": llm_debug.error,
            "suggested_next": llm_suggested_next,
        },
        "decision": {
            "allowed_next": [str(s) for s in base_candidates],
            "llm_suggested_next": llm_suggested_next,
            "final_next": str(next_stage),
            "stop": stop,
            "stop_reason": stop_reason,
            "type_selected": type_selected,
            "type_reason": type_reason,
            "checks": [c.model_dump() for c in checks],
            "evidence": evidence,
            "agent_name": agent_name,
        },
        "response": {
            "next_stage": next_stage,
            "reason": reason,
            "actions": [a.model_dump() for a in actions],
            "updated_context": updated_context,
        },
    }

    try:
        pruned = _prune_empty(audit_payload)
        if isinstance(pruned, dict):
            append_audit_event(pruned)
        else:
            append_audit_event(audit_payload)
    except Exception:
        pass

    invalid_choice = False
    if should_call_llm and llm_suggested_next:
        if llm_suggested_next not in set([str(x) for x in base_candidates]):
            invalid_choice = True

    return AgentStepResponse(
        run_id=req.run_id,
        current_stage=req.current_stage,
        next_stage=next_stage,
        reason=reason,
        actions=actions,
        updated_context=updated_context,
        llm_debug=llm_debug,
        decision=Decision(
            allowed_next=base_candidates,
            llm_suggested_next=llm_suggested_next,
            final_next=next_stage,
            invalid_choice=invalid_choice,
            decision_type=decision_type,
            stop=stop,
            stop_reason=stop_reason,
            checks=checks,
            evidence=["router:/agent/step", *evidence],
            type_selected=type_selected,
            type_reason=type_reason,
            rule=rule_summary,
            policy_hit=policy_hit,
            exec_type=exec_type,
            agent_name=agent_name,
        ),
    )
