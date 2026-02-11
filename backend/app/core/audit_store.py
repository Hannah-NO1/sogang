# backend/app/core/audit_store.py
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from datetime import datetime
from typing import Any, Dict, List, Optional
import threading

_LOCK = threading.Lock()

# -----------------------------
# env / debug
# -----------------------------
def _debug_audit_enabled() -> bool:
    v = str(os.getenv("DEBUG_AUDIT", "")).strip().lower()
    return v in ("1", "true", "yes", "y", "on")


def _backend_root() -> Path:
    # backend/app/core/audit_store.py 기준: parents[2] == backend
    return Path(__file__).resolve().parents[2]


def _audit_dir() -> Path:
    # 기본: backend/data
    d = str(os.getenv("AUDIT_DIR", "")).strip()
    if d:
        p = Path(d)
        if not p.is_absolute():
            p = _backend_root() / p
        p = p.resolve()
    else:
        p = (_backend_root() / "data").resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p


def _sanitize_name(s: str) -> str:
    # 파일명 안전하게
    out = []
    for ch in s.strip():
        if ch.isalnum() or ch in ("-", "_"):
            out.append(ch)
        else:
            out.append("_")
    return "".join(out) or "unknown"


def _resolve_file_for_event(evt: Dict[str, Any]) -> Path:
    """
    우선순위:
    1) evt["request"]["scenario_id"] (agent.py에서 넣고 있음)
    2) evt["scenario_id"]
    3) evt["stage"] fallback
    """
    scenario_id = None
    req = evt.get("request")
    if isinstance(req, dict):
        scenario_id = req.get("scenario_id")

    if not scenario_id:
        scenario_id = evt.get("scenario_id")

    if not scenario_id:
        scenario_id = evt.get("stage") or "unknown"

    scenario_id = _sanitize_name(str(scenario_id))
    return (_audit_dir() / f"audit_events_{scenario_id}.jsonl").resolve()


def _ensure_parent_dir(fp: Path) -> None:
    fp.parent.mkdir(parents=True, exist_ok=True)


# -----------------------------
# write
# -----------------------------
def append_audit_event(evt: Dict[str, Any]) -> None:
    """
    JSONL append
    - scenario_id별로 파일 분리 저장: data/audit_events_{scenario}.jsonl
    - DEBUG_AUDIT=1이면 write 경로/에러 출력
    """
    payload = dict(evt)
    payload.setdefault("ts", datetime.utcnow().isoformat() + "Z")

    try:
        line = json.dumps(payload, ensure_ascii=False)

        fp = _resolve_file_for_event(payload)
        _ensure_parent_dir(fp)

        with _LOCK:
            with fp.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
                try:
                    os.fsync(f.fileno())
                except Exception:
                    pass

        if _debug_audit_enabled():
            print(f"[AUDIT_WRITE_OK] path={fp}", file=sys.stderr)

    except Exception as e:
        if _debug_audit_enabled():
            print(f"[AUDIT_WRITE_FAIL] {type(e).__name__}: {e}", file=sys.stderr)
            print(f"[AUDIT_WRITE_FAIL] cwd={os.getcwd()}", file=sys.stderr)
        return


# -----------------------------
# read helper (optional)
# -----------------------------
def read_audit_events(
    scenario_id: Optional[str] = None,
    run_id: Optional[str] = None,
    limit: int = 200,
) -> List[Dict[str, Any]]:
    """
    scenario_id를 주면 해당 파일에서 읽고,
    scenario_id가 없으면 data/audit_events_*.jsonl 전체에서 (간단) 합쳐 읽음.
    """
    rows: List[Dict[str, Any]] = []

    def _read_file(fp: Path) -> None:
        nonlocal rows
        if not fp.exists():
            return
        with _LOCK:
            with fp.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        evt = json.loads(line)
                    except Exception:
                        continue
                    if run_id and evt.get("run_id") != run_id:
                        continue
                    rows.append(evt)

    if scenario_id:
        sid = _sanitize_name(str(scenario_id))
        fp = (_audit_dir() / f"audit_events_{sid}.jsonl").resolve()
        _read_file(fp)
        return rows[-limit:]

    # 전체 합치기 (필요 시만)
    for fp in sorted(_audit_dir().glob("audit_events_*.jsonl")):
        _read_file(fp)

    return rows[-limit:]
