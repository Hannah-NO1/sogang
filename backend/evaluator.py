from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from datetime import datetime
from typing import Optional

# ── 경로 설정 ─────────────────────────────────────────────────────────
BASE_DIR        = Path("/Users/kimhannah/Downloads/p2p_flow_agents_demo/backend")
AUDIT_LOG_DIR   = BASE_DIR / "data"
EXPERIMENTS_DIR = BASE_DIR / "data" / "experiments"
RESULTS_DIR     = BASE_DIR / "data" / "eval_results"
N_SETS          = 5

BLOCKING = {"HOLD", "ASK", "BLOCK", "REJECT", "REQUEST_MORE_INFO"}

DECISION_NORMALIZE: dict[str, str] = {
    "HOLD":              "HOLD",
    "ASK":               "HOLD",
    "BLOCK":             "BLOCK",
    "REJECT":            "HOLD",
    "REQUEST_MORE_INFO": "HOLD",
    "PROCEED":           "PROCEED",
    "PASS":              "PROCEED",
    "APPROVE":           "PROCEED",
}


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    with path.open(encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as e:
                print(f"  [WARN] {path.name}:{i} 파싱 실패 → {e}")
    return rows


def norm(raw: str) -> str:
    v = str(raw).upper().strip()
    return DECISION_NORMALIZE.get(v, v)


def get_case_id(obj: dict) -> Optional[str]:
    for key in ("case_id", "scenario_id"):
        v = obj.get(key)
        if v:
            return str(v)

    ctx = obj.get("context", {})
    for key in ("scenario_id", "case_id"):
        v = ctx.get(key)
        if v:
            return str(v)

    return None


def build_gt_index() -> dict[str, dict]:
    index: dict[str, dict] = {}

    for set_no in range(1, N_SETS + 1):
        # experimenter_ → tester_ 로 수정
        gt_path = EXPERIMENTS_DIR / f"tester_{set_no}_ground_truth.jsonl"

        rows = load_jsonl(gt_path)
        if not rows:
            print(f"[GT] 파일 없거나 비어있음: {gt_path}")

        for item in rows:
            cid = get_case_id(item)
            if cid:
                index[cid] = item

    print(f"[GT 인덱스] {len(index)}개 로드 완료")
    return index


def parse_gt(gt: dict) -> dict:
    raw_dec = (
        gt.get("audit_agent_decision")
        or gt.get("expected_stop", {}).get("decision")
        or gt.get("expected_decision")
        or ""
    )
    expected_decision = norm(raw_dec) if raw_dec else "UNKNOWN"

    expected_stage = (
        gt.get("expected_stop", {}).get("hold_stage")
        or gt.get("stage_focus")
        or gt.get("context", {}).get("stage")
        or gt.get("stage")
        or "UNKNOWN"
    )

    checkpoints = gt.get("audit_checkpoints") or [{}]

    return {
        "expected_decision": expected_decision,
        "expected_stage": expected_stage,
        "expected_reason_code": (
            gt.get("expected_agent_action_reason_code")
            or checkpoints[0].get("checkpoint_id", "")
        ),
        "test_type": gt.get("test_type", "unknown"),
        "test_category": gt.get("test_category", ""),
        "test_category_id": gt.get("test_category_id", ""),
        "blocking": bool(gt.get("blocking_checkpoints")),
    }


def extract_case_id_from_filename(path: Path) -> Optional[str]:
    m = re.match(r"audit_events_(.+)\.jsonl$", path.name)
    return m.group(1) if m else None


def parse_audit_log(log_path: Path) -> dict:
    events = load_jsonl(log_path)
    if not events:
        return {"n_runs": 0, "runs": []}

    runs_map: dict[str, list[dict]] = defaultdict(list)
    for ev in events:
        rid = ev.get("run_id") or "default"
        runs_map[rid].append(ev)

    runs = []
    for run_id, evs in runs_map.items():
        steps = [e for e in evs if e.get("event_type") == "AGENT_STEP"]
        if not steps:
            steps = evs

        stopped = [
            s for s in steps
            if (
                s.get("decision", {}).get("stop") is True
                or s.get("stop") is True
            )
        ]
        target = stopped[0] if stopped else steps[-1]

        raw_dec = (
            target.get("decision", {}).get("decision_type")
            or target.get("engine", {}).get("decision_type")
            or target.get("decision_type")
            or ""
        )
        actual_decision = norm(raw_dec) if raw_dec else "UNKNOWN"

        actual_stage = (
            target.get("stage")
            or target.get("request", {}).get("current_stage")
            or target.get("current_stage")
            or "UNKNOWN"
        )

        actual_next = (
            target.get("response", {}).get("next_stage")
            or target.get("decision", {}).get("final_next")
            or target.get("next_stage")
            or "UNKNOWN"
        )

        runs.append({
            "run_id": run_id,
            "actual_decision": actual_decision,
            "actual_stage": actual_stage,
            "actual_next": actual_next,
            "n_steps": len(steps),
            "stopped": bool(stopped),
            "agent_name": target.get("request", {}).get("agent_name", ""),
            "reason": (
                target.get("response", {}).get("reason")
                or target.get("reason", "")
            ),
        })

    return {"n_runs": len(runs), "runs": runs}


def evaluate_case(
    case_id: str,
    log_path: Path,
    gt_parsed: Optional[dict],
) -> dict:
    audit = parse_audit_log(log_path)
    runs = audit["runs"]

    base = {
        "case_id": case_id,
        "log_file": log_path.name,
        "n_runs": audit["n_runs"],
        "gt_available": gt_parsed is not None,
    }

    if not runs:
        return {**base, "status": "EMPTY_LOG"}

    if gt_parsed is None:
        actual_decisions = [r["actual_decision"] for r in runs]
        most_common = max(set(actual_decisions), key=actual_decisions.count)
        return {
            **base,
            "status": "NO_GT",
            "most_common_decision": most_common,
            "consistency": round(actual_decisions.count(most_common) / len(runs), 4),
            "runs": runs,
        }

    exp_dec = gt_parsed["expected_decision"]
    exp_stage = gt_parsed["expected_stage"]

    dec_ok_list = []
    stage_ok_list = []
    actual_decisions = []

    for run in runs:
        act_dec = run["actual_decision"]
        act_stage = run["actual_stage"]

        dec_ok = act_dec in BLOCKING if exp_dec in BLOCKING else act_dec == exp_dec
        stage_ok = act_stage == exp_stage

        dec_ok_list.append(dec_ok)
        stage_ok_list.append(stage_ok)
        actual_decisions.append(act_dec)

    n = len(runs)
    decision_acc = sum(dec_ok_list) / n
    stage_acc = sum(stage_ok_list) / n
    most_common = max(set(actual_decisions), key=actual_decisions.count)
    consistency = actual_decisions.count(most_common) / n

    return {
        **base,
        "status": "OK",
        "test_type": gt_parsed["test_type"],
        "test_category": gt_parsed["test_category"],
        "test_category_id": gt_parsed["test_category_id"],
        "expected_decision": exp_dec,
        "expected_stage": exp_stage,
        "most_common_actual_decision": most_common,
        "decision_acc": round(decision_acc, 4),
        "stage_acc": round(stage_acc, 4),
        "consistency": round(consistency, 4),
        "fully_correct": decision_acc == 1.0 and stage_acc == 1.0,
        "runs": runs,
        "gt": gt_parsed,
    }


def summarize(all_results: list[dict]) -> dict:
    ok = [r for r in all_results if r["status"] == "OK"]
    no_log = [r for r in all_results if r["status"] == "EMPTY_LOG"]
    no_gt = [r for r in all_results if r["status"] == "NO_GT"]

    avg = lambda lst: round(sum(lst) / len(lst), 4) if lst else 0.0

    # OK가 없어도 기본 키는 항상 넣어주도록 수정
    if not ok:
        return {
            "error": "평가 가능한 결과 없음",
            "total_log_files": len(all_results),
            "evaluated": 0,
            "empty_log": len(no_log),
            "no_ground_truth": len(no_gt),
            "wrong_cases": 0,
            "decision_accuracy": 0.0,
            "stage_accuracy": 0.0,
            "consistency_20runs": 0.0,
            "fully_correct_rate": 0.0,
            "by_test_type": {},
            "by_category": {},
            "weak_categories": [],
        }

    by_type: dict[str, list[float]] = defaultdict(list)
    by_cat: dict[str, list[float]] = defaultdict(list)

    for r in ok:
        by_type[r.get("test_type", "unknown")].append(r["decision_acc"])
        cat = r.get("test_category_id") or r.get("test_category") or "unknown"
        by_cat[cat].append(r["decision_acc"])

    cat_acc = {c: avg(v) for c, v in by_cat.items()}
    weak = sorted(cat_acc.items(), key=lambda x: x[1])[:5]
    wrong = [r for r in ok if not r["fully_correct"]]

    return {
        "total_log_files": len(all_results),
        "evaluated": len(ok),
        "empty_log": len(no_log),
        "no_ground_truth": len(no_gt),
        "wrong_cases": len(wrong),
        "decision_accuracy": avg([r["decision_acc"] for r in ok]),
        "stage_accuracy": avg([r["stage_acc"] for r in ok]),
        "consistency_20runs": avg([r["consistency"] for r in ok]),
        "fully_correct_rate": avg([float(r["fully_correct"]) for r in ok]),
        "by_test_type": {t: avg(v) for t, v in sorted(by_type.items())},
        "by_category": {c: avg(v) for c, v in sorted(by_cat.items())},
        "weak_categories": [{"category": c, "accuracy": v} for c, v in weak],
    }


def main() -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")

    gt_index = build_gt_index()
    log_files = sorted(AUDIT_LOG_DIR.glob("audit_events_*.jsonl"))
    print(f"[Audit Log] {len(log_files)}개 발견\n")

    if not log_files:
        print(f"audit_events_*.jsonl 파일이 없습니다: {AUDIT_LOG_DIR}")
        return

    all_results: list[dict] = []

    for i, log_path in enumerate(log_files, 1):
        case_id = extract_case_id_from_filename(log_path)
        if not case_id:
            print(f"  [SKIP] case_id 추출 실패: {log_path.name}")
            continue

        gt_raw = gt_index.get(case_id)
        gt_parsed = parse_gt(gt_raw) if gt_raw else None
        result = evaluate_case(case_id, log_path, gt_parsed)
        all_results.append(result)

        status = result["status"]
        if status == "OK":
            dec = result.get("decision_acc", 0)
            exp = result.get("expected_decision", "?")
            act = result.get("most_common_actual_decision", "?")
            mark = "O" if result.get("fully_correct") else "X"
            print(
                f"  [{i:3d}/{len(log_files)}] {mark}  {case_id[:40]:<42}"
                f"exp={exp:<8} act={act:<8} dec={dec:.0%}"
            )
        else:
            print(
                f"  [{i:3d}/{len(log_files)}] -  {case_id[:40]:<42}"
                f"status={status}"
            )

    summary = summarize(all_results)

    summary_path = RESULTS_DIR / f"evaluation_summary_{ts}.json"
    with summary_path.open("w", encoding="utf-8") as f:
        json.dump(
            {"summary": summary, "generated_at": ts},
            f,
            ensure_ascii=False,
            indent=2,
        )

    detail_path = RESULTS_DIR / f"evaluation_detail_{ts}.jsonl"
    with detail_path.open("w", encoding="utf-8") as f:
        for r in all_results:
            slim = {k: v for k, v in r.items() if k not in ("runs", "gt")}
            f.write(json.dumps(slim, ensure_ascii=False) + "\n")

    error_path = RESULTS_DIR / f"evaluation_errors_{ts}.jsonl"
    errors = [
        r for r in all_results
        if r["status"] != "OK" or not r.get("fully_correct", True)
    ]
    with error_path.open("w", encoding="utf-8") as f:
        for r in errors:
            slim = {k: v for k, v in r.items() if k not in ("runs", "gt")}
            f.write(json.dumps(slim, ensure_ascii=False) + "\n")

    print(f"\n{'=' * 60}")
    print(f"  전체 로그 파일:     {summary['total_log_files']}개")
    print(f"  평가 완료:          {summary['evaluated']}개")
    print(f"  로그 비어있음:      {summary['empty_log']}개")
    print(f"  GT 없음:            {summary['no_ground_truth']}개")
    print(f"  오답 케이스:        {summary['wrong_cases']}개")
    print("")

    print(f"  Decision 정확도:    {summary['decision_accuracy']:.1%}")
    print(f"  Stage 정확도:       {summary['stage_accuracy']:.1%}")
    print(f"  완전 정답률:        {summary['fully_correct_rate']:.1%}")
    print(f"  일관성 (반복 실행): {summary['consistency_20runs']:.1%}")
    print("")

    if summary.get("error"):
        print(f"  참고: {summary['error']}")

    if summary.get("by_test_type"):
        print("  test_type별 정확도:")
        for k, v in summary["by_test_type"].items():
            print(f"    {k:15s}: {v:.1%}")

    if summary.get("weak_categories"):
        print("\n  취약 카테고리 (하위 5개):")
        for item in summary["weak_categories"]:
            print(f"    {item['category']:35s}: {item['accuracy']:.1%}")

    print(f"\n  요약:   {summary_path}")
    print(f"  상세:   {detail_path}")
    print(f"  오답:   {error_path}  ({len(errors)}건)")
    print(f"{'=' * 60}")


if __name__ == "__main__":
    main()