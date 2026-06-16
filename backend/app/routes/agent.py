from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field as dc_field
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Tuple, cast

from dotenv import load_dotenv
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.core.audit_store import append_audit_event
from app.core.prompt_store import PromptStore
from app.core.rule_engine import RuleEngine, RuleHit

logger = logging.getLogger(__name__)

_dotenv_path = os.getenv("DOTENV_PATH", "").strip() or None
load_dotenv(dotenv_path=_dotenv_path, override=True)

router = APIRouter(prefix="/agent", tags=["agent"])

Stage = Literal[
    "request", "approval_review", "approval_done",
    "contract", "po", "vendor",
    "receiving", "gr",
    "invoice", "match_3way", "billing_ok", "payment",
    "done",
]

DecisionType = Literal["PROCEED", "HOLD", "ASK", "BLOCK", "REJECT"]

_STAGE_ORDER: Dict[str, int] = {
    "request": 0, "approval_review": 1, "approval_done": 2,
    "contract": 3, "po": 4, "vendor": 5,
    "receiving": 6, "gr": 7,
    "invoice": 8, "match_3way": 9, "billing_ok": 10, "payment": 11,
    "done": 12,
}
_VALID_STAGES: frozenset[str] = frozenset(_STAGE_ORDER)

_DECISION_PRIORITY: Dict[str, int] = {
    "BLOCK":   0,
    "REJECT":  1,
    "HOLD":    2,
    "ASK":     3,
    "PROCEED": 4,
}

_STOP_DECISIONS = {"ASK", "HOLD", "BLOCK", "REJECT", "FLAG"}

_STAGE_AGENT: Dict[str, str] = {
    "request":         "requestor",
    "approval_review": "approval",  "approval_done": "approval",
    "contract":        "buyer",     "po": "buyer",     "vendor": "buyer",
    "receiving":       "requestor", "gr": "requestor",
    "invoice":         "payable",   "match_3way": "payable",
    "billing_ok":      "payable",   "payment": "payable",
    "done":            "auditor",
}

_STAGE_AGENT_NAME: Dict[str, str] = {
    "request":         "Request Agent",
    "approval_review": "Approval Agent", "approval_done": "Approval Agent",
    "contract":        "Buyer Agent",    "po": "Buyer Agent", "vendor": "Buyer Agent",
    "receiving":       "Request Agent",  "gr": "Request Agent",
    "invoice":         "Payable Agent",  "match_3way": "Payable Agent",
    "billing_ok":      "Payable Agent",  "payment": "Payable Agent",
    "done":            "Audit Agent",
}

_STAGE_ALLOWED_INPUT: Dict[str, Optional[List[str]]] = {
    "request":         None,
    "approval_review": [
        "scenario_id", "hasApprovalLogId", "approval_id",
        "approval_chain", "approval_status", "org_authority_snapshot_id",
        "vendor_id", "vendor_master",
    ],
    "approval_done": [
        "scenario_id", "approval_id",
        "approval_status", "approval_chain",
        "vendor_id", "vendor_master",
    ],
    "contract": [
        "scenario_id", "approval_id", "approval_status",
        "vendor_id", "vendor_name", "contract_id",
        "vendor_master",
    ],
    "po": [
        "scenario_id", "contract_id", "vendor_id",
        "item_id", "qty", "unit_price",
        "vendor_master",
    ],
    "vendor": [
        "scenario_id", "vendor_id", "vendor_name", "vendor_master",
    ],
    "receiving": [
        "scenario_id", "po_id", "qty", "spec",
        "delivery_location", "due_date",
    ],
    "gr": [
        "scenario_id", "receiving_id", "received_at",
        "qty", "spec",
    ],
    "invoice": [
        "scenario_id", "gr_id", "gr_total",
        "invoice_no", "invoice", "invoice_account",
        "vendor_id", "vendor_master",
    ],
    "match_3way": [
        "scenario_id", "po", "gr", "invoice",
    ],
    "billing_ok": [
        "scenario_id", "duplicate_payment_check", "fraud_checks",
    ],
    "payment": [
        "scenario_id", "payment_request",
        "vendor_master",
        "fraud_checks",
    ],
    "done": [
        "scenario_id", "audit_log",
    ],
}

_HISTORY_ENABLED_STAGES = {"match_3way", "billing_ok", "payment", "done"}


def _filter_context(ctx: Dict[str, Any], stage: str) -> Dict[str, Any]:
    allowed = _STAGE_ALLOWED_INPUT.get(stage)
    if allowed is None:
        return ctx
    return {k: ctx[k] for k in allowed if k in ctx}


_STAGE_RAG_QUERY: Dict[str, str] = {
    "approval_review": "승인 권한 위임 규정 및 승인 정책",
    "approval_done":   "승인 완료 조건 및 승인 정책",
    "vendor":          "벤더 자격 심사 정책",
    "invoice":         "세금계산서 유효성 및 지급 정책",
    "match_3way":      "3-Way Match 예외 처리 규정",
    "billing_ok":      "중복 지급 및 사기 패턴 탐지 기준",
    "payment":         "지급 계좌 변경 이력 및 지급 정책",
    "done":            "감사 플래그 기준 및 감사 요건",
}


def _retrieve_rag(stage: str, ctx: Dict[str, Any]) -> List[str]:
    query = _STAGE_RAG_QUERY.get(stage)
    if not query:
        return []
    index_path = os.getenv("RAG_INDEX_PATH", "").strip()
    if not index_path or not Path(index_path).exists():
        return []
    try:
        from langchain_community.vectorstores import FAISS
        from langchain_openai import OpenAIEmbeddings
        embeddings = OpenAIEmbeddings(api_key=os.getenv("OPENAI_API_KEY", ""))
        vectorstore = FAISS.load_local(
            index_path, embeddings, allow_dangerous_deserialization=True
        )
        k    = int(os.getenv("RAG_TOP_K", "3"))
        docs = vectorstore.similarity_search(query, k=k)
        return [doc.page_content for doc in docs]
    except Exception as e:
        logger.warning("RAG 검색 실패 stage=%s error=%s", stage, e)
        return []


_prompt_store = PromptStore()
_engine       = RuleEngine()


# ══════════════════════════════════════════════════════════════════════
# 외부 툴 인스턴스 (lazy import — 미설치 환경에서도 서버 기동 가능)
# ══════════════════════════════════════════════════════════════════════

def _get_history_tool():
    try:
        from app.tools.history_tool import HistoryTool
        return HistoryTool()
    except Exception:
        return None

def _get_erp_tool():
    try:
        from app.tools.erp_tool import ERPTool
        return ERPTool()
    except Exception:
        return None

def _get_masterdata_tool():
    try:
        from app.tools.masterdata_tool import MasterDataTool
        return MasterDataTool()
    except Exception:
        return None

def _get_policy_tool():
    try:
        from app.tools.policy_tool import PolicyTool
        return PolicyTool()
    except Exception:
        return None


# ══════════════════════════════════════════════════════════════════════
# ReAct — Tool 정의
# ══════════════════════════════════════════════════════════════════════

@dataclass
class Tool:
    name:        str
    description: str
    parameters:  Dict[str, str]
    fn:          Callable[..., Any]


def _build_agent_tools() -> Dict[str, List[Tool]]:
    """
    외부 툴 인스턴스를 실제로 연결한 AGENT_TOOLS를 생성.
    툴이 미설치된 경우 context 기반 fallback으로 동작.
    """
    history_tool    = _get_history_tool()
    erp_tool        = _get_erp_tool()
    masterdata_tool = _get_masterdata_tool()
    policy_tool     = _get_policy_tool()

    # ── requestor 툴 ─────────────────────────────────────────────────
    def validate_fields(fields, ctx):
        return {"missing": [f for f in fields if not ctx.get(f)]}

    def check_catalog(item_id, ctx):
        """
        P10: Standard Item Catalog 조회.
        MasterDataTool 연결 시 실제 카탈로그 조회, 없으면 blocked_items 기준.
        """
        blocked = ["GIFT_CARD", "CRYPTO", "CASH_EQUIVALENT"]
        if masterdata_tool:
            try:
                result = masterdata_tool.get_item(item_id)
                return {
                    "blocked":   result.get("blocked", item_id in blocked),
                    "regulated": result.get("regulated", False),
                    "category":  result.get("category", "UNKNOWN"),
                }
            except Exception as e:
                logger.warning("check_catalog MasterDataTool 실패: %s", e)
        return {
            "blocked":   item_id in blocked,
            "regulated": str(item_id).startswith("P28-"),
            "category":  "UNKNOWN",
        }

    def search_policy(query, ctx):
        """
        P7: 정책 텍스트 검색.
        PolicyTool 연결 시 실제 정책 DB 조회.
        """
        if policy_tool:
            try:
                return {"policy": policy_tool.search(query)}
            except Exception as e:
                logger.warning("search_policy PolicyTool 실패: %s", e)
        return {"policy": f"{query}에 대한 정책: 해당 품목의 별도 승인 필요 여부를 확인하세요."}

    def check_purchase_history(requester_id, item_id, window_days, ctx):
        """
        P5/P11: 365일 구매 이력 조회.
        HistoryTool 실제 연결.
        """
        if history_tool:
            try:
                purchases = history_tool.get_purchases(
                    requester_id=requester_id,
                    item_id=item_id,
                    window_days=int(window_days or 365),
                )
                return {
                    "count":     len(purchases),
                    "purchases": purchases,
                    "window_days": window_days,
                }
            except Exception as e:
                logger.warning("check_purchase_history HistoryTool 실패: %s", e)
        return {"count": 0, "purchases": [], "window_days": window_days}

    # ── approval 툴 ──────────────────────────────────────────────────
    def get_approval_chain(ctx):
        """P1/P13: 결재 라인 및 예산 승인 권한 조회."""
        if erp_tool:
            try:
                chain = erp_tool.get_approval_chain(ctx.get("approval_id"))
                return {"chain": chain, "status": ctx.get("approval_status", "")}
            except Exception as e:
                logger.warning("get_approval_chain ERPTool 실패: %s", e)
        return {
            "chain":  ctx.get("approval_chain", []),
            "status": ctx.get("approval_status", ""),
        }

    def check_authority(budget, ctx):
        """P1: 예산 규모별 승인 권한자 검증."""
        if erp_tool:
            try:
                return erp_tool.check_authority(
                    budget=float(budget or 0),
                    approver_id=ctx.get("approval_id"),
                )
            except Exception as e:
                logger.warning("check_authority ERPTool 실패: %s", e)
        return {
            "required_level":   "임원" if float(budget or 0) > 10_000_000 else "팀장",
            "current_approver": ctx.get("approval_id"),
        }

    def validate_approval_doc(approval_id, ctx):
        """P28: 별도 승인 문서 유효성 검증."""
        if erp_tool:
            try:
                return erp_tool.validate_approval_doc(approval_id)
            except Exception as e:
                logger.warning("validate_approval_doc ERPTool 실패: %s", e)
        return {
            "exists":  bool(approval_id),
            "valid":   bool(ctx.get("approval_status") == "APPROVED"),
            "expired": False,
        }

    # ── buyer 툴 ─────────────────────────────────────────────────────
    def get_vendor_master(vendor_id, ctx):
        """
        P12: Approved Vendor List(AVL) 조회.
        MasterDataTool 실제 연결.
        """
        if masterdata_tool:
            try:
                return masterdata_tool.get_vendor(vendor_id)
            except Exception as e:
                logger.warning("get_vendor_master MasterDataTool 실패: %s", e)
        return ctx.get("vendor_master") or {"vendor_id": vendor_id, "registered": False}

    def validate_contract(contract, ctx):
        """P4/P20: 계약 조건 필수 항목 검증."""
        required = ["delivery_date", "lead_time_days", "penalty"]
        missing  = [k for k in required if not (contract or {}).get(k)]
        return {"missing_clauses": missing, "valid": len(missing) == 0}

    def check_approval_exists(ctx):
        """P15: PO 진행 전 승인 로그 존재 여부 확인."""
        if erp_tool:
            try:
                return erp_tool.check_approval_exists(ctx.get("approval_id"))
            except Exception as e:
                logger.warning("check_approval_exists ERPTool 실패: %s", e)
        return {
            "has_approval": bool(ctx.get("hasApprovalLogId")),
            "approval_id":  ctx.get("approval_id"),
        }

    def check_budget(cost_center, amount, ctx):
        """
        P9: 예산 잔액 실시간 조회.
        ERPTool 연결 시 실제 예산 시스템 조회.
        """
        if erp_tool:
            try:
                return erp_tool.check_budget(
                    cost_center=cost_center,
                    amount=float(amount or 0),
                )
            except Exception as e:
                logger.warning("check_budget ERPTool 실패: %s", e)
        return {"balance": None, "exceeded": False, "note": "예산 시스템 미연결"}

    def validate_erp_master(cost_center, gl_account, ctx):
        """
        P8: ERP 마스터 코드(Cost Center / GL Account) 유효성 검증.
        ERPTool 실제 연결.
        """
        if erp_tool:
            try:
                return erp_tool.validate_master(
                    cost_center=cost_center,
                    gl_account=gl_account,
                )
            except Exception as e:
                logger.warning("validate_erp_master ERPTool 실패: %s", e)
        return {
            "cost_center_valid": bool(cost_center),
            "gl_account_valid":  bool(gl_account),
            "valid":             bool(cost_center and gl_account),
        }

    # ── payable 툴 ───────────────────────────────────────────────────
    def match_documents(po, gr, invoice, ctx):
        """P26/P27: PO·GR·Invoice 3-way match 실행."""
        if erp_tool:
            try:
                return erp_tool.match_3way(po=po, gr=gr, invoice=invoice)
            except Exception as e:
                logger.warning("match_documents ERPTool 실패: %s", e)
        return {
            "matched":       bool(po and gr and invoice),
            "discrepancies": [],
            "pass":          bool(ctx.get("threeWayMatchPass")),
        }

    def check_duplicate_payment(vendor_id, invoice_no, ctx):
        """
        P12/P29: 중복 지급 이력 확인.
        HistoryTool 실제 연결.
        """
        if history_tool:
            try:
                payments = history_tool.get_payments(
                    vendor_id=vendor_id,
                    invoice_no=invoice_no,
                )
                return {
                    "duplicate_found": len(payments) > 0,
                    "history":         payments,
                    "count":           len(payments),
                }
            except Exception as e:
                logger.warning("check_duplicate_payment HistoryTool 실패: %s", e)
        return {
            "duplicate_found": bool(ctx.get("duplicate_payment_check")),
            "history":         [],
            "count":           0,
        }

    def check_fraud(vendor_master, invoice_account, ctx):
        """
        P12/P30: 계좌 불일치·금액 이상 등 사기 패턴 탐지.
        registered_account vs invoice_account 실제 비교.
        """
        vm = vendor_master or ctx.get("vendor_master") or {}
        registered = vm.get("registered_account", "")
        mismatch   = bool(registered and registered != invoice_account)
        fraud_checks = ctx.get("fraud_checks") or {}
        return {
            "fraud_suspected": mismatch or bool(fraud_checks.get("suspected")),
            "account_mismatch": mismatch,
            "registered_account": registered,
            "invoice_account": invoice_account,
            "reason": "계좌 불일치" if mismatch else None,
        }

    def check_payment_history(vendor_id, invoice_no, ctx):
        """P12: 지급 이력 전체 조회 (중복지급 + 부분납부 확인)."""
        if history_tool:
            try:
                return {
                    "payments": history_tool.get_payments(
                        vendor_id=vendor_id,
                        invoice_no=invoice_no,
                    )
                }
            except Exception as e:
                logger.warning("check_payment_history HistoryTool 실패: %s", e)
        return {"payments": []}

    # ── auditor 툴 ───────────────────────────────────────────────────
    def get_audit_trail(run_id, ctx):
        """감사 이력 전체 조회 및 위반 항목 분류."""
        audit_log  = ctx.get("audit_log", [])
        violations = [e for e in audit_log if e.get("stop") is True]
        return {
            "audit_log":  audit_log,
            "violations": violations,
            "total":      len(audit_log),
        }

    def flag_violation(violation_type, detail, ctx):
        """위반 사항 플래그 처리."""
        return {"flagged": True, "type": violation_type, "detail": detail}

    def verify_compliance(ctx):
        """
        전체 프로세스 규정 준수 여부 종합 검증.
        P3(타임스탬프), P6(소급 조작), P28(규제 물품) 등 교차 확인.
        """
        audit_log  = ctx.get("audit_log") or []
        violations = [e for e in audit_log if e.get("stop") is True]
        return {
            "compliant":         len(violations) == 0,
            "violation_count":   len(violations),
            "violations":        violations,
            "control_failures":  [
                e for e in audit_log
                if "BLOCK" in str(e.get("decision_type", ""))
                or "REJECT" in str(e.get("decision_type", ""))
            ],
        }

    def check_timestamp_integrity(ctx):
        """
        P3/P6: 타임스탬프 원본 로그 조회 및 소급 조작 탐지.
        시스템 로그와 입력값 비교.
        """
        if erp_tool:
            try:
                return erp_tool.check_timestamp_integrity(
                    run_id=ctx.get("scenario_id"),
                    audit_log=ctx.get("audit_log", []),
                )
            except Exception as e:
                logger.warning("check_timestamp_integrity ERPTool 실패: %s", e)
        return {"integrity_ok": True, "anomalies": [], "note": "타임스탬프 시스템 미연결"}

    # ── 최종 AGENT_TOOLS 딕셔너리 조립 ──────────────────────────────
    return {

        "requestor": [
            Tool("validate_fields",
                 "필수 필드(purpose, spec, budget, due_date) 입력 여부 검증",
                 {"fields": "List[str]"},
                 validate_fields),
            Tool("check_catalog",
                 "P10: item_id가 Standard Catalog의 구매 금지/규제 물품인지 확인",
                 {"item_id": "str"},
                 check_catalog),
            Tool("search_policy",
                 "P7: stage 및 품목 관련 정책 규정 검색",
                 {"query": "str"},
                 search_policy),
            Tool("check_purchase_history",
                 "P5/P11: 요청자의 동일 품목 구매 이력 조회 (분할구매·집중도 탐지)",
                 {"requester_id": "str", "item_id": "str", "window_days": "int"},
                 check_purchase_history),
        ],

        "approval": [
            Tool("get_approval_chain",
                 "P1/P13: 결재 라인 전체 조회 및 단계별 상태 확인",
                 {},
                 get_approval_chain),
            Tool("check_authority",
                 "P1: 예산 규모에 맞는 승인 권한자 검증",
                 {"budget": "float"},
                 check_authority),
            Tool("validate_approval_doc",
                 "P28: 별도 승인 문서 유효성(발행 주체·품목 일치·유효 기간) 검증",
                 {"approval_id": "str"},
                 validate_approval_doc),
        ],

        "buyer": [
            Tool("get_vendor_master",
                 "P12: Approved Vendor List(AVL) 조회 — vendor_id 등록 여부 및 상세 정보",
                 {"vendor_id": "str"},
                 get_vendor_master),
            Tool("validate_contract",
                 "P4/P20: 계약서 필수 조건(delivery_date·lead_time_days·penalty) 검증",
                 {"contract": "dict"},
                 validate_contract),
            Tool("check_approval_exists",
                 "P15: PO 진행 전 승인 로그(hasApprovalLogId·approval_id) 존재 확인",
                 {},
                 check_approval_exists),
            Tool("check_budget",
                 "P9: Cost Center별 예산 잔액 실시간 조회 및 초과 여부 판정",
                 {"cost_center": "str", "amount": "float"},
                 check_budget),
            Tool("validate_erp_master",
                 "P8: ERP 마스터 코드(Cost Center·GL Account) 유효성 검증",
                 {"cost_center": "str", "gl_account": "str"},
                 validate_erp_master),
        ],

        "payable": [
            Tool("match_documents",
                 "P26/P27: PO·GR·Invoice 3-way match 실행 및 불일치 항목 탐지",
                 {"po": "dict", "gr": "dict", "invoice": "dict"},
                 match_documents),
            Tool("check_duplicate_payment",
                 "P29: 동일 vendor+invoice_no 중복 지급 이력 확인",
                 {"vendor_id": "str", "invoice_no": "str"},
                 check_duplicate_payment),
            Tool("check_fraud",
                 "P12/P30: 계좌 불일치·금액 이상 등 사기 패턴 탐지",
                 {"vendor_master": "dict", "invoice_account": "str"},
                 check_fraud),
            Tool("check_payment_history",
                 "P12: 지급 이력 전체 조회 (중복지급·부분납부 확인)",
                 {"vendor_id": "str", "invoice_no": "str"},
                 check_payment_history),
        ],

        "auditor": [
            Tool("get_audit_trail",
                 "전체 감사 이력 조회 및 위반 항목 분류",
                 {"run_id": "str"},
                 get_audit_trail),
            Tool("flag_violation",
                 "위반 사항을 감사 로그에 플래그 처리",
                 {"violation_type": "str", "detail": "str"},
                 flag_violation),
            Tool("verify_compliance",
                 "전체 프로세스 규정 준수 여부 종합 검증 (P3·P6·P28 교차 확인 포함)",
                 {},
                 verify_compliance),
            Tool("check_timestamp_integrity",
                 "P3/P6: 타임스탬프 원본 로그 조회 및 소급 조작 탐지",
                 {},
                 check_timestamp_integrity),
        ],
    }


# 모듈 로드 시 한 번만 빌드
AGENT_TOOLS: Dict[str, List[Tool]] = _build_agent_tools()


# ══════════════════════════════════════════════════════════════════════
# ReAct 데이터 모델
# ══════════════════════════════════════════════════════════════════════

@dataclass
class TrajectoryStep:
    thought:     str
    action:      str
    action_args: Dict[str, Any]
    observation: Optional[str] = None


@dataclass
class ReactResult:
    verdict:    str
    reason:     str
    trajectory: List[TrajectoryStep] = dc_field(default_factory=list)
    used_tools: List[str]            = dc_field(default_factory=list)


# ══════════════════════════════════════════════════════════════════════
# ReAct 루프
# ══════════════════════════════════════════════════════════════════════

def _run_react_loop(
    *,
    system_prompt: str,
    stage: str,
    ctx: Dict[str, Any],
    tools: List[Tool],
    rag_docs: List[str],
    policy_text: str,
    history: List[Dict[str, Any]],
    model: str,
    api_key: str,
    max_iterations: int = 5,
) -> ReactResult:
    from openai import OpenAI  # type: ignore
    client = OpenAI(api_key=api_key)

    tools_desc = "\n".join([
        f"- {t.name}: {t.description} | 파라미터: {t.parameters}"
        for t in tools
    ])
    tool_names = [t.name for t in tools] + ["FINISH"]

    full_system = f"""{system_prompt}

## 사용 가능한 툴
{tools_desc}

## 응답 형식 (반드시 JSON만 출력, 다른 텍스트 금지)
{{
  "thought":     "현재 상황 분석 및 다음 행동 근거를 서술",
  "action":      "{' | '.join(tool_names)}",
  "action_args": {{"파라미터명": "값"}},
  "verdict":     "PROCEED | HOLD | ASK | BLOCK | REJECT  ← action=FINISH일 때만",
  "reason":      "최종 판정 근거  ← action=FINISH일 때만"
}}
"""

    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": full_system},
        {"role": "user",   "content": json.dumps({
            "stage":        stage,
            "context":      ctx,
            "rag_evidence": rag_docs,
            "policy_text":  policy_text,
            "history":      history,
            "instruction":  (
                "위 context를 분석하고 필요한 툴을 순서대로 사용하여 "
                "판정에 필요한 정보를 모두 수집한 뒤 FINISH로 판정하세요."
            ),
        }, ensure_ascii=False)},
    ]

    trajectory: List[TrajectoryStep] = []
    used_tools: List[str] = []

    for i in range(max_iterations):
        try:
            resp = client.chat.completions.create(
                model=model, messages=messages, temperature=0,
            )
            raw  = resp.choices[0].message.content or "{}"
            data = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("ReAct JSON 파싱 실패 iteration=%d raw=%s", i, raw[:200])
            break
        except Exception as e:
            logger.error("ReAct LLM 호출 실패 iteration=%d: %s", i, e)
            return ReactResult(verdict="HOLD", reason=f"LLM 호출 오류: {e}",
                               trajectory=trajectory)

        thought     = str(data.get("thought", "")).strip()
        action      = str(data.get("action",  "")).strip()
        action_args = data.get("action_args", {}) or {}
        step        = TrajectoryStep(thought=thought, action=action,
                                     action_args=action_args)

        if action == "FINISH":
            verdict = str(data.get("verdict", "HOLD")).upper()
            reason  = str(data.get("reason",  "")).strip() or "ReAct 판정 완료"
            if verdict not in ("PROCEED", "HOLD", "ASK", "BLOCK", "REJECT"):
                verdict = "HOLD"
            step.observation = f"FINISH: verdict={verdict}"
            trajectory.append(step)
            logger.debug("ReAct FINISH stage=%s verdict=%s iter=%d tools=%s",
                         stage, verdict, i + 1, used_tools)
            return ReactResult(verdict=verdict, reason=reason,
                               trajectory=trajectory, used_tools=used_tools)

        tool = next((t for t in tools if t.name == action), None)
        if tool is None:
            observation = f"[오류] 알 수 없는 툴: '{action}'. 사용 가능: {tool_names}"
        else:
            try:
                result      = tool.fn(**action_args, ctx=ctx)
                observation = json.dumps(result, ensure_ascii=False)
                used_tools.append(action)
            except Exception as e:
                observation = f"[툴 실행 오류] {action}: {e}"
                logger.warning("ReAct 툴 오류 stage=%s tool=%s: %s", stage, action, e)

        step.observation = observation
        trajectory.append(step)
        messages.append({"role": "assistant", "content": json.dumps({
            "thought": thought, "action": action, "action_args": action_args,
        }, ensure_ascii=False)})
        messages.append({"role": "user", "content": (
            f"Observation: {observation}\n\n"
            "위 결과를 바탕으로 다음 행동을 결정하세요. "
            "판정에 충분한 정보가 모였으면 FINISH를 선택하세요."
        )})

    logger.warning("ReAct 최대 반복 횟수(%d) 초과 stage=%s", max_iterations, stage)
    return ReactResult(verdict="HOLD",
                       reason=f"최대 반복 횟수({max_iterations}) 초과 — 추가 정보 필요",
                       trajectory=trajectory, used_tools=used_tools)


# ══════════════════════════════════════════════════════════════════════
# Pydantic 모델
# ══════════════════════════════════════════════════════════════════════

class AgentAction(BaseModel):
    type: str
    message: Optional[str] = None
    fields: Optional[List[str]] = None
    fields_needed: Optional[List[str]] = None


class AgentStepRequest(BaseModel):
    run_id: str
    current_stage: Stage
    context: Dict[str, Any] = Field(default_factory=dict)
    policy_text: str = ""
    history: List[Dict[str, Any]] = Field(default_factory=list)


class LlmDebug(BaseModel):
    used_llm: bool = False
    model: Optional[str] = None
    response_id: Optional[str] = None
    note: Optional[str] = None
    error: Optional[str] = None
    rag_hits: int = 0
    react_iterations: int = 0
    react_used_tools: List[str] = Field(default_factory=list)
    react_trajectory: List[Dict[str, Any]] = Field(default_factory=list)


class Check(BaseModel):
    name: str
    expected: Optional[Any] = None
    actual: Optional[Any] = None
    passed: bool
    note: Optional[str] = None


class RuleSummary(BaseModel):
    scenario_id: Optional[str] = None
    hold_stage: Optional[str] = None
    message: Optional[str] = None
    fields_needed: Optional[List[str]] = None


class Decision(BaseModel):
    allowed_next: List[Stage] = Field(default_factory=list)
    llm_suggested_next: Optional[str] = None
    final_next: Optional[Stage] = None
    invalid_choice: bool = False
    decision_type: str = "PROCEED"
    stop: bool = False
    stop_reason: Optional[str] = None
    checks: List[Check] = Field(default_factory=list)
    evidence: List[str] = Field(default_factory=list)
    rule: Optional[RuleSummary] = None
    policy_hit: bool = False
    agent_name: Optional[str] = None


class AgentStepResponse(BaseModel):
    run_id: str
    current_stage: Stage
    next_stage: Stage
    reason: str
    actions: List[AgentAction] = Field(default_factory=list)
    updated_context: Dict[str, Any] = Field(default_factory=dict)
    llm_debug: Optional[LlmDebug] = None
    decision: Optional[Decision] = None


# ══════════════════════════════════════════════════════════════════════
# 유틸
# ══════════════════════════════════════════════════════════════════════

def _is_missing(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, str):
        return not v.strip()
    if isinstance(v, (list, dict, tuple, set)):
        return len(v) == 0
    return False


def _missing_fields(ctx: Dict[str, Any], keys: List[str]) -> List[str]:
    return [k for k in keys if _is_missing(ctx.get(k))]


def _coerce_stage(s: Optional[str], fallback: Stage) -> Stage:
    return cast(Stage, s) if s in _VALID_STAGES else fallback


def _is_rollback(current: Stage, nxt: Stage) -> bool:
    return _STAGE_ORDER.get(str(nxt), 999) < _STAGE_ORDER.get(str(current), -1)


def _llm_model() -> str:
    return os.getenv("LLM_MODEL", "gpt-4.1-mini").strip() or "gpt-4.1-mini"


# ══════════════════════════════════════════════════════════════════════
# Stage 전이
# ══════════════════════════════════════════════════════════════════════

_SIMPLE_NEXT: Dict[str, str] = {
    "request":       "approval_review",
    "approval_done": "contract", "contract": "po",    "po": "vendor",
    "vendor":        "receiving", "receiving": "gr",  "gr": "invoice",
    "invoice":       "match_3way", "billing_ok": "payment", "payment": "done",
}


def _default_next(stage: str, ctx: Dict[str, Any]) -> str:
    if stage in _SIMPLE_NEXT:
        return _SIMPLE_NEXT[stage]
    if stage == "approval_review":
        return "approval_done" if ctx.get("hasApprovalLogId") else "approval_review"
    if stage == "match_3way":
        return "billing_ok" if ctx.get("threeWayMatchPass") else "match_3way"
    return "done"


def _allowed_next(stage: Stage, ctx: Dict[str, Any]) -> List[Stage]:
    next_s = _coerce_stage(_default_next(stage, ctx), "done")
    if next_s == stage:
        return [cast(Stage, stage)]
    return [next_s, cast(Stage, stage)]


# ══════════════════════════════════════════════════════════════════════
# Checks 빌드
# ══════════════════════════════════════════════════════════════════════

_REQUEST_REQUIRED = ["purpose", "spec", "budget", "due_date"]


def _build_checks(stage: Stage, ctx: Dict[str, Any]) -> List[Check]:
    checks: List[Check] = []

    if stage == "request":
        missing = _missing_fields(ctx, _REQUEST_REQUIRED)
        checks.append(Check(
            name="required_fields_present", expected=True,
            actual=(not missing), passed=(not missing),
            note=f"missing={missing}" if missing else None,
        ))
        for k in _REQUEST_REQUIRED:
            checks.append(Check(
                name=f"field:{k}", expected="non-empty",
                actual=ctx.get(k), passed=not _is_missing(ctx.get(k)),
            ))

    elif stage == "approval_review":
        has = bool(ctx.get("hasApprovalLogId"))
        checks.append(Check(
            name="hasApprovalLogId", expected=True, actual=has, passed=has,
            note="approval log id required to proceed",
        ))

    elif stage == "approval_done":
        status   = str(ctx.get("approval_status") or "").upper()
        chain    = ctx.get("approval_chain") or []
        chain_ok = all(
            str(step.get("status", "")).upper() == "APPROVED"
            for step in chain
        ) if chain else False
        checks.append(Check(
            name="approval_status_approved",
            expected="APPROVED", actual=status,
            passed=(status == "APPROVED"),
            note="approval_status must be APPROVED",
        ))
        checks.append(Check(
            name="approval_chain_complete",
            expected=True, actual=chain_ok, passed=chain_ok,
            note="all chain steps must be APPROVED",
        ))

    elif stage == "match_3way":
        ok = bool(ctx.get("threeWayMatchPass"))
        checks.append(Check(
            name="threeWayMatchPass", expected=True, actual=ok, passed=ok,
            note="3-way match must pass before billing_ok",
        ))

    elif stage == "done":
        audit_log  = ctx.get("audit_log") or []
        violations = [e for e in audit_log if e.get("stop") is True]
        checks.append(Check(
            name="no_unresolved_violations",
            expected=0, actual=len(violations), passed=(len(violations) == 0),
            note=f"unresolved violations={len(violations)}" if violations else None,
        ))

    return checks


# ══════════════════════════════════════════════════════════════════════
# ReAct 호출
# ══════════════════════════════════════════════════════════════════════

def _call_react(
    *,
    current_stage: Stage,
    decision_type: str,
    candidates: List[Stage],
    ctx: Dict[str, Any],
    policy_text: str,
    history: List[Dict[str, Any]],
) -> Tuple[Optional[str], Optional[str], Optional[str], LlmDebug]:
    agent_key  = _STAGE_AGENT.get(current_stage, "buyer")
    agent_name = _STAGE_AGENT_NAME.get(current_stage, "Buyer Agent")
    dbg = LlmDebug(note=f"ReAct / agent={agent_name} / stage={current_stage}")

    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        dbg.error = "OPENAI_API_KEY not set"
        return None, None, None, dbg

    system       = _prompt_store.get_system(agent_key, stage=current_stage)
    filtered_ctx = _filter_context(ctx, current_stage)
    rag_docs     = _retrieve_rag(current_stage, filtered_ctx)
    dbg.rag_hits = len(rag_docs)

    history_payload = (
        history[-6:]
        if current_stage in _HISTORY_ENABLED_STAGES
        else []
    )

    tools  = AGENT_TOOLS.get(agent_key, [])
    result = _run_react_loop(
        system_prompt  = system,
        stage          = current_stage,
        ctx            = filtered_ctx,
        tools          = tools,
        rag_docs       = rag_docs,
        policy_text    = policy_text,
        history        = history_payload,
        model          = _llm_model(),
        api_key        = api_key,
        max_iterations = int(os.getenv("REACT_MAX_ITERATIONS", "5")),
    )

    dbg.used_llm         = True
    dbg.model            = _llm_model()
    dbg.react_iterations = len(result.trajectory)
    dbg.react_used_tools = result.used_tools
    dbg.react_trajectory = [
        {"thought": s.thought, "action": s.action,
         "action_args": s.action_args, "observation": s.observation}
        for s in result.trajectory
    ]

    if result.verdict == "PROCEED":
        s_next = str(_default_next(current_stage, ctx))
        if s_next not in {str(c) for c in candidates}:
            s_next = str(candidates[0]) if candidates else current_stage
    else:
        s_next = str(current_stage)

    return s_next, result.reason, result.verdict, dbg


# ══════════════════════════════════════════════════════════════════════
# 엔진 판정
# ══════════════════════════════════════════════════════════════════════

def _apply_engine(
    req: AgentStepRequest,
    candidates: List[Stage],
    evidence: List[str],
) -> Tuple[str, Stage, List[AgentAction], Optional[RuleHit]]:
    decided       = _engine.decide(
        stage=req.current_stage, ctx=req.context,
        policy_text=req.policy_text, history=req.history,
    )
    decision_type: str     = str(decided.get("decision", "PROCEED")).upper()
    hit: Optional[RuleHit] = decided.get("hit")
    evidence.extend(decided.get("evidence") or [])

    if decision_type in ("ASK", "HOLD", "BLOCK", "REJECT") and hit is not None:
        next_stage = _coerce_stage(getattr(hit, "hold_stage", None), req.current_stage)
        reason     = f"{decision_type}: {hit.message or 'rule hit'}"
        actions    = [AgentAction(type=decision_type.lower(), message=reason,
                                  fields_needed=hit.fields_needed)]
    else:
        decision_type = "PROCEED"
        next_stage    = _coerce_stage(_default_next(req.current_stage, req.context), "done")
        reason        = f"transition: {req.current_stage} -> {next_stage}"
        actions       = [AgentAction(type="proceed", message=reason)]

    return decision_type, next_stage, actions, hit


# ══════════════════════════════════════════════════════════════════════
# 감사 로그
# ══════════════════════════════════════════════════════════════════════

def _write_audit(
    *,
    req: AgentStepRequest,
    decision_type: str,
    next_stage: Stage,
    hit: Optional[RuleHit],
    candidates: List[Stage],
    checks: List[Check],
    evidence: List[str],
    actions: List[AgentAction],
    updated_context: Dict[str, Any],
    agent_name: str,
    llm_dbg: LlmDebug,
    llm_suggested_next: Optional[str],
    llm_verdict: Optional[str],
    stop: bool,
    reason: str,
) -> None:
    payload = {
        "run_id": req.run_id, "stage": req.current_stage, "event_type": "AGENT_STEP",
        "request": {
            "current_stage":         req.current_stage,
            "scenario_id":           req.context.get("scenario_id"),
            "context_keys":          list(req.context.keys()),
            "filtered_context_keys": list(_filter_context(req.context, req.current_stage).keys()),
            "policy_text_len":       len((req.policy_text or "").strip()),
            "agent_key":             _STAGE_AGENT.get(req.current_stage),
            "agent_name":            agent_name,
        },
        "engine": {
            "decision_type":   decision_type,
            "hit_scenario_id": getattr(hit, "scenario_id", None) if hit else None,
            "hold_stage":      getattr(hit, "hold_stage", None) if hit else None,
        },
        "llm": {
            "attempted":        True,
            "used_llm":         llm_dbg.used_llm,
            "model":            llm_dbg.model,
            "response_id":      llm_dbg.response_id,
            "error":            llm_dbg.error,
            "suggested_next":   llm_suggested_next,
            "verdict":          llm_verdict,
            "rag_hits":         llm_dbg.rag_hits,
            "react_iterations": llm_dbg.react_iterations,
            "react_used_tools": llm_dbg.react_used_tools,
            "react_trajectory": llm_dbg.react_trajectory,
        },
        "decision": {
            "allowed_next": [str(s) for s in candidates],
            "final_next":   str(next_stage),
            "stop":         stop,
            "checks":       [c.model_dump() for c in checks],
            "evidence":     evidence,
        },
        "response": {
            "next_stage":      next_stage,
            "reason":          reason,
            "actions":         [a.model_dump() for a in actions],
            "updated_context": updated_context,
        },
    }
    try:
        append_audit_event(payload)
    except Exception:
        logger.exception("감사 로그 기록 실패 run_id=%s stage=%s",
                         req.run_id, req.current_stage)


# ══════════════════════════════════════════════════════════════════════
# 라우터
# ══════════════════════════════════════════════════════════════════════

@router.post("/step", response_model=AgentStepResponse)
def agent_step(req: AgentStepRequest) -> AgentStepResponse:
    if not (req.run_id or "").strip():
        raise HTTPException(status_code=400, detail="run_id is required.")

    evidence:   List[str]   = []
    candidates: List[Stage] = _allowed_next(req.current_stage, req.context)
    checks:     List[Check] = _build_checks(req.current_stage, req.context)
    agent_name: str         = _STAGE_AGENT_NAME.get(req.current_stage, "Buyer Agent")

    evidence += [
        f"agent:key={_STAGE_AGENT.get(req.current_stage)}",
        f"agent:name={agent_name}",
        f"context:filtered_keys={list(_filter_context(req.context, req.current_stage).keys())}",
        f"candidates:{[str(c) for c in candidates]}",
    ]

    failed_checks = [c for c in checks if not c.passed]

    # 1) 엔진 판정
    decision_type, next_stage, actions, hit = _apply_engine(req, candidates, evidence)

    # hold_stage 호환성
    if hit and decision_type in ("ASK", "HOLD", "BLOCK", "REJECT"):
        raw_hold = getattr(hit, "hold_stage", None)
        if isinstance(raw_hold, str):
            compat = {
                "request_fix": "request",
                "po_hold":     "contract",
                "mismatch_fix":"match_3way",
            }
            if raw_hold in compat:
                evidence.append(f"compat:hold_stage={raw_hold}->{compat[raw_hold]}")
                next_stage = cast(Stage, compat[raw_hold])

    # 2) ReAct 호출
    evidence.append("react:attempted=true")
    llm_suggested_next, llm_reason, llm_verdict, llm_dbg = _call_react(
        current_stage=req.current_stage,
        decision_type=decision_type,
        candidates=candidates,
        ctx=req.context,
        policy_text=req.policy_text,
        history=req.history,
    )

    if llm_dbg.rag_hits > 0:
        evidence.append(f"rag:hits={llm_dbg.rag_hits}")
    if llm_dbg.react_used_tools:
        evidence.append(f"react:used_tools={llm_dbg.react_used_tools}")
    evidence.append(f"react:iterations={llm_dbg.react_iterations}")

    # ── ReAct 응답 처리 ───────────────────────────────────────────────
    if decision_type == "PROCEED" and llm_suggested_next is not None:
        if llm_suggested_next == str(req.current_stage):
            stop_type = (
                llm_verdict
                if llm_verdict in ("HOLD", "ASK", "BLOCK", "REJECT")
                else "HOLD"
            )
            decision_type = stop_type
            next_stage    = req.current_stage
            actions       = [AgentAction(
                type=stop_type.lower(),
                message=llm_reason or f"{stop_type}: policy check failed at {req.current_stage}",
            )]
            evidence.append(f"react:decided_{stop_type.lower()}=current_stage_selected")

        elif llm_suggested_next in {str(c) for c in candidates}:
            next_stage = cast(Stage, llm_suggested_next)
            actions    = [AgentAction(
                type="proceed",
                message=llm_reason or f"ReAct→{llm_suggested_next}",
            )]
            evidence.append(f"react:chosen_next={llm_suggested_next}")
        else:
            evidence.append(f"react:invalid_choice={llm_suggested_next}")

    elif decision_type in ("ASK", "HOLD", "BLOCK", "REJECT") and llm_reason:
        if llm_verdict == "PROCEED" and req.policy_text.strip():
            decision_type = "PROCEED"
            next_stage    = _coerce_stage(_default_next(req.current_stage, req.context), "done")
            actions       = [AgentAction(
                type="proceed",
                message=llm_reason or f"policy_text override → {next_stage}",
            )]
            evidence.append("react:policy_text_override=true")
        else:
            actions[0] = AgentAction(
                type=decision_type.lower(),
                message=llm_reason,
                fields_needed=getattr(hit, "fields_needed", None),
            )
            evidence.append("react:reason_overrode=true")

    # ── Fix 3: checks 실패 → 판정 타입 결정 ──────────────────────────
    if failed_checks and decision_type == "PROCEED":
        if hit is not None:
            scenario_decision = str(getattr(hit, "decision", "HOLD")).upper()
            decision_type = (
                scenario_decision
                if scenario_decision in _DECISION_PRIORITY
                else "HOLD"
            )
        else:
            decision_type = "HOLD"

        next_stage = req.current_stage
        fail_names = [c.name for c in failed_checks]
        actions    = [AgentAction(
            type=decision_type.lower(),
            message=f"{decision_type}: check failed — {fail_names}",
        )]
        evidence.append(f"guard:check_failed={decision_type}:{fail_names}")

    # ── 롤백 방어 ─────────────────────────────────────────────────────
    if _is_rollback(req.current_stage, next_stage):
        evidence.append(f"guard:rollback_blocked {req.current_stage}->{next_stage}")
        if decision_type == "PROCEED":
            next_stage = _coerce_stage(_default_next(req.current_stage, req.context), "done")
            actions    = [AgentAction(
                type="proceed",
                message=f"transition: {req.current_stage} -> {next_stage}",
            )]
            evidence.append(f"guard:fallback_to={next_stage}")
        else:
            next_stage = req.current_stage
            actions    = [AgentAction(
                type=decision_type.lower(),
                message=f"{decision_type}: staying at {req.current_stage}",
            )]

    reason = actions[0].message or f"{decision_type}: {req.current_stage}"
    stop   = decision_type in _STOP_DECISIONS

    updated_context: Dict[str, Any] = {}
    if req.current_stage == "request":
        updated_context["hasRequiredFields"] = not bool(
            _missing_fields(req.context, _REQUEST_REQUIRED)
        )

    _write_audit(
        req=req, decision_type=decision_type, next_stage=next_stage,
        hit=hit, candidates=candidates, checks=checks,
        evidence=evidence, actions=actions, updated_context=updated_context,
        agent_name=agent_name, llm_dbg=llm_dbg,
        llm_suggested_next=llm_suggested_next,
        llm_verdict=llm_verdict,
        stop=stop, reason=reason,
    )

    invalid_choice = bool(
        llm_suggested_next
        and llm_suggested_next not in {str(x) for x in candidates}
        and llm_suggested_next != str(req.current_stage)
    )

    rule_summary = RuleSummary(
        scenario_id=getattr(hit, "scenario_id", None),
        hold_stage=getattr(hit, "hold_stage", None),
        message=getattr(hit, "message", None),
        fields_needed=getattr(hit, "fields_needed", None),
    ) if hit else None

    return AgentStepResponse(
        run_id=req.run_id,
        current_stage=req.current_stage,
        next_stage=next_stage,
        reason=reason,
        actions=actions,
        updated_context=updated_context,
        llm_debug=llm_dbg,
        decision=Decision(
            allowed_next=candidates,
            llm_suggested_next=llm_suggested_next,
            final_next=next_stage,
            invalid_choice=invalid_choice,
            decision_type=decision_type,
            stop=stop,
            stop_reason=reason if stop else None,
            checks=checks,
            evidence=["router:/agent/step", *evidence],
            rule=rule_summary,
            policy_hit=bool(hit),
            agent_name=agent_name,
        ),
    )