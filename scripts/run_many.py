#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Run the P2P agent loop multiple times from terminal.

It calls:
- POST {base_url}/api/runs   -> {run_id}
- POST {base_url}/agent/step repeatedly until done or STOP(ASK/HOLD/BLOCK) or max_steps.

It loads context from a JSON file (e.g., frontend/public/context.json) each run.
Optionally writes every step response to a JSONL file for later analytics.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


Stage = str  # keep flexible on purpose


def _http_json(method: str, url: str, payload: Optional[Dict[str, Any]] = None, timeout: int = 30) -> Dict[str, Any]:
    data = None
    headers = {"Content-Type": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    req = Request(url=url, data=data, method=method.upper(), headers=headers)
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            if not raw.strip():
                return {}
            return json.loads(raw)
    except HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        raise RuntimeError(f"HTTPError {e.code} {e.reason} for {url}\n{body}") from e
    except URLError as e:
        raise RuntimeError(f"URLError for {url}: {e}") from e
    except json.JSONDecodeError as e:
        raise RuntimeError(f"Invalid JSON response from {url}: {e}") from e


def load_context(ctx_path: Path) -> Dict[str, Any]:
    if not ctx_path.exists():
        raise FileNotFoundError(f"context file not found: {ctx_path}")
    with ctx_path.open("r", encoding="utf-8") as f:
        return json.load(f)


def start_run(base_url: str, mode: str = "single") -> str:
    url = f"{base_url.rstrip('/')}/api/runs"
    j = _http_json("POST", url, {"mode": mode})
    rid = (j.get("run_id") or "").strip()
    if not rid:
        raise RuntimeError(f"start_run(): missing run_id in response: {j}")
    return rid


def agent_step(
    base_url: str,
    run_id: str,
    current_stage: Stage,
    context: Dict[str, Any],
    policy_text: str,
    history: List[Dict[str, Any]],
) -> Dict[str, Any]:
    url = f"{base_url.rstrip('/')}/agent/step"
    payload = {
        "run_id": run_id,
        "current_stage": current_stage,
        "context": context,
        "policy_text": policy_text or "",
        "history": history[-12:],
    }
    return _http_json("POST", url, payload)


def get_decision_type(resp: Dict[str, Any]) -> str:
    d = resp.get("decision") or {}
    dt = d.get("decision_type") or ""
    return str(dt).upper().strip() or "PROCEED"


def run_one(
    *,
    base_url: str,
    ctx: Dict[str, Any],
    policy_text: str,
    max_steps: int,
    sleep_ms: int,
    verbose: bool,
    out_jsonl: Optional[Path],
    run_index: int,
) -> Tuple[str, Stage, str, int]:
    """
    Returns: (run_id, last_stage, status, steps_executed)
      status: DONE | STOP(ASK/HOLD/BLOCK) | MAX_STEPS
    """
    rid = start_run(base_url, mode="single")
    stage: Stage = "request"
    history: List[Dict[str, Any]] = []

    if verbose:
        print(f"🤖 run#{run_index} started: run_id={rid}")

    for step in range(1, max_steps + 1):
        if sleep_ms > 0:
            time.sleep(sleep_ms / 1000.0)

        resp = agent_step(
            base_url=base_url,
            run_id=rid,
            current_stage=stage,
            context=ctx,
            policy_text=policy_text,
            history=history,
        )

        # store slim history for Type2 decisions (keep just enough)
        history.append(
            {
                "current_stage": resp.get("current_stage"),
                "next_stage": resp.get("next_stage"),
                "reason": resp.get("reason"),
                "decision": resp.get("decision"),
                "llm_debug": resp.get("llm_debug"),
                "actions": resp.get("actions"),
            }
        )

        # optional JSONL output
        if out_jsonl is not None:
            out_row = {
                "run_index": run_index,
                "ts": time.time(),
                "resp": resp,
            }
            out_jsonl.parent.mkdir(parents=True, exist_ok=True)
            with out_jsonl.open("a", encoding="utf-8") as f:
                f.write(json.dumps(out_row, ensure_ascii=False) + "\n")

        next_stage = (resp.get("next_stage") or stage)
        dt = get_decision_type(resp)

        if verbose:
            print(f"  step={step:02d} {stage} -> {next_stage} decision={dt}")

        # STOP conditions
        if dt in ("ASK", "HOLD", "BLOCK"):
            return rid, stage, dt, step

        stage = str(next_stage)

        if stage == "done":
            return rid, stage, "DONE", step

    return rid, stage, "MAX_STEPS", max_steps


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20, help="number of runs")
    ap.add_argument("--base-url", type=str, default="http://127.0.0.1:8000", help="backend base url")
    ap.add_argument("--ctx", type=str, required=True, help="path to context.json")
    ap.add_argument("--policy", type=str, default="", help="policy_text string to send")
    ap.add_argument("--policy-file", type=str, default="", help="read policy_text from a file")
    ap.add_argument("--max-steps", type=int, default=80, help="max steps per run")
    ap.add_argument("--sleep-ms", type=int, default=0, help="sleep between steps (ms)")
    ap.add_argument("--out-jsonl", type=str, default="", help="write each step response to this JSONL file")
    ap.add_argument("--quiet", action="store_true", help="less logs")
    args = ap.parse_args()

    n = int(args.n)
    if n <= 0:
        raise ValueError("--n must be > 0")

    ctx_path = Path(args.ctx).expanduser()
    ctx = load_context(ctx_path)

    policy_text = args.policy or ""
    if args.policy_file:
        p = Path(args.policy_file).expanduser()
        if not p.exists():
            raise FileNotFoundError(f"policy file not found: {p}")
        policy_text = p.read_text(encoding="utf-8")

    out_jsonl = Path(args.out_jsonl).expanduser() if args.out_jsonl else None
    verbose = not bool(args.quiet)

    # summary counters
    counts: Dict[str, int] = {"DONE": 0, "ASK": 0, "HOLD": 0, "BLOCK": 0, "MAX_STEPS": 0}
    last: List[Tuple[int, str, str, str, int]] = []  # run_index, run_id, status, last_stage, steps

    print(f"base_url={args.base_url}")
    print(f"ctx={ctx_path}")
    print(f"policy_len={len(policy_text)}")
    if out_jsonl:
        print(f"out_jsonl={out_jsonl}")
    print(f"n={n}, max_steps={args.max_steps}, sleep_ms={args.sleep_ms}")
    print("-----")

    for i in range(1, n + 1):
        # IMPORTANT: reload ctx each run? (optional)
        # If you want always reload from disk, uncomment:
        # ctx = load_context(ctx_path)
        rid, last_stage, status, steps = run_one(
            base_url=args.base_url,
            ctx=ctx,
            policy_text=policy_text,
            max_steps=int(args.max_steps),
            sleep_ms=int(args.sleep_ms),
            verbose=verbose,
            out_jsonl=out_jsonl,
            run_index=i,
        )
        counts[status] = counts.get(status, 0) + 1
        last.append((i, rid, status, str(last_stage), steps))

        if verbose:
            print(f"✅ run#{i} finished: status={status} last_stage={last_stage} steps={steps}")
            print("-----")

    print("\n=== SUMMARY ===")
    for k in ("DONE", "ASK", "HOLD", "BLOCK", "MAX_STEPS"):
        print(f"{k:10s}: {counts.get(k, 0)}")

    print("\n=== LAST RUNS (up to 10) ===")
    for row in last[-10:]:
        i, rid, status, last_stage, steps = row
        print(f"run#{i:03d} status={status:9s} last_stage={last_stage:12s} steps={steps:3d} run_id={rid}")

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nInterrupted.")
        raise SystemExit(130)
