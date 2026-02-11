from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.models import Decision, EvidenceItem, ScenarioContext
from app.core.policy import CheckSpec
from app.core.audit_logger import tool_evidence, doc_evidence
from app.tools.rag_tool import RAGTool
from app.tools.erp_tool import ERPTool


class LLMClient:
    """
    실제 LLM 연결부를 여기로 추상화.
    (OpenAI/Anthropic/사내LLM 등 교체 가능)
    """

    def evaluate(self, prompt: str, json_schema_hint: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        # TODO: 실제 LLM 호출
        # 여기서는 데모로 "형식만" 리턴
        return {
            "verdict": "HOLD",
            "reason_codes": ["DEMO_TYPE1"],
            "rationale": "데모 LLM 평가 결과: 추가 근거가 필요합니다.",
            "missing_info": ["comparative_quote", "detailed_justification"],
            "evidence": [],
        }


class LlmEvaluator:
    """
    Type1 ONLY.
    - 텍스트/문서 의미 판단
    - 필요한 툴(RAG/ERP 조회)을 먼저 실행한 뒤, 그 결과를 근거로 LLM에 평가 요청
    - 결과는 반드시 구조화 JSON + evidence
    """

    def __init__(self, llm: LLMClient, rag: RAGTool, erp: ERPTool):
        self.llm = llm
        self.rag = rag
        self.erp = erp

    def run(self, ctx: ScenarioContext, checks: List[CheckSpec]) -> Decision:
        all_evidence: List[EvidenceItem] = []
        reason_codes: List[str] = []
        missing_info: List[str] = []
        rationale_parts: List[str] = []

        # 체크들을 “단건 안에서” 순차 평가하고, 가장 강한 HOLD/REQUEST_MORE_INFO가 나오면 반환
        for c in checks:
            if c.id == "JUSTIFICATION_QUALITY":
                dec = self._eval_justification_quality(ctx, c, all_evidence)
            elif c.id == "SINGLE_VENDOR_REASONABLENESS":
                dec = self._eval_single_vendor(ctx, c, all_evidence)
            elif c.id == "ATTACHMENT_RELEVANCE":
                dec = self._eval_attachment_relevance(ctx, c, all_evidence)
            elif c.id == "THREE_WAY_MATCH_WITH_DOCS":
                dec = self._eval_three_way_match(ctx, c, all_evidence)
            else:
                return Decision(
                    verdict="HOLD",
                    reason_codes=["TYPE1_CHECK_MISCONFIGURED"],
                    rationale=f"Type1 체크 정의에 알 수 없는 항목이 포함됨: {c.id}",
                    evidence=all_evidence + [tool_evidence("type1", "unknown check id", {"check_id": c.id})],
                )

            # 누적
            all_evidence = dec.evidence
            reason_codes += dec.reason_codes
            missing_info += dec.missing_info
            if dec.rationale:
                rationale_parts.append(dec.rationale)

            if dec.verdict in ("HOLD", "REQUEST_MORE_INFO", "BLOCK"):
                # Type1에서 BLOCK은 보통 안 쓰지만 정책상 가능
                return Decision(
                    verdict=dec.verdict,
                    reason_codes=list(dict.fromkeys(reason_codes)),
                    rationale=" / ".join([p for p in rationale_parts if p]),
                    missing_info=list(dict.fromkeys(missing_info)),
                    evidence=all_evidence,
                )

        return Decision(
            verdict="PASS",
            reason_codes=list(dict.fromkeys(reason_codes)),
            rationale="Type1 평가 항목을 모두 통과했습니다." if not rationale_parts else " / ".join(rationale_parts),
            missing_info=list(dict.fromkeys(missing_info)),
            evidence=all_evidence,
        )

    def _eval_justification_quality(self, ctx: ScenarioContext, c: CheckSpec, evidence: List[EvidenceItem]) -> Decision:
        # RAG로 정책 근거 가져오기 (툴 결과는 evidence로 남김)
        rag_results = self.rag.search("justification quality policy", top_k=2)
        evidence.append(tool_evidence("rag.search", "Fetched policy snippets for justification quality", {"results": rag_results}))
        for r in rag_results:
            evidence.append(doc_evidence(r["doc_id"], "Policy snippet used", {"title": r.get("title"), "snippet": r.get("snippet"), "score": r.get("score")}))

        prompt = f"""
You are an audit evaluator.
Task: judge whether the justification text is substantial and reasonable for a single procurement request.

Context:
- item_id: {ctx.item_id}
- item_name: {ctx.item_name}
- total_amount: {ctx.total_amount}
- justification: {ctx.justification}

Policy snippets:
{rag_results}

Return JSON with keys: verdict(PASS/HOLD/REQUEST_MORE_INFO), reason_codes[], rationale, missing_info[].
"""
        out = self.llm.evaluate(prompt)

        return Decision(
            verdict=out.get("verdict", "HOLD"),
            reason_codes=out.get("reason_codes", ["JUSTIFICATION_QUALITY"]),
            rationale=out.get("rationale", ""),
            missing_info=out.get("missing_info", []),
            evidence=evidence,
        )

    def _eval_single_vendor(self, ctx: ScenarioContext, c: CheckSpec, evidence: List[EvidenceItem]) -> Decision:
        rag_results = self.rag.search("single vendor sole source policy", top_k=2)
        evidence.append(tool_evidence("rag.search", "Fetched policy for single-vendor selection", {"results": rag_results}))
        for r in rag_results:
            evidence.append(doc_evidence(r["doc_id"], "Policy snippet used", {"title": r.get("title"), "snippet": r.get("snippet"), "score": r.get("score")}))

        prompt = f"""
You are an audit evaluator.
Task: judge if single-vendor selection is reasonable and sufficiently justified.

Context:
- vendor_id: {ctx.vendor_id}
- item_id: {ctx.item_id}
- total_amount: {ctx.total_amount}
- justification: {ctx.justification}

Policy snippets:
{rag_results}

Return JSON with keys: verdict(PASS/HOLD/REQUEST_MORE_INFO), reason_codes[], rationale, missing_info[].
"""
        out = self.llm.evaluate(prompt)

        return Decision(
            verdict=out.get("verdict", "HOLD"),
            reason_codes=out.get("reason_codes", ["SINGLE_VENDOR_REASONABLENESS"]),
            rationale=out.get("rationale", ""),
            missing_info=out.get("missing_info", []),
            evidence=evidence,
        )

    def _eval_attachment_relevance(self, ctx: ScenarioContext, c: CheckSpec, evidence: List[EvidenceItem]) -> Decision:
        # 첨부가 없으면 보완 요청
        if not ctx.attachments:
            return Decision(
                verdict="REQUEST_MORE_INFO",
                reason_codes=["MISSING_ATTACHMENTS"],
                rationale="첨부 문서가 없어 관련성/충분성 판단이 불가합니다.",
                missing_info=["attachments"],
                evidence=evidence,
            )

        # RAG로 문서가 “무슨 내용인지” 가져온다고 가정 (여기선 스텁)
        prompt = f"""
You are an audit evaluator.
Task: check if the attached documents are relevant to the purchase request.

Context:
- item_id: {ctx.item_id}
- vendor_id: {ctx.vendor_id}
- total_amount: {ctx.total_amount}
- attachments: {ctx.attachments}

Return JSON with keys: verdict(PASS/HOLD/REQUEST_MORE_INFO), reason_codes[], rationale, missing_info[].
"""
        out = self.llm.evaluate(prompt)

        return Decision(
            verdict=out.get("verdict", "HOLD"),
            reason_codes=out.get("reason_codes", ["ATTACHMENT_RELEVANCE"]),
            rationale=out.get("rationale", ""),
            missing_info=out.get("missing_info", []),
            evidence=evidence,
        )

    def _eval_three_way_match(self, ctx: ScenarioContext, c: CheckSpec, evidence: List[EvidenceItem]) -> Decision:
        # 툴로 PO/GR/Invoice 조회 → 단건 비교
        if not (ctx.po_id and ctx.gr_id and ctx.invoice_id):
            return Decision(
                verdict="REQUEST_MORE_INFO",
                reason_codes=["MISSING_3WAY_KEYS"],
                rationale="3-way match를 위해 PO/GR/Invoice ID가 필요합니다.",
                missing_info=["po_id", "gr_id", "invoice_id"],
                evidence=evidence,
            )

        po = self.erp.get_po(ctx.po_id)
        gr = self.erp.get_gr(ctx.gr_id)
        inv = self.erp.get_invoice(ctx.invoice_id)

        evidence.append(tool_evidence("erp.get_po", "Fetched PO", {"po": po}))
        evidence.append(tool_evidence("erp.get_gr", "Fetched GR", {"gr": gr}))
        evidence.append(tool_evidence("erp.get_invoice", "Fetched Invoice", {"invoice": inv}))

        tol = float(c.params.get("tolerance", 0.0))
        po_amt = float(po.get("total_amount", 0.0))
        gr_amt = float(gr.get("total_amount", 0.0))
        inv_amt = float(inv.get("total_amount", 0.0))

        # 결정적 불일치 자체는 코드로 판단 가능하지만,
        # "왜 불일치했고 정정/보완으로 갈지"는 Type1에서 LLM이 서술/판정 가능.
        mismatch = (abs(po_amt - gr_amt) > tol) or (abs(po_amt - inv_amt) > tol) or (abs(gr_amt - inv_amt) > tol)

        if not mismatch:
            return Decision(
                verdict="PASS",
                reason_codes=["THREE_WAY_MATCH_OK"],
                rationale="PO/GR/Invoice 금액이 허용 오차 내에서 일치합니다.",
                evidence=evidence,
            )

        prompt = f"""
You are an audit evaluator.
Task: analyze 3-way mismatch and decide HOLD vs REQUEST_MORE_INFO.

Data:
PO: {po}
GR: {gr}
Invoice: {inv}

Return JSON with keys: verdict(PASS/HOLD/REQUEST_MORE_INFO), reason_codes[], rationale, missing_info[].
"""
        out = self.llm.evaluate(prompt)
        return Decision(
            verdict=out.get("verdict", "HOLD"),
            reason_codes=out.get("reason_codes", ["THREE_WAY_MISMATCH"]),
            rationale=out.get("rationale", "3-way mismatch detected."),
            missing_info=out.get("missing_info", []),
            evidence=evidence,
        )
