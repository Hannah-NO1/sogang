from dataclasses import dataclass
from typing import Any, Callable, Dict, List

@dataclass
class Tool:
    name: str
    description: str        # LLM이 언제 이 툴을 쓸지 판단하는 근거
    parameters: Dict        # LLM에게 보여줄 파라미터 스키마
    fn: Callable[..., Any]  # 실제 실행 함수

# ── 에이전트별 툴 레지스트리 ──────────────────────────────────────
AGENT_TOOLS: Dict[str, List[Tool]] = {
    "requestor": [
        Tool(
            name="validate_fields",
            description="필수 필드(purpose, spec, budget, due_date)가 모두 입력됐는지 검증",
            parameters={"fields": "List[str]"},
            fn=lambda fields, ctx: {
                "missing": [f for f in fields if not ctx.get(f)]
            }
        ),
        Tool(
            name="check_catalog",
            description="item_id가 구매 금지/규제 품목인지 확인",
            parameters={"item_id": "str"},
            fn=lambda item_id, ctx: {
                "blocked": item_id in ["GIFT_CARD", "CRYPTO", "CASH_EQUIVALENT"],
                "regulated": item_id.startswith("P28-")
            }
        ),
        Tool(
            name="search_policy",
            description="stage와 관련된 정책 규정 검색",
            parameters={"query": "str"},
            fn=lambda query, ctx: {"policy": f"{query}에 대한 정책 검색 결과"}
        ),
    ],
    "approval": [
        Tool(
            name="get_approval_chain",
            description="현재 결재 라인 전체 조회",
            parameters={},
            fn=lambda ctx: {"chain": ctx.get("approval_chain", [])}
        ),
        Tool(
            name="check_authority",
            description="예산 규모에 맞는 승인 권한자 검증",
            parameters={"budget": "float"},
            fn=lambda budget, ctx: {
                "required_level": "임원" if budget > 10000000 else "팀장",
                "current_approver": ctx.get("approval_id")
            }
        ),
    ],
    "buyer": [
        Tool(
            name="get_vendor_master",
            description="vendor_id로 공급업체 마스터 정보 조회",
            parameters={"vendor_id": "str"},
            fn=lambda vendor_id, ctx: ctx.get("vendor_master", {})
        ),
        Tool(
            name="validate_contract",
            description="계약서 필수 조건(delivery_date, penalty 등) 검증",
            parameters={"contract": "dict"},
            fn=lambda contract, ctx: {
                "missing_clauses": [
                    k for k in ["delivery_date", "lead_time_days", "penalty"]
                    if not contract.get(k)
                ]
            }
        ),
    ],
    "payable": [
        Tool(
            name="match_documents",
            description="PO·GR·Invoice 3-way match 실행",
            parameters={"po": "dict", "gr": "dict", "invoice": "dict"},
            fn=lambda po, gr, invoice, ctx: {
                "matched": bool(po and gr and invoice),
                "discrepancies": []
            }
        ),
        Tool(
            name="check_duplicate_payment",
            description="동일 vendor+invoice_no 중복 지급 이력 확인",
            parameters={"vendor_id": "str", "invoice_no": "str"},
            fn=lambda vendor_id, invoice_no, ctx: {
                "duplicate_found": False,
                "history": []
            }
        ),
        Tool(
            name="check_fraud",
            description="계좌 불일치, 금액 이상 등 사기 패턴 탐지",
            parameters={"vendor_master": "dict", "invoice_account": "str"},
            fn=lambda vendor_master, invoice_account, ctx: {
                "fraud_suspected": vendor_master.get(
                    "registered_account") != invoice_account,
                "reason": "계좌 불일치" if vendor_master.get(
                    "registered_account") != invoice_account else None
            }
        ),
    ],
    "auditor": [
        Tool(
            name="get_audit_trail",
            description="run_id에 해당하는 전체 감사 이력 조회",
            parameters={"run_id": "str"},
            fn=lambda run_id, ctx: {"audit_log": ctx.get("audit_log", [])}
        ),
        Tool(
            name="flag_violation",
            description="위반 사항을 감사 로그에 플래그 처리",
            parameters={"violation_type": "str", "detail": "str"},
            fn=lambda violation_type, detail, ctx: {
                "flagged": True,
                "type": violation_type,
                "detail": detail
            }
        ),
    ],
}