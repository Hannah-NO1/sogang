from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.models import RunRequest, RunResponse
from app.orchestrator import Orchestrator
from app.api.runs import router as runs_router
from app.routes.agent import router as agent_router  # ✅ /agent/step

app = FastAPI(title="P2P Audit/Anomaly Orchestrator")

# ✅ CORS: dev(Vite 5173)에서 API 호출 허용
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],   # OPTIONS 포함
    allow_headers=["*"],
)

# ✅ API 라우터 연결
app.include_router(runs_router, prefix="/api")  # /api/runs
app.include_router(agent_router)               # /agent/step

orch = Orchestrator()


@app.get("/health")
def health():
    return {"ok": True}


# (선택) 기존 엔드포인트 유지: /api/run
@app.post("/api/run", response_model=RunResponse)
def run(req: RunRequest):
    out = orch.run(req.context)
    return RunResponse(output=out)


# ✅ (추가) 프론트 단일포트 서빙: http://localhost:8000 에서 React도 같이 제공
# 사용법:
#   1) frontend에서 `npm run build`
#   2) backend에서 `uvicorn app.main:app --reload --port 8000`
#
# 주의:
# - API 라우터 등록 후 "맨 마지막"에 mount 해야 /api, /agent가 안 가려짐
FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if FRONTEND_DIST.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST), html=True), name="frontend")
