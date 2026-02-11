# backend/app/core/rules_engine.py
from __future__ import annotations

from typing import Any, Dict, Callable

from .audit_store import append_audit_event

# ✅ 내가 제안한 내용(호환성 shim)
# - 실제 RuleEngine 구현은 rule_engine.py(단수)에 두고,
# - orchestrator.py에서 app.core.rules_engine import RulesEngine 형태로 가져가도 깨지지 않게 함.
from .rule_engine import RuleEngine, RulesEngine  # RulesEngine = RuleEngine alias가 rule_engine.py에 있음


def run_tool(
    run_id: str,
    stage: str,
    tool_name: str,
    tool_fn: Callable[..., Any],
    args: Dict[str, Any],
) -> Any:
    """
    Tool 호출을 감사 로그에 남기는 공용 래퍼.
    - tool_fn(**args) 실행
    - TOOL_CALL 이벤트로 append_audit_event 기록
    """
    result = tool_fn(**args)

    append_audit_event(
        {
            "run_id": run_id,
            "stage": stage,
            "event_type": "TOOL_CALL",
            "tool": {"name": tool_name, "args": args},
            "tool_result": result,  # 필요 시 요약/마스킹
        }
    )
    return result


__all__ = ["RuleEngine", "RulesEngine", "run_tool"]
