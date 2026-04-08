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
    out: List[str] = []
    for ch in str(s).strip():
        if ch.isalnum() or ch in ("-", "_"):
            out.append(ch)
        else:
            out.append("_")
    return "".join(out) or "unknown"


def _extract_scenario_id(evt: Dict[str, Any]) -> str:
    """
    우선순위:
    1) evt["request"]["scenario_id"]
    2) evt["scenario_id"]
    3) evt["context"]["scenario_id"]
    4) evt["stage"]
    5) unknown
    """
    req = evt.get("request")
    if isinstance(req, dict):
        scenario_id = req.get("scenario_id")
        if scenario_id:
            return _sanitize_name(str(scenario_id))

    scenario_id = evt.get("scenario_id")
    if scenario_id:
        return _sanitize_name(str(scenario_id))

    ctx = evt.get("context")
    if isinstance(ctx, dict):
        scenario_id = ctx.get("scenario_id")
        if scenario_id:
            return _sanitize_name(str(scenario_id))

    stage = evt.get("stage")
    if stage:
        return _sanitize_name(str(stage))

    return "unknown"


def _extract_run_id(evt: Dict[str, Any]) -> Optional[str]:
    run_id = evt.get("run_id")
    if run_id is not None:
        s = str(run_id).strip()
        return s or None
    return None


def _resolve_file_for_event(evt: Dict[str, Any]) -> Path:
    scenario_id = _extract_scenario_id(evt)
    return (_audit_dir() / f"audit_events_{scenario_id}.jsonl").resolve()


def _ensure_parent_dir(fp: Path) -> None:
    fp.parent.mkdir(parents=True, exist_ok=True)


def get_audit_file_path_for_scenario(scenario_id: str) -> Path:
    sid = _sanitize_name(scenario_id)
    return (_audit_dir() / f"audit_events_{sid}.jsonl").resolve()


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
    payload.setdefault("event_type", "AUDIT_EVENT")

    run_id = _extract_run_id(payload)
    if run_id:
        payload["run_id"] = run_id

    scenario_id = _extract_scenario_id(payload)
    payload.setdefault("scenario_id", scenario_id)

    try:
        line = json.dumps(payload, ensure_ascii=False, default=str)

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
            print(
                f"[AUDIT_WRITE_OK] path={fp} scenario_id={scenario_id} run_id={run_id or '-'}",
                file=sys.stderr,
            )

    except Exception as e:
        if _debug_audit_enabled():
            print(f"[AUDIT_WRITE_FAIL] {type(e).__name__}: {e}", file=sys.stderr)
            print(f"[AUDIT_WRITE_FAIL] cwd={os.getcwd()}", file=sys.stderr)
        return


# -----------------------------
# read helpers
# -----------------------------
def _safe_load_json_line(line: str) -> Optional[Dict[str, Any]]:
    s = line.strip()
    if not s:
        return None
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except Exception:
        return None
    return None


def _sort_events(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    def _key(evt: Dict[str, Any]) -> str:
        return str(evt.get("ts") or "")

    return sorted(rows, key=_key)


def _read_file_into_rows(
    fp: Path,
    *,
    rows: List[Dict[str, Any]],
    run_id: Optional[str] = None,
) -> None:
    if not fp.exists():
        return

    with _LOCK:
        with fp.open("r", encoding="utf-8") as f:
            for line in f:
                evt = _safe_load_json_line(line)
                if evt is None:
                    continue

                if run_id:
                    evt_run_id = str(evt.get("run_id") or "").strip()
                    if evt_run_id != run_id:
                        continue

                rows.append(evt)


def read_audit_events(
    scenario_id: Optional[str] = None,
    run_id: Optional[str] = None,
    limit: int = 200,
) -> List[Dict[str, Any]]:
    """
    - scenario_id를 주면 해당 파일에서 읽음
    - scenario_id가 없으면 audit_events_*.jsonl 전체를 스캔
    - run_id가 있으면 해당 run_id만 필터링
    """
    rows: List[Dict[str, Any]] = []

    normalized_run_id = str(run_id).strip() if run_id else None

    if scenario_id:
        fp = get_audit_file_path_for_scenario(str(scenario_id))
        _read_file_into_rows(fp, rows=rows, run_id=normalized_run_id)
        rows = _sort_events(rows)
        return rows[-limit:]

    for fp in sorted(_audit_dir().glob("audit_events_*.jsonl")):
        _read_file_into_rows(fp, rows=rows, run_id=normalized_run_id)

    rows = _sort_events(rows)
    return rows[-limit:]


def read_audit_events_for_run(run_id: str, limit: int = 200) -> List[Dict[str, Any]]:
    rid = str(run_id).strip()
    if not rid:
        return []
    return read_audit_events(scenario_id=None, run_id=rid, limit=limit)


def read_audit_events_for_scenario(scenario_id: str, limit: int = 200) -> List[Dict[str, Any]]:
    sid = str(scenario_id).strip()
    if not sid:
        return []
    return read_audit_events(scenario_id=sid, run_id=None, limit=limit)