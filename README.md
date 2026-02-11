# P2P Flow Agents Demo (React Flow + FastAPI)

This demo shows agents (robot avatars) moving across a P2P flowchart while a backend streams SSE events.
It also includes a simple prompt editor (policy/behavior) in the UI.

## 1) Run backend
```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

## 2) Run frontend
```bash
cd frontend
npm install
npm run dev
```

Open: http://localhost:5173

### Controls
- Start MAS: multiple agents move through segments
- Start Single: one agent goes end-to-end
- Pause/Resume/Cancel: run controls (simulated)
- Payment Gate pauses automatically until you Resume
