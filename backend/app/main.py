from __future__ import annotations

import logging
import os

# =============================================================================
# OpenMP / MKL 안전 설정
# =============================================================================
# macOS + conda 환경에서 다음 오류를 방지하기 위한 설정:
#   OMP: Error #15: Initializing libomp.dylib, but found libomp.dylib already initialized.
#
# 반드시 numpy, sklearn, torch, faiss, sentence_transformers, transformers 등
# ML/LLM 관련 라이브러리가 import되기 전에 실행되어야 한다.
# =============================================================================
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncGenerator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.models import RunRequest, RunResponse
from app.api.runs import router as runs_router
from app.routes.agent import router as agent_router   # /agent/step
from app.api.audit import router as audit_router      # /api/audit/runs/{run_id}

logger = logging.getLogger(__name__)


# =============================================================================
# lifespan — 앱 시작/종료 시 리소스 관리
# =============================================================================
# 기존에는 Orchestrator()를 모듈 레벨에서 즉시 생성했는데,
# 초기화 비용이 크거나 DB 연결이 포함된 경우 앱 시작이 느려지는 문제가 있었음.
# FastAPI lifespan으로 이동해 앱 상태(app.state)에 보관.
# =============================================================================

@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    # ── 시작 ──────────────────────────────────────────────────────────
    logger.info("P2P Orchestrator 시작")
    try:
        from app.orchestrator import Orchestrator
        app.state.orch = Orchestrator()
        logger.info("Orchestrator 초기화 완료")
    except Exception as e:
        logger.warning("Orchestrator 초기화 실패 (레거시 /api/run 비활성): %s", e)
        app.state.orch = None

    yield

    # ── 종료 ──────────────────────────────────────────────────────────
    logger.info("P2P Orchestrator 종료")


# =============================================================================
# FastAPI 앱 생성
# =============================================================================

app = FastAPI(
    title="P2P Audit/Anomaly Orchestrator",
    description="구매 프로세스 멀티 에이전트 감사 및 이상탐지 시스템",
    version="1.0.0",
    lifespan=lifespan,
)


# =============================================================================
# CORS 설정
# =============================================================================
# 개발: localhost:5173 (Vite)
# 운영: CORS_ORIGINS 환경변수로 허용 출처 지정
#   예) CORS_ORIGINS=https://myapp.example.com,https://admin.example.com
# =============================================================================

_cors_origins_raw = os.getenv("CORS_ORIGINS", "").strip()
_cors_origins: list[str] = (
    [o.strip() for o in _cors_origins_raw.split(",") if o.strip()]
    if _cors_origins_raw
    else [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],   # OPTIONS 포함
    allow_headers=["*"],
)

logger.debug("CORS 허용 출처: %s", _cors_origins)


# =============================================================================
# API 라우터 연결
# =============================================================================
# 주의: StaticFiles mount보다 반드시 먼저 등록해야 /api, /agent 경로가 가려지지 않음.
# =============================================================================

app.include_router(runs_router,  prefix="/api")   # /api/runs
app.include_router(agent_router)                  # /agent/step
app.include_router(audit_router, prefix="/api")   # /api/audit/runs/{run_id}


# =============================================================================
# Health Check
# =============================================================================

@app.get("/health", tags=["system"])
def health() -> dict:
    return {
        "ok":           True,
        "orchestrator": app.state.orch is not None,
    }


# =============================================================================
# 레거시 엔드포인트: /api/run (Orchestrator 직접 실행)
# =============================================================================
# /api/runs + /agent/step 조합이 현재 권장 방식.
# 하위 호환을 위해 유지하되 async def로 변경해 이벤트 루프 블로킹 방지.
# Orchestrator가 초기화되지 않은 경우 503 반환.
# =============================================================================

@app.post("/api/run", response_model=RunResponse, tags=["legacy"])
async def run(req: RunRequest) -> RunResponse:
    """
    레거시 엔드포인트.
    신규 개발은 POST /api/runs + POST /agent/step 조합을 사용하세요.
    """
    orch = app.state.orch
    if orch is None:
        from fastapi import HTTPException
        raise HTTPException(
            status_code=503,
            detail="Orchestrator가 초기화되지 않았습니다.",
        )
    import asyncio
    out = await asyncio.to_thread(orch.run, req.context)
    return RunResponse(output=out)


# =============================================================================
# 프론트엔드 단일 포트 서빙 (StaticFiles)
# =============================================================================
# 사용법:
#   1) frontend에서 `npm run build`
#   2) backend에서 `uvicorn app.main:app --port 8000`
#
# 주의:
# - API 라우터 등록 후 "맨 마지막"에 mount 해야 /api, /agent가 안 가려짐
# - FRONTEND_DIST 경로는 FRONTEND_DIST_PATH 환경변수로 재정의 가능
# =============================================================================

_frontend_dist_default = Path(__file__).resolve().parents[2] / "frontend" / "dist"
FRONTEND_DIST = Path(
    os.getenv("FRONTEND_DIST_PATH", str(_frontend_dist_default))
).resolve()

if FRONTEND_DIST.exists():
    app.mount(
        "/",
        StaticFiles(directory=str(FRONTEND_DIST), html=True),
        name="frontend",
    )
    logger.info("프론트엔드 정적 파일 서빙: %s", FRONTEND_DIST)
else:
    logger.info("프론트엔드 dist 없음 — API 전용 모드로 실행 (%s)", FRONTEND_DIST)