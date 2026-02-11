# backend/app/runner.py
import asyncio
import uuid
from typing import Dict, List, AsyncIterator

class Runner:
    def __init__(self):
        self.runs: Dict[str, Dict] = {}
        self.queues: Dict[str, asyncio.Queue] = {}

        self.flow = [
            "request",
            "approval",
            "po",
            "gr",
            "3way",
            "payment_gate",
            "payment",
            "done",
        ]

    def has_run(self, run_id: str) -> bool:
        return run_id in self.runs

    def start(self, mode: str = "single") -> str:
        run_id = f"R-{uuid.uuid4().hex[:8]}"
        self.runs[run_id] = {
            "id": run_id,
            "mode": mode,
            "status": "running",
            "current": None,
        }
        self.queues[run_id] = asyncio.Queue()

        # ✅ FastAPI event loop에 태스크 등록
        loop = asyncio.get_event_loop()
        loop.create_task(self._simulate(run_id))

        return run_id

    async def _simulate(self, run_id: str):
        for step in self.flow:
            self.runs[run_id]["current"] = step

            event = {
                "run_id": run_id,
                "step": step,
                "type": "step",
            }

            await self.queues[run_id].put(event)
            await asyncio.sleep(1.2)  # 👈 여기서 천천히 이동하는 것처럼 보임

        await self.queues[run_id].put({
            "run_id": run_id,
            "type": "done",
        })

        self.runs[run_id]["status"] = "done"

    async def subscribe(self, run_id: str) -> AsyncIterator[dict]:
        if run_id not in self.queues:
            return

        q = self.queues[run_id]
        while True:
            evt = await q.get()
            yield evt
            if evt.get("type") == "done":
                break


# 싱글톤
runner = Runner()
