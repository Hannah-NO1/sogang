from __future__ import annotations

import json
import time
import uuid
import os
import httpx
from pathlib import Path
from datetime import datetime
from tqdm import tqdm

# ── 설정 ──────────────────────────────────────────────────────────────
BASE_URL = os.getenv("BATCH_BASE_URL", "http://localhost:8000")

# 사용자가 실제 파일을 넣어둔 절대 경로
EXPERIMENTS_DIR = Path("/Users/kimhannah/Downloads/p2p_flow_agents_demo/backend/data/experiments")
RESULTS_DIR = Path("/Users/kimhannah/Downloads/p2p_flow_agents_demo/backend/data/batch_results")

REPEAT = 20       # 케이스당 반복 횟수
DELAY_SEC = 0.3   # 호출 간격 (rate limit 방지)
N_SETS = 5        # tester_1 ~ tester_5

STAGE_ORDER = [
    "request", "approval_review", "approval_done",
    "contract", "po", "vendor",
    "receiving", "gr",
    "invoice", "match_3way", "billing_ok", "payment",
    "done",
]

# ── Decision 정규화 유틸 ───────────────────────────────────────────────

VALID_DECISIONS = {"PROCEED", "HOLD", "ASK_HUMAN"}

# 모델/API/프롬프트 버전에 따라 달라질 수 있는 decision 표현을 평가용 표준값으로 통일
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
    "REJECT": "HOLD",
    "REJECTED": "HOLD",
    "FAIL": "HOLD",

    "ASK": "ASK_HUMAN",
    "ASK_HUMAN": "ASK_HUMAN",
    "HUMAN_REVIEW": "ASK_HUMAN",
    "REVIEW": "ASK_HUMAN",
    "ESCALATE": "ASK_HUMAN",
}


def normalize_decision(value) -> str | None:
    """
    다양한 decision 표현을 PROCEED / HOLD / ASK_HUMAN 중 하나로 정규화한다.
    정규화할 수 없으면 None을 반환한다.
    """
    if value is None:
        return None

    raw = str(value).strip().upper().replace("-", "_").replace(" ", "_")
    if not raw:
        return None

    return DECISION_ALIASES.get(raw)


def extract_decision_type(decision: dict, data: dict | None = None) -> tuple[str | None, str]:
    """
    API 응답에서 decision 값을 최대한 견고하게 추출한다.
    반환값: (정규화된 decision, source_key)
    """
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


# ── 파일 로드 ──────────────────────────────────────────────────────────

def load_jsonl(path: Path) -> list[dict]:
    lines = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                lines.append(json.loads(line))
    return lines


def build_ground_truth_index(gt_list: list[dict]) -> dict[str, dict]:
    """case_id → ground_truth 딕셔너리"""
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


# ── 단계별 실행 ────────────────────────────────────────────────────────

def run_one_case(
    client: httpx.Client,
    case: dict,
    run_id: str,
) -> list[dict]:
    """
    한 케이스를 stage 순서대로 stop 또는 done까지 실행.
    POST /agent/step 반복 호출 = Run 버튼과 동일한 효과.
    """
    ctx = case.get("context", case)
    results = []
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
            resp = client.post(
                f"{BASE_URL}/agent/step",
                json=payload,
                timeout=60,
            )
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPStatusError as e:
            results.append({
                "run_id": run_id,
                "stage": stage,
                "error": f"HTTP {e.response.status_code}: {e.response.text[:200]}",
            })
            break
        except Exception as e:
            results.append({
                "run_id": run_id,
                "stage": stage,
                "error": str(e),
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
            # 평가에 사용할 표준 decision 값
            "decision_type": parsed_decision,
            # 디버깅용: 어떤 필드에서 decision을 읽었는지 기록
            "decision_source": decision_source,
            # 디버깅용: 원본 decision_type도 남겨둠
            "raw_decision_type": decision.get("decision_type"),
            "raw_decision": decision.get("decision"),
            "stop": stop,
            "reason": data.get("reason"),
            "agent_name": decision.get("agent_name"),
        })

        if stop or not next_stage or next_stage == stage or stage == "done":
            break

        stage = next_stage

    return results


# ── 정답 비교 ──────────────────────────────────────────────────────────

def evaluate(
    case_id: str,
    run_results: list[dict],
    gt: dict | None,
) -> dict:
    """
    실행 결과와 ground_truth를 비교해 정답 여부 반환.
    """
    if not gt:
        return {"case_id": case_id, "gt_available": False}

    # ground_truth에서 expected 추출
    expected_decision = (
        gt.get("audit_agent_decision")
        or gt.get("expected_stop", {}).get("decision")
        or gt.get("expected_decision")
        or "UNKNOWN"
    ).upper()

    expected_stage = (
        gt.get("expected_stop", {}).get("hold_stage")
        or gt.get("stage_focus")
        or gt.get("stage")
        or "UNKNOWN"
    )

    # 실제 결과에서 최종 stop된 스텝 추출
    stopped = [r for r in run_results if r.get("stop")]
    last = stopped[-1] if stopped else (run_results[-1] if run_results else {})

    normalized_last_decision = normalize_decision(last.get("decision_type"))

    if normalized_last_decision:
        actual_decision = normalized_last_decision
        parse_status = "parsed"
    elif last.get("error"):
        # 서버/네트워크 오류는 모델 판단 실패가 아니라 실행 실패로 분리
        actual_decision = "PARSE_FAILED"
        parse_status = "error"
    elif stopped:
        # stop=True인데 decision을 못 읽으면 실제 파싱 문제
        actual_decision = "PARSE_FAILED"
        parse_status = "missing_decision_on_stop"
    elif run_results:
        # stop이 한 번도 없으면 거래가 중지되지 않았다는 뜻이므로 PROCEED로 평가
        actual_decision = "PROCEED"
        parse_status = "implicit_proceed_no_stop"
    else:
        actual_decision = "PARSE_FAILED"
        parse_status = "empty_results"

    actual_stage = last.get("stage", "UNKNOWN")

    # 정답 판정
    expected_decision_norm = normalize_decision(expected_decision) or expected_decision
    decision_match = (actual_decision == expected_decision_norm) or (
        actual_decision == "HOLD"
        and expected_decision in ("HOLD", "ASK", "BLOCK", "REJECT")
    )
    stage_match = actual_stage == expected_stage

    return {
        "case_id": case_id,
        "gt_available": True,
        "expected_decision": expected_decision,
        "actual_decision": actual_decision,
        "parse_status": parse_status,
        "decision_source": last.get("decision_source"),
        "expected_stage": expected_stage,
        "actual_stage": actual_stage,
        "decision_correct": decision_match,
        "stage_correct": stage_match,
        "fully_correct": decision_match and stage_match,
    }


# ── 세트별 실행 ────────────────────────────────────────────────────────

def run_experiment_set(
    set_no: int,
    client: httpx.Client,
    results_dir: Path,
) -> dict:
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
    correct = 0
    evaluated = 0

    print(f"\n[세트 {set_no}] {len(cases)}케이스 × {REPEAT}회 = {total}회")

    with (
        detail_out.open("w", encoding="utf-8") as det_f,
        eval_out.open("w", encoding="utf-8") as eva_f,
        tqdm(total=total, desc=f"세트 {set_no}") as bar,
    ):
        for case in cases:
            case_id = (
                case.get("case_id")
                or case.get("scenario_id")
                or case.get("context", {}).get("scenario_id")
                or "UNKNOWN"
            )
            gt = gt_index.get(str(case_id))

            rep_evals: list[dict] = []

            for rep in range(REPEAT):
                run_id = f"{case_id}-S{set_no}-R{rep+1:02d}-{uuid.uuid4().hex[:6]}"
                results = run_one_case(client, case, run_id)

                # 상세 결과 저장
                for r in results:
                    r["set_no"] = set_no
                    r["rep"] = rep + 1
                    r["case_id"] = case_id
                    det_f.write(json.dumps(r, ensure_ascii=False) + "\n")

                # 정답 비교
                ev = evaluate(case_id, results, gt)
                ev["set_no"] = set_no
                ev["rep"] = rep + 1
                ev["run_id"] = run_id
                eva_f.write(json.dumps(ev, ensure_ascii=False) + "\n")
                rep_evals.append(ev)

                bar.update(1)
                time.sleep(DELAY_SEC)

            # 케이스별 정확도 집계
            if rep_evals and rep_evals[0].get("gt_available"):
                evaluated += REPEAT
                correct += sum(1 for e in rep_evals if e.get("decision_correct"))

    accuracy = correct / evaluated if evaluated else None
    summary = {
        "set_no": set_no,
        "total_cases": len(cases),
        "total_runs": total,
        "evaluated_runs": evaluated,
        "correct_runs": correct,
        "accuracy": round(accuracy, 4) if accuracy is not None else None,
        "detail_file": str(detail_out),
        "eval_file": str(eval_out),
    }

    if accuracy is not None:
        print(f"[세트 {set_no}] 정확도: {correct}/{evaluated} = {accuracy:.1%}")
    else:
        print(f"[세트 {set_no}] GT 없음")

    return summary


# ── 메인 ──────────────────────────────────────────────────────────────

def main() -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    summary_path = RESULTS_DIR / f"batch_summary_{ts}.json"

    all_summaries: list[dict] = []

    with httpx.Client() as client:
        # 서버 헬스 체크
        try:
            client.get(f"{BASE_URL}/docs", timeout=5)
        except Exception:
            print(f"서버에 연결할 수 없습니다: {BASE_URL}")
            print("uvicorn app.main:app --reload --port 8000 을 먼저 실행하세요.")
            return

        for set_no in range(1, N_SETS + 1):
            summary = run_experiment_set(set_no, client, RESULTS_DIR)
            if summary:
                all_summaries.append(summary)

    # 전체 요약 저장
    total_correct = sum(s.get("correct_runs", 0) for s in all_summaries)
    total_eval = sum(s.get("evaluated_runs", 0) for s in all_summaries)
    overall_acc = total_correct / total_eval if total_eval else None

    final_summary = {
        "run_at": ts,
        "repeat_per_case": REPEAT,
        "sets": all_summaries,
        "overall": {
            "total_runs": sum(s.get("total_runs", 0) for s in all_summaries),
            "evaluated_runs": total_eval,
            "correct_runs": total_correct,
            "accuracy": round(overall_acc, 4) if overall_acc is not None else None,
        },
    }

    with summary_path.open("w", encoding="utf-8") as f:
        json.dump(final_summary, f, ensure_ascii=False, indent=2)

    print(f"\n{'=' * 50}")
    print(
        f"전체 정확도: {total_correct}/{total_eval}"
        + (f" = {overall_acc:.1%}" if overall_acc is not None else "")
    )
    print(f"요약 파일: {summary_path}")


if __name__ == "__main__":
    main()