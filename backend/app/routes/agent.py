from __future__ import annotations

import json
import logging
import os
from pathlib import Path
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

# ── stage별 허용 input 키 ──────────────────────────────────────────────
_STAGE_ALLOWED_INPUT: Dict[str, Optional[List[str]]] = {
    "request":         None,
    "approval_review": [
        "scenario_id", "hasApprovalLogId", "approval_id",
        "approval_chain", "approval_status", "org_authority_snapshot_id",
        "vendor_id", "vendor_master",
    ],
    "approval_done": [
        "scenario_id", "approval_id",
        "approval_status", "approval_chain",
        "vendor_id", "vendor_master",
    ],
    "contract": [
        "scenario_id", "approval_id", "approval_status",
        "vendor_id", "vendor_name", "contract_id",
        "vendor_master",             
    ],
    "po": [
        "scenario_id", "contract_id", "vendor_id",
        "item_id", "qty", "unit_price",
        "vendor_master",             
    ],
    "vendor": [
        "scenario_id", "vendor_id", "vendor_name", "vendor_master",
    ],
    "receiving": [
        "scenario_id", "po_id", "qty", "spec",
        "delivery_location", "due_date",
    ],
    "gr": [
        "scenario_id", "receiving_id", "received_at",
        "qty", "spec",
    ],
    "invoice": [
        "scenario_id", "gr_id", "gr_total",
        "invoice_no", "invoice", "invoice_account",
        "vendor_id", "vendor_master",
    ],
    "match_3way": [
        "scenario_id", "po", "gr", "invoice",
    ],
    "billing_ok": [
        "scenario_id", "duplicate_payment_check", "fraud_checks",
    ],
    "payment": [
        "scenario_id", "payment_request",
        "vendor_master",
        "fraud_checks",
    ],
    "done": [
        "scenario_id", "audit_log",
    ],
}


def _filter_context(ctx: Dict[str, Any], stage: str) -> Dict[str, Any]:
    """stage에 허용된 키만 남긴 context를 반환."""
    allowed = _STAGE_ALLOWED_INPUT.get(stage)
    if allowed is None:
        return ctx
    return {k: ctx[k] for k in allowed if k in ctx}


# ── RAG 검색 질의 ──────────────────────────────────────────────────────
_STAGE_RAG_QUERY: Dict[str, str] = {
    "approval_review": "승인 권한 위임 규정 및 승인 정책",
    "approval_done":   "승인 완료 조건 및 승인 정책",
    "vendor":          "벤더 자격 심사 정책",
    "invoice":         "세금계산서 유효성 및 지급 정책",
    "match_3way":      "3-Way Match 예외 처리 규정",
    "billing_ok":      "중복 지급 및 사기 패턴 탐지 기준",
    "payment":         "지급 계좌 변경 이력 및 지급 정책",
    "done":            "감사 플래그 기준 및 감사 요건",
}


def _retrieve_rag(stage: str, ctx: Dict[str, Any]) -> List[str]:
    """paper-rag-langchain FAISS 인덱스에서 정책 문서 검색."""
    query = _STAGE_RAG_QUERY.get(stage)
    if not query:
        return []
    index_path = os.getenv("RAG_INDEX_PATH", "").strip()
    if not index_path or not Path(index_path).exists():
        return []
    try:
        from langchain_community.vectorstores import FAISS
        from langchain_openai import OpenAIEmbeddings
        embeddings = OpenAIEmbeddings(api_key=os.getenv("OPENAI_API_KEY", ""))
        vectorstore = FAISS.load_local(
            index_path, embeddings, allow_dangerous_deserialization=True
        )
        k    = int(os.getenv("RAG_TOP_K", "3"))
        docs = vectorstore.similarity_search(query, k=k)
        return [doc.page_content for doc in docs]
    except Exception as e:
        logger.warning("RAG 검색 실패 stage=%s error=%s", stage, e)
        return []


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
    rag_hits: int = 0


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
    "approval_done": "contract", "contract": "po",    "po": "vendor",
    "vendor":        "receiving", "receiving": "gr",  "gr": "invoice",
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
    """
    항상 [다음 stage, 현재 stage] 두 가지를 반환.
    현재 stage = HOLD/BLOCK/ASK_HUMAN 경로.
    LLM이 현재 stage를 선택하면 stop=True로 처리.
    """
    next_s = _coerce_stage(_default_next(stage, ctx), "done")
    if next_s == stage:
        return [cast(Stage, stage)]
    return [next_s, cast(Stage, stage)]



# ── checks 빌드 ────────────────────────────────────────────────────────

_REQUEST_REQUIRED = ["purpose", "spec", "budget", "due_date"]


def _build_checks(stage: Stage, ctx: Dict[str, Any]) -> List[Check]:
    checks: List[Check] = []


    # ── stage별 고유 검증 ─────────────────────────────────────────────
    if stage == "request":
        missing = _missing_fields(ctx, _REQUEST_REQUIRED)
        checks.append(Check(
            name="required_fields_present", expected=True,
            actual=(not missing), passed=(not missing),
            note=f"missing={missing}" if missing else None,
        ))
        for k in _REQUEST_REQUIRED:
            checks.append(Check(
                name=f"field:{k}", expected="non-empty",
                actual=ctx.get(k), passed=not _is_missing(ctx.get(k)),
            ))

    elif stage == "approval_review":
        has = bool(ctx.get("hasApprovalLogId"))
        checks.append(Check(
            name="hasApprovalLogId", expected=True, actual=has, passed=has,
            note="approval log id required to proceed",
        ))

    elif stage == "approval_done":
        status   = str(ctx.get("approval_status") or "").upper()
        chain    = ctx.get("approval_chain") or []
        chain_ok = all(
            str(step.get("status", "")).upper() == "APPROVED"
            for step in chain
        ) if chain else False
        checks.append(Check(
            name="approval_status_approved",
            expected="APPROVED", actual=status,
            passed=(status == "APPROVED"),
            note="approval_status must be APPROVED",
        ))
        checks.append(Check(
            name="approval_chain_complete",
            expected=True, actual=chain_ok, passed=chain_ok,
            note="all chain steps must be APPROVED",
        ))

    elif stage == "match_3way":
        ok = bool(ctx.get("threeWayMatchPass"))
        checks.append(Check(
            name="threeWayMatchPass", expected=True, actual=ok, passed=ok,
            note="3-way match must pass before billing_ok",
        ))

    elif stage == "done":
        audit_log  = ctx.get("audit_log") or []
        violations = [e for e in audit_log if e.get("stop") is True]
        checks.append(Check(
            name="no_unresolved_violations",
            expected=0, actual=len(violations), passed=(len(violations) == 0),
            note=f"unresolved violations={len(violations)}" if violations else None,
        ))

    return checks


# ── LLM 호출 ──────────────────────────────────────────────────────────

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

    filtered_ctx = _filter_context(ctx, current_stage)
    rag_docs     = _retrieve_rag(current_stage, filtered_ctx)
    dbg.rag_hits = len(rag_docs)

    user_payload = {
        "mode":          "choose_next" if decision_type == "PROCEED" else "explain_decision",
        "agent":         agent_name,
        "current_stage": current_stage,
        "decision_type": decision_type,
        "allowed_next":  [str(x) for x in candidates],
        "fallback_next": str(fallback_next),
        "context":       filtered_ctx,
        "rag_evidence":  rag_docs,
        "history":       [],                # history 완전 차단
        "policy_text":   policy_text or "",
        "instructions": {
            "PROCEED_is_last_resort":           True,
            "hold_means_next_stage_is_current": True,
            "never_choose_rollback_stage":      True,
        },
        "output_schema": {
            "next_stage": "string (from allowed_next — choose current_stage to HOLD/BLOCK)",
            "reason":     "string (state which check failed if stopping)",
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
            "current_stage":         req.current_stage,
            "scenario_id":           req.context.get("scenario_id"),
            "context_keys":          list(req.context.keys()),
            "filtered_context_keys": list(_filter_context(req.context, req.current_stage).keys()),
            "policy_text_len":       len((req.policy_text or "").strip()),
            "agent_key":             _STAGE_AGENT.get(req.current_stage),
            "agent_name":            agent_name,
        },
        "engine": {
            "decision_type":   decision_type,
            "hit_scenario_id": getattr(hit, "scenario_id", None) if hit else None,
            "hold_stage":      getattr(hit, "hold_stage", None) if hit else None,
        },
        "llm": {
            "attempted":      True,
            "used_llm":       llm_dbg.used_llm,
            "model":          llm_dbg.model,
            "response_id":    llm_dbg.response_id,
            "error":          llm_dbg.error,
            "suggested_next": llm_suggested_next,
            "rag_hits":       llm_dbg.rag_hits,
        },
        "decision": {
            "allowed_next": [str(s) for s in candidates],
            "final_next":   str(next_stage),
            "stop":         stop,
            "checks":       [c.model_dump() for c in checks],
            "evidence":     evidence,
        },
        "response": {
            "next_stage":      next_stage,
            "reason":          reason,
            "actions":         [a.model_dump() for a in actions],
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
        f"context:filtered_keys={list(_filter_context(req.context, req.current_stage).keys())}",
        f"candidates:{[str(c) for c in candidates]}",
    ]

    # ── 전체 실패 checks ─────────────────────────────────────────────
    failed_checks = [c for c in checks if not c.passed]

    # 1) 엔진 판정
    decision_type, next_stage, actions, hit = _apply_engine(req, candidates, evidence)

    # hold_stage 호환성
    if hit and decision_type in ("ASK", "HOLD", "BLOCK"):
        raw_hold = getattr(hit, "hold_stage", None)
        if isinstance(raw_hold, str):
            compat = {
                "request_fix": "request",
                "po_hold":     "contract",
                "mismatch_fix":"match_3way",
            }
            if raw_hold in compat:
                evidence.append(f"compat:hold_stage={raw_hold}->{compat[raw_hold]}")
                next_stage = cast(Stage, compat[raw_hold])

    # 2) LLM 호출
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

    if llm_dbg.rag_hits > 0:
        evidence.append(f"rag:hits={llm_dbg.rag_hits}")

    # ── LLM 응답 처리 ─────────────────────────────────────────────────
    if decision_type == "PROCEED" and llm_suggested_next is not None:
        if llm_suggested_next == str(req.current_stage):
            # LLM이 현 stage 선택 = HOLD 의도
            decision_type = "HOLD"
            next_stage    = req.current_stage
            actions       = [AgentAction(
                type="hold",
                message=llm_reason or f"HOLD: policy check failed at {req.current_stage}",
            )]
            evidence.append("llm:decided_hold=current_stage_selected")
        elif llm_suggested_next in {str(c) for c in candidates}:
            next_stage = cast(Stage, llm_suggested_next)
            actions    = [AgentAction(
                type="proceed",
                message=llm_reason or f"LLM→{llm_suggested_next}",
            )]
            evidence.append(f"llm:chosen_next={llm_suggested_next}")
        else:
            evidence.append(f"llm:invalid_choice={llm_suggested_next}")
    elif decision_type in ("ASK", "HOLD", "BLOCK") and llm_reason:
        actions[0] = AgentAction(
            type=decision_type.lower(), message=llm_reason,
            fields_needed=getattr(hit, "fields_needed", None),
        )
        evidence.append("llm:reason_overrode=true")

    # ── checks 실패 → HOLD 강제 ─────────────────────────────────────
    if failed_checks and decision_type == "PROCEED":
        decision_type = "HOLD"
        next_stage    = req.current_stage
        fail_names    = [c.name for c in failed_checks]
        actions       = [AgentAction(
            type="hold",
            message=f"HOLD: check failed — {fail_names}",
        )]
        evidence.append(f"guard:check_failed_force_hold={fail_names}")

    # ── 롤백 방어 ─────────────────────────────────────────────────────
    if _is_rollback(req.current_stage, next_stage):
        evidence.append(f"guard:rollback_blocked {req.current_stage}->{next_stage}")
        if decision_type == "PROCEED":
            next_stage = _coerce_stage(_default_next(req.current_stage, req.context), "done")
            actions    = [AgentAction(
                type="proceed",
                message=f"transition: {req.current_stage} -> {next_stage}",
            )]
            evidence.append(f"guard:fallback_to={next_stage}")
        else:
            next_stage = req.current_stage
            actions    = [AgentAction(
                type=decision_type.lower(),
                message=f"{decision_type}: staying at {req.current_stage}",
            )]

    reason = actions[0].message or f"{decision_type}: {req.current_stage}"
    stop   = decision_type in ("ASK", "HOLD", "BLOCK", "FLAG")

    # context 업데이트
    updated_context: Dict[str, Any] = {}
    if req.current_stage == "request":
        updated_context["hasRequiredFields"] = not bool(
            _missing_fields(req.context, _REQUEST_REQUIRED)
        )

    # 감사 로그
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
        and llm_suggested_next != str(req.current_stage)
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
            policy_hit=bool(hit),
            agent_name=agent_name,
        ),
    )