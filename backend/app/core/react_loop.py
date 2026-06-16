import json
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from openai import OpenAI

from app.core.react_tools import Tool

logger = logging.getLogger(__name__)

@dataclass
class TrajectoryStep:
    """Thought → Action → Observation 한 사이클"""
    thought:     str
    action:      str                    # 툴 이름 또는 "FINISH"
    action_args: Dict[str, Any]
    observation: Optional[str] = None  # 툴 실행 결과

@dataclass
class ReactResult:
    verdict:    str                     # PROCEED/HOLD/ASK/BLOCK/REJECT
    reason:     str
    trajectory: List[TrajectoryStep] = field(default_factory=list)
    used_tools: List[str]              = field(default_factory=list)


def run_react_loop(
    *,
    system_prompt: str,
    stage: str,
    ctx: Dict[str, Any],
    tools: List[Tool],
    policy_text: str,
    history: List[Dict[str, Any]],
    model: str,
    api_key: str,
    max_iterations: int = 5,
) -> ReactResult:
    """
    Thought → Action → Observation 루프를 실행합니다.
    LLM이 action="FINISH"를 반환하거나 max_iterations에 도달하면 종료.
    """
    client = OpenAI(api_key=api_key)

    # ── 툴 설명을 시스템 프롬프트에 주입 ──────────────────────────────
    tools_desc = "\n".join([
        f"- {t.name}: {t.description} / 파라미터: {t.parameters}"
        for t in tools
    ])
    tool_names = [t.name for t in tools] + ["FINISH"]

    full_system = f"""{system_prompt}

## 사용 가능한 툴
{tools_desc}

## 응답 형식 (반드시 JSON만 출력)
{{
  "thought":     "현재 상황 분석 및 다음 행동 근거",
  "action":      "{' | '.join(tool_names)}",
  "action_args": {{"파라미터명": "값"}},
  "verdict":     "PROCEED | HOLD | ASK | BLOCK | REJECT (action=FINISH일 때만)",
  "reason":      "최종 판정 근거 (action=FINISH일 때만)"
}}
"""

    # ── 대화 히스토리 초기화 ──────────────────────────────────────────
    messages = [
        {"role": "system", "content": full_system},
        {"role": "user",   "content": json.dumps({
            "stage":       stage,
            "context":     ctx,
            "policy_text": policy_text,
            "history":     history,
            "instruction": "위 context를 분석하고 필요한 툴을 사용해 판정하세요."
        }, ensure_ascii=False)},
    ]

    trajectory: List[TrajectoryStep] = []
    used_tools: List[str] = []

    for i in range(max_iterations):
        # ── LLM 호출 ─────────────────────────────────────────────────
        try:
            resp = client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=0,
            )
            data = json.loads(resp.choices[0].message.content or "{}")
        except Exception as e:
            logger.error("ReAct LLM 호출 실패 iteration=%d: %s", i, e)
            return ReactResult(
                verdict="HOLD",
                reason=f"LLM 호출 오류: {e}",
                trajectory=trajectory,
            )

        thought      = str(data.get("thought", "")).strip()
        action       = str(data.get("action",  "")).strip()
        action_args  = data.get("action_args", {}) or {}

        step = TrajectoryStep(
            thought=thought,
            action=action,
            action_args=action_args,
        )

        # ── FINISH: 루프 종료 ─────────────────────────────────────────
        if action == "FINISH":
            verdict = str(data.get("verdict", "HOLD")).upper()
            reason  = str(data.get("reason",  "")).strip()
            if verdict not in ("PROCEED", "HOLD", "ASK", "BLOCK", "REJECT"):
                verdict = "HOLD"
            step.observation = f"FINISH: verdict={verdict}"
            trajectory.append(step)
            return ReactResult(
                verdict=verdict,
                reason=reason,
                trajectory=trajectory,
                used_tools=used_tools,
            )

        # ── 툴 실행 ───────────────────────────────────────────────────
        tool = next((t for t in tools if t.name == action), None)
        if tool is None:
            observation = f"[오류] 알 수 없는 툴: {action}"
        else:
            try:
                # ctx를 항상 마지막 인자로 전달
                result = tool.fn(**action_args, ctx=ctx)
                observation = json.dumps(result, ensure_ascii=False)
                used_tools.append(action)
            except Exception as e:
                observation = f"[툴 실행 오류] {action}: {e}"

        step.observation = observation
        trajectory.append(step)

        # ── 툴 결과를 다음 루프에 전달 (Observation) ──────────────────
        messages.append({
            "role": "assistant",
            "content": json.dumps({
                "thought": thought,
                "action":  action,
                "action_args": action_args,
            }, ensure_ascii=False),
        })
        messages.append({
            "role": "user",
            "content": f"Observation: {observation}\n\n다음 행동을 결정하세요.",
        })

    # ── max_iterations 초과 ───────────────────────────────────────────
    logger.warning("ReAct 최대 반복 횟수 초과 stage=%s", stage)
    return ReactResult(
        verdict="HOLD",
        reason=f"최대 반복 횟수({max_iterations}) 초과 — 판정 불가",
        trajectory=trajectory,
        used_tools=used_tools,
    )