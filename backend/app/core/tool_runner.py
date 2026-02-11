from typing import Any, Dict, Callable
from .audit_store import append_audit_event

def run_tool(run_id: str, stage: str, tool_name: str, tool_fn: Callable[..., Any], args: Dict[str, Any]) -> Any:
    result = tool_fn(**args)

    append_audit_event({
        "run_id": run_id,
        "stage": stage,
        "event_type": "TOOL_CALL",
        "tool": {"name": tool_name, "args": args},
        "tool_result": result,  # 필요 시 요약/마스킹
    })
    return result
