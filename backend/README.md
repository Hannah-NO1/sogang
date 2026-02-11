# Backend (FastAPI)

## Run
```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

API:
- GET /api/flow
- GET/PUT /api/prompts/{prompt_id}
- POST /api/runs
- GET /api/runs/{run_id}/events  (SSE)
- POST /api/runs/{run_id}/pause|resume|cancel
