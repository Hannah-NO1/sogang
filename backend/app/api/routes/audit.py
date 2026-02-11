from fastapi import APIRouter
from pathlib import Path
import json

router = APIRouter(prefix="/api/audit", tags=["audit"])
LOG_PATH = Path("data/audit_log.jsonl")

@router.get("/runs/{run_id}")
def get_run(run_id: str):
    events = []
    if LOG_PATH.exists():
        for line in LOG_PATH.read_text(encoding="utf-8").splitlines():
            e = json.loads(line)
            if e.get("run_id") == run_id:
                events.append(e)
    return {"run_id": run_id, "events": events}
