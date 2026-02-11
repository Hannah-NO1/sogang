from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel
from typing import Any, Dict

router = APIRouter(tags=["runs"])

class RunRequest(BaseModel):
    # 프론트가 보내는 payload를 일단 유연하게 받기 위해 Dict로 둠
    payload: Dict[str, Any] = {}

@router.post("/runs")
def create_run(req: RunRequest) -> Dict[str, Any]:
    """
    프론트가 POST /api/runs 로 실행을 요청할 때 받는 엔드포인트.
    실제로는 Orchestrator 실행 결과를 반환하도록 연결하면 됨.
    """
    # TODO: 여기서 Orchestrator를 호출해서 run 수행
    return {
        "ok": True,
        "run_id": "RUN-LOCAL-0001",
        "received": req.payload,
    }
