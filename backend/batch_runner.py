from __future__ import annotations

import json
import os
import socket
import time
import uuid
from pathlib import Path
from datetime import datetime
from typing import Any

import httpx
from tqdm import tqdm

# ── 설정 ──────────────────────────────────────────────────────────────
BASE_URL = os.getenv("BATCH_BASE_URL", "http://localhost:8000").rstrip("/")

# 사용자가 실제 파일을 넣어둔 절대 경로
EXPERIMENTS_DIR = Path(os.getenv(
    "EXPERIMENTS_DIR",
    "/Users/kimhannah/Downloads/p2p_flow_agents_demo/backend/data/experiments",
))
RESULTS_DIR = Path(os.getenv(
    "RESULTS_DIR",
    "/Users/kimhannah/Downloads/p2p_flow_agents_demo/backend/data/batch_results",
))

REPEAT = int(os.getenv("BATCH_REPEAT", "3"))
DELAY_SEC = float(os.getenv("BATCH_DELAY_SEC", "0.3"))
N_SETS = int(os.getenv("BATCH_N_SETS", "5"))

# 서버가 죽었을 때 의미 없는 200회 반복을 막기 위한 안전장치
ABORT_ON_CONNECTION_REFUSED = True
MAX_CONSECUTIVE_INFRA_ERRORS = int(os.getenv("MAX_CONSECUTIVE_INFRA_ERRORS", "3"))

STAGE_ORDER = [
    "request", "approval_review", "approval_done",
    "contract", "po", "vendor",
    "receiving", "gr",
    "invoice", "match_3way", "billing_ok", "payment",
    "done",
]

# ── Decision 정규화 유틸 ───────────────────────────────────────────────

# REJECT를 HOLD로 합치지 않는다. ground_truth에 REJECT가 있으므로 별도 decision으로 유지한다.
VALID_DECISIONS = {"PROCEED", "HOLD", "ASK_HUMAN", "REJECT"}

DECISION_ALIASES = {
    "PROCEED": "PROCEED",
    "PASS": "PROCEED",
    "ALLOW": "PROCEED",
    "APPROVE": "PROCEED",
    "APPROVED": "PROCEED",
    "CONTINUE": "PROCEED",
    "NO_STOP": "PROCEED",

    "HOLD": "HOLD",
    "STOP": "HOLD",
    "BLOCK": "HOLD",
    "WAIT": "HOLD",
    "PENDING": "HOLD",

    "ASK": "ASK_HUMAN",
    "ASK_HUMAN": "ASK_HUMAN",
    "HUMAN_REVIEW": "ASK_HUMAN",
    "REVIEW": "ASK_HUMAN",
    "ESCALATE": "ASK_HUMAN",

    "REJECT": "REJECT",
    "REJECTED": "REJECT",
    "DENY": "REJECT",
    "DENIED": "REJECT",
    "FAIL": "REJECT",
}


def normalize_decision(value: Any) -> str | None:
    if value is None:
        return None
    raw = str(value).strip().upper().replace("-", "_").replace(" ", "_")
    if not raw:
        return None
    return DECISION_ALIASES.get(raw)


def extract_decision_type(decision: dict, data: dict | None = None) -> tuple[str | None, str]:
    data = data or {}
    candidates = [
        ("decision.decision_type", decision.get("decision_type")),
        ("decision.decision", decision.get("decision")),
        ("decision.action", decision.get("action")),
        ("decision.result", decision.get("result")),
        ("decision.status", decision.get("status")),
        ("data.decision_type", data.get("decision_type")),
        ("data.decision", data.get("decision")),
        ("data.action", data.get("action")),
        ("data.result", data.get("result")),
    ]
    for source, value in candidates:
        normalized = normalize_decision(value)
        if normalized:
            return normalized, source
    return None, "missing_or_unrecognized"


# ── 오류 분류 / 중단 제어 ──────────────────────────────────────────────

class AbortBatch(RuntimeError):
    pass


def classify_error(error: Any) -> str:
    e = str(error).lower()
    if "connection refused" in e or "errno 61" in e or "connecterror" in e:
        return "CONNECTION_REFUSED"
    if "timed out" in e or "timeout" in e or "readtimeout" in e:
        return "TIMEOUT"
    if "server disconnected" in e or "remote protocol" in e:
        return "SERVER_DISCONNECTED"
    if "http 5" in e:
        return "HTTP_5XX"
    if "http 4" in e:
        return "HTTP_4XX"
    return "UNKNOWN_ERROR"


def is_infra_error(error_type: str | None) -> bool:
    return error_type in {
        "CONNECTION_REFUSED",
        "TIMEOUT",
        "SERVER_DISCONNECTED",
        "HTTP_5XX",
        "UNKNOWN_ERROR",
    }


def check_tcp_port(url: str, timeout: float = 3.0) -> bool:
    parsed = httpx.URL(url)
    host = parsed.host or "localhost"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def check_server_health(client: httpx.Client) -> bool:
    """FastAPI 서버 자체가 살아 있는지 확인한다."""
    if not check_tcp_port(BASE_URL):
        return False

    for path in ("/health", "/docs", "/openapi.json"):
        try:
            resp = client.get(f"{BASE_URL}{path}", timeout=5)
            if resp.status_code < 500:
                return True
        except Exception:
            continue
    return False


# ── 파일 로드 ──────────────────────────────────────────────────────────

def load_jsonl(path: Path) -> list[dict]:
    lines: list[dict] = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                lines.append(json.loads(line))
    return lines


def build_ground_truth_index(gt_list: list[dict]) -> dict[str, dict]:
    index: dict[str, dict] = {}
    for item in gt_list:
        cid = (
            item.get("case_id")
            or item.get("scenario_id")
            or item.get("context", {}).get("scenario_id")
        )
        if cid:
            index[str(cid)] = item
    return index


def get_case_id(case: dict) -> str:
    return str(
        case.get("case_id")
        or case.get("scenario_id")
        or case.get("context", {}).get("scenario_id")
        or "UNKNOWN"
    )


# ── 단계별 실행 ────────────────────────────────────────────────────────

def run_one_case(client: httpx.Client, case: dict, run_id: str) -> list[dict]:
    ctx = case.get("context", case)
    results: list[dict] = []
    stage = ctx.get("stage", STAGE_ORDER[0])

    for _ in range(len(STAGE_ORDER) + 1):
        payload = {
            "run_id": run_id,
            "current_stage": stage,
            "context": ctx,
            "policy_text": "",
            "history": [],
        }
        try:
            resp = client.post(f"{BASE_URL}/agent/step", json=payload, timeout=60)
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPStatusError as e:
            err = f"HTTP {e.response.status_code}: {e.response.text[:300]}"
            results.append({
                "run_id": run_id,
                "stage": stage,
                "error": err,
                "error_type": classify_error(err),
                "run_status": "ERROR",
            })
            break
        except Exception as e:
            err = str(e)
            results.append({
                "run_id": run_id,
                "stage": stage,
                "error": err,
                "error_type": classify_error(err),
                "run_status": "ERROR",
            })
            break

        decision = data.get("decision", {}) or {}
        next_stage = data.get("next_stage")
        stop = bool(decision.get("stop", False))
        parsed_decision, decision_source = extract_decision_type(decision, data)

        results.append({
            "run_id": run_id,
            "stage": stage,
            "next_stage": next_stage,
            "decision_type": parsed_decision,
            "decision_source": decision_source,
            "raw_decision_type": decision.get("decision_type"),
            "raw_decision": decision.get("decision"),
            "stop": stop,
            "reason": data.get("reason") or decision.get("reason"),
            "agent_name": decision.get("agent_name"),
            "run_status": "OK",
        })

        if stop or not next_stage or next_stage == stage or stage == "done":
            break
        stage = next_stage

    return results


# ── 정답 비교 ──────────────────────────────────────────────────────────

def extract_expected(gt: dict) -> tuple[str, str]:
    expected_decision_raw = (
        gt.get("audit_agent_decision")
        or gt.get("expected_stop", {}).get("decision")
        or gt.get("expected_decision")
        or "UNKNOWN"
    )
    expected_decision = normalize_decision(expected_decision_raw) or str(expected_decision_raw).upper()

    expected_stage = (
        gt.get("expected_stop", {}).get("hold_stage")
        or gt.get("stage_focus")
        or gt.get("stage")
        or "UNKNOWN"
    )
    return expected_decision, expected_stage


def evaluate(case_id: str, run_results: list[dict], gt: dict | None) -> dict:
    if not gt:
        return {
            "case_id": case_id,
            "gt_available": False,
            "eval_status": "NO_GT",
            "decision_correct": None,
            "stage_correct": None,
            "fully_correct": None,
        }

    expected_decision, expected_stage = extract_expected(gt)

    last = run_results[-1] if run_results else {}
    error = last.get("error")
    error_type = last.get("error_type")

    # 핵심 수정 1: 서버/네트워크 오류는 decision 오답이 아니라 평가 제외
    if error:
        status = "INFRA_ERROR" if is_infra_error(error_type) else "RUN_ERROR"
        return {
            "case_id": case_id,
            "gt_available": True,
            "expected_decision": expected_decision,
            "actual_decision": None,
            "expected_stage": expected_stage,
            "actual_stage": None,
            "decision_correct": None,
            "stage_correct": None,
            "fully_correct": None,
            "eval_status": status,
            "parse_status": "not_evaluated_due_to_error",
            "error_type": error_type,
            "error": error,
        }

    # 정상 응답 중 최종 stop 스텝 또는 마지막 스텝을 평가
    stopped = [r for r in run_results if r.get("stop")]
    target = stopped[-1] if stopped else last

    actual_decision = normalize_decision(target.get("decision_type"))
    actual_stage = target.get("stage")

    if not actual_decision:
        # 핵심 수정 2: 응답은 왔지만 decision_type이 없으면 파싱 오류로 별도 집계
        return {
            "case_id": case_id,
            "gt_available": True,
            "expected_decision": expected_decision,
            "actual_decision": None,
            "expected_stage": expected_stage,
            "actual_stage": actual_stage,
            "decision_correct": None,
            "stage_correct": None,
            "fully_correct": None,
            "eval_status": "PARSE_ERROR",
            "parse_status": "missing_or_unrecognized_decision",
            "decision_source": target.get("decision_source"),
            "error_type": "MISSING_DECISION_TYPE",
        }

    decision_match = actual_decision == expected_decision
    stage_match = actual_stage == expected_stage

    return {
        "case_id": case_id,
        "gt_available": True,
        "expected_decision": expected_decision,
        "actual_decision": actual_decision,
        "expected_stage": expected_stage,
        "actual_stage": actual_stage,
        "decision_correct": decision_match,
        "stage_correct": stage_match,
        "fully_correct": decision_match and stage_match,
        "eval_status": "EVALUATED",
        "parse_status": "parsed",
        "decision_source": target.get("decision_source"),
        "error_type": None,
    }


# ── 세트별 실행 ────────────────────────────────────────────────────────

def summarize_evals(rep_evals: list[dict]) -> dict:
    evaluated = [e for e in rep_evals if e.get("eval_status") == "EVALUATED"]
    infra_errors = [e for e in rep_evals if e.get("eval_status") == "INFRA_ERROR"]
    parse_errors = [e for e in rep_evals if e.get("eval_status") == "PARSE_ERROR"]
    run_errors = [e for e in rep_evals if e.get("eval_status") == "RUN_ERROR"]

    correct = sum(1 for e in evaluated if e.get("decision_correct") is True)
    full_correct = sum(1 for e in evaluated if e.get("fully_correct") is True)

    return {
        "evaluated_runs": len(evaluated),
        "correct_runs": correct,
        "fully_correct_runs": full_correct,
        "infra_error_runs": len(infra_errors),
        "parse_error_runs": len(parse_errors),
        "run_error_runs": len(run_errors),
    }


def run_experiment_set(set_no: int, client: httpx.Client, results_dir: Path) -> dict:
    input_path = EXPERIMENTS_DIR / f"tester_{set_no}_agent_input.jsonl"
    gt_path = EXPERIMENTS_DIR / f"tester_{set_no}_ground_truth.jsonl"

    if not input_path.exists():
        print(f"[세트 {set_no}] 파일 없음: {input_path}")
        return {}

    cases = load_jsonl(input_path)
    gt_list = load_jsonl(gt_path) if gt_path.exists() else []
    gt_index = build_ground_truth_index(gt_list)

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    detail_out = results_dir / f"set{set_no}_detail_{ts}.jsonl"
    eval_out = results_dir / f"set{set_no}_eval_{ts}.jsonl"

    total = len(cases) * REPEAT
    all_evals: list[dict] = []
    consecutive_infra_errors = 0

    print(f"\n[세트 {set_no}] {len(cases)}케이스 × {REPEAT}회 = {total}회")

    with (
        detail_out.open("w", encoding="utf-8") as det_f,
        eval_out.open("w", encoding="utf-8") as eva_f,
        tqdm(total=total, desc=f"세트 {set_no}") as bar,
    ):
        for case in cases:
            case_id = get_case_id(case)
            gt = gt_index.get(str(case_id))

            for rep in range(REPEAT):
                run_id = f"{case_id}-S{set_no}-R{rep + 1:02d}-{uuid.uuid4().hex[:6]}"
                results = run_one_case(client, case, run_id)

                for r in results:
                    r["set_no"] = set_no
                    r["rep"] = rep + 1
                    r["case_id"] = case_id
                    det_f.write(json.dumps(r, ensure_ascii=False) + "\n")
                    det_f.flush()

                ev = evaluate(case_id, results, gt)
                ev["set_no"] = set_no
                ev["rep"] = rep + 1
                ev["run_id"] = run_id
                eva_f.write(json.dumps(ev, ensure_ascii=False) + "\n")
                eva_f.flush()
                all_evals.append(ev)

                if ev.get("eval_status") == "INFRA_ERROR":
                    consecutive_infra_errors += 1
                else:
                    consecutive_infra_errors = 0

                bar.update(1)

                # 핵심 수정 3: 서버가 죽었으면 같은 오류 로그를 200번 만들지 않고 즉시 중단
                if (
                    ABORT_ON_CONNECTION_REFUSED
                    and ev.get("error_type") == "CONNECTION_REFUSED"
                ):
                    raise AbortBatch(
                        f"[세트 {set_no}] CONNECTION_REFUSED 발생. "
                        f"LLM/FastAPI 서버 상태를 확인해야 하므로 batch를 중단합니다. "
                        f"case_id={case_id}, rep={rep + 1}"
                    )

                if consecutive_infra_errors >= MAX_CONSECUTIVE_INFRA_ERRORS:
                    raise AbortBatch(
                        f"[세트 {set_no}] 인프라 오류가 {consecutive_infra_errors}회 연속 발생하여 batch를 중단합니다."
                    )

                time.sleep(DELAY_SEC)

    counts = summarize_evals(all_evals)
    accuracy = (
        counts["correct_runs"] / counts["evaluated_runs"]
        if counts["evaluated_runs"]
        else None
    )

    summary = {
        "set_no": set_no,
        "total_cases": len(cases),
        "planned_runs": total,
        "actual_runs": len(all_evals),
        **counts,
        "accuracy": round(accuracy, 4) if accuracy is not None else None,
        "detail_file": str(detail_out),
        "eval_file": str(eval_out),
    }

    if accuracy is not None:
        print(f"[세트 {set_no}] 평가 가능 정확도: {counts['correct_runs']}/{counts['evaluated_runs']} = {accuracy:.1%}")
    else:
        print(f"[세트 {set_no}] 평가 가능 샘플 없음. infra_error={counts['infra_error_runs']}, parse_error={counts['parse_error_runs']}")

    return summary


# ── 메인 ──────────────────────────────────────────────────────────────

def main() -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    summary_path = RESULTS_DIR / f"batch_summary_{ts}.json"

    all_summaries: list[dict] = []

    with httpx.Client() as client:
        if not check_server_health(client):
            print(f"서버에 연결할 수 없습니다: {BASE_URL}")
            print("먼저 아래처럼 서버를 실행하고, /docs 또는 /health가 열리는지 확인하세요.")
            print("  uvicorn app.main:app --reload --port 8000")
            return

        try:
            for set_no in range(1, N_SETS + 1):
                summary = run_experiment_set(set_no, client, RESULTS_DIR)
                if summary:
                    all_summaries.append(summary)
        except AbortBatch as e:
            print(f"\n[중단] {e}")

    total_correct = sum(s.get("correct_runs", 0) for s in all_summaries)
    total_eval = sum(s.get("evaluated_runs", 0) for s in all_summaries)
    total_infra = sum(s.get("infra_error_runs", 0) for s in all_summaries)
    total_parse = sum(s.get("parse_error_runs", 0) for s in all_summaries)
    total_actual = sum(s.get("actual_runs", 0) for s in all_summaries)
    overall_acc = total_correct / total_eval if total_eval else None

    final_summary = {
        "run_at": ts,
        "base_url": BASE_URL,
        "repeat_per_case": REPEAT,
        "sets": all_summaries,
        "overall": {
            "actual_runs": total_actual,
            "evaluated_runs": total_eval,
            "correct_runs": total_correct,
            "infra_error_runs": total_infra,
            "parse_error_runs": total_parse,
            "accuracy": round(overall_acc, 4) if overall_acc is not None else None,
        },
    }

    with summary_path.open("w", encoding="utf-8") as f:
        json.dump(final_summary, f, ensure_ascii=False, indent=2)

    print(f"\n{'=' * 50}")
    if overall_acc is None:
        print(f"전체 정확도: 평가 가능 샘플 없음")
    else:
        print(f"전체 정확도: {total_correct}/{total_eval} = {overall_acc:.1%}")
    print(f"인프라 오류: {total_infra}, 파싱 오류: {total_parse}")
    print(f"요약 파일: {summary_path}")


if __name__ == "__main__":
    main()