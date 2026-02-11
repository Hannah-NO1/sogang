from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional
import json
import os

from app.models import Decision, EvidenceItem, ScenarioContext


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# -----------------------------
# ✅ 파일 저장 경로(절대경로 고정)
# -----------------------------
def _project_root() -> str:
    """
    이 파일이 backend/app/core/audit_logger.py 라는 전제:
      core -> app -> backend
    """
    here = os.path.dirname(__file__)  # backend/app/core
    backend_dir = os.path.normpath(os.path.join(here, "..", ".."))  # backend
    return backend_dir


def _audit_file_path() -> str:
    """
    기본: backend/data/audit_events.jsonl
    환경변수 AUDIT_LOG_PATH가 있으면 그걸 사용 (절대/상대 모두 허용)
    """
    env = str(os.getenv("AUDIT_LOG_PATH", "")).strip()
    if env:
        # 상대경로면 backend 기준으로 붙여줌
        if not os.path.isabs(env):
            return os.path.normpath(os.path.join(_project_root(), env))
        return env

    return os.path.normpath(os.path.join(_project_root(), "data", "audit_events.jsonl"))


def _ensure_parent_dir(fp: str) -> None:
    parent = os.path.dirname(fp)
    os.makedirs(parent, exist_ok=True)


def _append_jsonl(fp: str, payload: Dict[str, Any]) -> None:
    _ensure_parent_dir(fp)
    # jsonl append
    with open(fp, "a", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=False) + "\n")
        f.flush()


def append_audit_event(
    ctx: ScenarioContext,
    *,
    phase: str,  # "type0" | "type1" | "type2" | "final" | "tool"
    event: str,
    data: Optional[Dict[str, Any]] = None,
) -> None:
    """
    ✅ 변경점:
    - ctx.audit_log(메모리)에도 남기고
    - backend/data/audit_events.jsonl 파일에도 append

    NOTE:
    - 파일 저장 실패 시 API를 죽이지 않음(안전).
    - DEBUG_AUDIT=1이면 실패 원인을 stderr로 출력.
    """
    payload: Dict[str, Any] = {
        "ts": _now_iso(),
        "run_id": getattr(ctx, "run_id", None),
        "stage": getattr(ctx, "stage", None),
        "phase": phase,
        "event": event,
        "data": data or {},
    }

    # 1) 메모리 로그
    try:
        ctx.audit_log.append(payload)
    except Exception:
        # audit_log가 없거나 list가 아닐 수 있으니 방어
        pass

    # 2) 파일 로그(JSONL)
    try:
        fp = _audit_file_path()
        _append_jsonl(fp, payload)
    except Exception as e:
        dbg = str(os.getenv("DEBUG_AUDIT", "")).strip().lower() in ("1", "true", "yes", "y", "on")
        if dbg:
            # 최소한 원인 파악 가능하게
            try:
                import sys

                print(f"[AUDIT_WRITE_FAIL] {type(e).__name__}: {e}", file=sys.stderr)
                print(f"[AUDIT_WRITE_FAIL] cwd={os.getcwd()}", file=sys.stderr)
                print(f"[AUDIT_WRITE_FAIL] path={_audit_file_path()}", file=sys.stderr)
            except Exception:
                pass


def decision_to_audit_payload(decision: Decision) -> Dict[str, Any]:
    return {
        "verdict": decision.verdict,
        "reason_codes": decision.reason_codes,
        "rationale": decision.rationale,
        "missing_info": decision.missing_info,
        "evidence": [e.model_dump() for e in decision.evidence],
    }


def log_decision(ctx: ScenarioContext, phase: str, decision: Decision) -> None:
    append_audit_event(
        ctx,
        phase=phase,
        event="decision",
        data=decision_to_audit_payload(decision),
    )


def rule_evidence(rule_id: str, summary: str, data: Optional[Dict[str, Any]] = None) -> EvidenceItem:
    return EvidenceItem(type="RULE", id=rule_id, summary=summary, data=data or {})


def tool_evidence(tool_name: str, summary: str, data: Optional[Dict[str, Any]] = None) -> EvidenceItem:
    return EvidenceItem(type="TOOL", id=tool_name, summary=summary, data=data or {})


def doc_evidence(doc_id: str, summary: str, data: Optional[Dict[str, Any]] = None) -> EvidenceItem:
    return EvidenceItem(type="DOC", id=doc_id, summary=summary, data=data or {})
