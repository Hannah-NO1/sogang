from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.core.audit_store import append_audit_event

logger = logging.getLogger(__name__)

router = APIRouter(tags=["runs"])


# ══════════════════════════════════════════════════════════════════════
# 요청 / 응답 모델
# ══════════════════════════════════════════════════════════════════════

class RunRequest(BaseModel):
    """
    프론트엔드가 POST /api/runs 로 실행을 시작할 때 보내는 요청.
    payload는 초기 context 데이터를 담는 자유 형식 딕셔너리.
    """
    payload: Dict[str, Any] = Field(
        default_factory=dict,
        description="초기 실행 컨텍스트 (scenario_id, stage 등)",
    )


class RunResponse(BaseModel):
    ok: bool
    run_id: str
    created_at: str
    received: Dict[str, Any] = Field(default_factory=dict)


class HumanReviewRequest(BaseModel):
    """
    Human-in-the-Loop: ASK 판정 후 사람이 검토 결과를 입력하는 요청.
    """
    stage: str = Field(description="검토가 필요한 stage 이름")
    verdict: str = Field(description="APPROVE 또는 REJECT")
    comment: Optional[str] = Field(default="", description="검토 사유 또는 코멘트")
    reviewer_id: Optional[str] = Field(default=None, description="검토자 ID")


class HumanReviewResponse(BaseModel):
    ok: bool
    run_id: str
    stage: str
    verdict: str
    recorded_at: str


# ══════════════════════════════════════════════════════════════════════
# POST /runs — run_id 발급
# ══════════════════════════════════════════════════════════════════════

@router.post("/runs", response_model=RunResponse)
def create_run(req: RunRequest) -> RunResponse:
    """
    프론트엔드가 실행을 시작할 때 호출.
    고유한 run_id를 발급하고 감사 로그에 RUN_START 이벤트를 기록.

    수정 내용:
    - run_id 하드코딩(RUN-LOCAL-0001) → uuid 기반 고유 ID 생성
    - 감사 로그에 RUN_START 이벤트 기록
    - 생성 시각(created_at) 반환
    - 예외 처리 추가
    """
    # uuid 기반 고유 run_id 생성
    run_id     = f"RUN-{uuid.uuid4().hex[:12].upper()}"
    created_at = datetime.now(timezone.utc).isoformat()

    # 감사 로그 기록
    try:
        append_audit_event({
            "run_id":     run_id,
            "stage":      "INIT",
            "event_type": "RUN_START",
            "created_at": created_at,
            "payload":    req.payload,
        })
    except Exception:
        logger.exception("RUN_START 감사 로그 기록 실패 run_id=%s", run_id)

    logger.info("run 시작 run_id=%s payload_keys=%s", run_id, list(req.payload.keys()))

    return RunResponse(
        ok=True,
        run_id=run_id,
        created_at=created_at,
        received=req.payload,
    )


# ══════════════════════════════════════════════════════════════════════
# GET /runs/{run_id} — run 상태 조회
# ══════════════════════════════════════════════════════════════════════

@router.get("/runs/{run_id}")
def get_run(run_id: str) -> Dict[str, Any]:
    """
    run_id로 현재 실행 상태를 조회.
    감사 로그에서 해당 run_id의 마지막 AGENT_STEP 이벤트를 반환.
    """
    if not run_id.strip():
        raise HTTPException(status_code=400, detail="run_id is required.")

    try:
        from app.core.audit_store import get_audit_events
        events = get_audit_events(run_id)
    except Exception as e:
        logger.warning("run 상태 조회 실패 run_id=%s: %s", run_id, e)
        events = []

    if not events:
        raise HTTPException(
            status_code=404,
            detail=f"run_id '{run_id}'에 해당하는 실행 기록이 없습니다.",
        )

    # 마지막 AGENT_STEP 이벤트에서 현재 상태 추출
    agent_steps = [e for e in events if e.get("event_type") == "AGENT_STEP"]
    last_step   = agent_steps[-1] if agent_steps else events[-1]

    return {
        "run_id":       run_id,
        "total_events": len(events),
        "last_stage":   last_step.get("stage"),
        "last_step":    last_step,
    }


# ══════════════════════════════════════════════════════════════════════
# POST /runs/{run_id}/human-review — Human-in-the-Loop
# ══════════════════════════════════════════════════════════════════════

@router.post("/runs/{run_id}/human-review", response_model=HumanReviewResponse)
def submit_human_review(run_id: str, req: HumanReviewRequest) -> HumanReviewResponse:
    """
    Human-in-the-Loop: ASK 판정 후 사람이 검토 결과를 입력하는 엔드포인트.

    사용 시나리오:
    - /agent/step에서 decision_type=ASK가 반환된 경우
    - 단일공급 사유 검토 (P11/S08)
    - 공급업체 집중도 초과 검토 (P11/S40)
    - 조건부 공급업체 검토 (P12/S32)
    - 예산 초과 승인 (P9/S39)

    verdict:
    - APPROVE → 다음 stage로 진행 가능
    - REJECT  → 해당 stage에서 중단
    """
    if not run_id.strip():
        raise HTTPException(status_code=400, detail="run_id is required.")

    verdict = req.verdict.upper().strip()
    if verdict not in ("APPROVE", "REJECT"):
        raise HTTPException(
            status_code=400,
            detail=f"verdict는 APPROVE 또는 REJECT만 허용됩니다. 입력값: '{req.verdict}'",
        )

    recorded_at = datetime.now(timezone.utc).isoformat()

    # 감사 로그에 HUMAN_REVIEW 이벤트 기록
    try:
        append_audit_event({
            "run_id":      run_id,
            "stage":       req.stage,
            "event_type":  "HUMAN_REVIEW",
            "verdict":     verdict,
            "comment":     req.comment or "",
            "reviewer_id": req.reviewer_id,
            "recorded_at": recorded_at,
        })
    except Exception:
        logger.exception("HUMAN_REVIEW 감사 로그 기록 실패 run_id=%s stage=%s",
                         run_id, req.stage)
        raise HTTPException(status_code=500, detail="감사 로그 기록에 실패했습니다.")

    logger.info(
        "human review 기록 run_id=%s stage=%s verdict=%s reviewer=%s",
        run_id, req.stage, verdict, req.reviewer_id,
    )

    return HumanReviewResponse(
        ok=True,
        run_id=run_id,
        stage=req.stage,
        verdict=verdict,
        recorded_at=recorded_at,
    )