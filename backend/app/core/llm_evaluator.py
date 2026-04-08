from __future__ import annotations

import logging
import textwrap
from typing import Any

from app.models import Decision, EvidenceItem, ScenarioContext
from app.core.policy import CheckSpec
from app.core.audit_logger import tool_evidence
from app.tools.erp_tool import ERPTool

logger = logging.getLogger(__name__)

_VALID_VERDICTS = {"PASS", "HOLD", "REQUEST_MORE_INFO", "BLOCK"}
_STOP_VERDICTS  = {"HOLD", "REQUEST_MORE_INFO", "BLOCK"}


# ── LLMClient ─────────────────────────────────────────────────────────

class LLMClient:
    """OpenAI / Anthropic / 사내 LLM 교체 가능한 추상 클라이언트."""

    def evaluate(self, prompt: str) -> dict[str, Any]:
        # TODO: 실제 LLM 호출
        return {
            "verdict": "HOLD",
            "reason_codes": ["DEMO_TYPE1"],
            "rationale": "데모 LLM 평가 결과: 추가 근거가 필요합니다.",
            "missing_info": ["comparative_quote", "detailed_justification"],
        }


# ── 프롬프트 템플릿 ────────────────────────────────────────────────────

def _prompt_justification(ctx: ScenarioContext) -> str:
    return textwrap.dedent(f"""
        You are an audit evaluator.
        Task: judge whether the justification is substantial and reasonable.

        item_id:       {ctx.item_id}
        item_name:     {ctx.item_name}
        total_amount:  {ctx.total_amount}
        justification: {ctx.justification}

        Return JSON: verdict(PASS/HOLD/REQUEST_MORE_INFO), reason_codes[], rationale, missing_info[].
    """).strip()


def _prompt_single_vendor(ctx: ScenarioContext) -> str:
    return textwrap.dedent(f"""
        You are an audit evaluator.
        Task: judge if single-vendor selection is reasonable and sufficiently justified.

        vendor_id:     {ctx.vendor_id}
        item_id:       {ctx.item_id}
        total_amount:  {ctx.total_amount}
        justification: {ctx.justification}

        Return JSON: verdict(PASS/HOLD/REQUEST_MORE_INFO), reason_codes[], rationale, missing_info[].
    """).strip()


def _prompt_attachment(ctx: ScenarioContext) -> str:
    return textwrap.dedent(f"""
        You are an audit evaluator.
        Task: check if attached documents are relevant to the purchase request.

        item_id:      {ctx.item_id}
        vendor_id:    {ctx.vendor_id}
        total_amount: {ctx.total_amount}
        attachments:  {ctx.attachments}

        Return JSON: verdict(PASS/HOLD/REQUEST_MORE_INFO), reason_codes[], rationale, missing_info[].
    """).strip()


def _prompt_three_way_mismatch(po: dict, gr: dict, inv: dict) -> str:
    return textwrap.dedent(f"""
        You are an audit evaluator.
        Task: analyze 3-way mismatch and decide HOLD vs REQUEST_MORE_INFO.

        PO:      {po}
        GR:      {gr}
        Invoice: {inv}

        Return JSON: verdict(PASS/HOLD/REQUEST_MORE_INFO), reason_codes[], rationale, missing_info[].
    """).strip()


# ── LLM 응답 파싱 ──────────────────────────────────────────────────────

def _parse_llm_out(
    raw: dict[str, Any],
    *,
    fallback_code: str,
    evidence: list[EvidenceItem],
) -> Decision:
    verdict = str(raw.get("verdict", "")).upper()
    if verdict not in _VALID_VERDICTS:
        logger.warning("LLM이 유효하지 않은 verdict를 반환했습니다: %r → HOLD로 폴백", verdict)
        verdict = "HOLD"

    return Decision(
        verdict=verdict,
        reason_codes=raw.get("reason_codes") or [fallback_code],
        rationale=raw.get("rationale") or "",
        missing_info=raw.get("missing_info") or [],
        evidence=list(evidence),
    )


# ── LlmEvaluator ──────────────────────────────────────────────────────

class LlmEvaluator:
    """
    Type1 ONLY — 텍스트/문서 의미 판단.
    RAG 제거 — LLM + ERP 툴만 사용.
    각 check는 독립적인 _eval_* 메서드로 처리.
    evidence는 메서드 내부에서 독립적으로 누적 후 반환 — 외부 리스트 변이 없음.
    """

    def __init__(self, llm: LLMClient, erp: ERPTool) -> None:
        self.llm = llm
        self.erp = erp

    # ── public ────────────────────────────────────────────────────────

    def run(self, ctx: ScenarioContext, checks: list[CheckSpec]) -> Decision:
        all_evidence: list[EvidenceItem] = []
        reason_codes: list[str] = []
        missing_info: list[str] = []
        rationale_parts: list[str] = []

        _HANDLERS = {
            "JUSTIFICATION_QUALITY":        self._eval_justification_quality,
            "SINGLE_VENDOR_REASONABLENESS": self._eval_single_vendor,
            "ATTACHMENT_RELEVANCE":         self._eval_attachment_relevance,
            "THREE_WAY_MATCH_WITH_DOCS":    self._eval_three_way_match,
        }

        for c in checks:
            handler = _HANDLERS.get(c.id)
            if handler is None:
                logger.warning("Unknown Type1 check id: %s", c.id)
                return Decision(
                    verdict="HOLD",
                    reason_codes=["TYPE1_CHECK_MISCONFIGURED"],
                    rationale=f"Type1 체크 정의에 알 수 없는 항목이 포함됨: {c.id}",
                    evidence=all_evidence,
                )

            dec = handler(ctx, c)

            all_evidence.extend(dec.evidence)
            reason_codes.extend(dec.reason_codes)
            missing_info.extend(dec.missing_info)
            if dec.rationale:
                rationale_parts.append(dec.rationale)

            if dec.verdict in _STOP_VERDICTS:
                return Decision(
                    verdict=dec.verdict,
                    reason_codes=list(dict.fromkeys(reason_codes)),
                    rationale=" / ".join(rationale_parts),
                    missing_info=list(dict.fromkeys(missing_info)),
                    evidence=all_evidence,
                )

        return Decision(
            verdict="PASS",
            reason_codes=list(dict.fromkeys(reason_codes)),
            rationale=" / ".join(rationale_parts) or "Type1 평가 항목을 모두 통과했습니다.",
            missing_info=list(dict.fromkeys(missing_info)),
            evidence=all_evidence,
        )

    # ── private: check handlers ───────────────────────────────────────

    def _eval_justification_quality(
        self, ctx: ScenarioContext, c: CheckSpec
    ) -> Decision:
        evidence: list[EvidenceItem] = []
        out = self.llm.evaluate(_prompt_justification(ctx))
        return _parse_llm_out(out, fallback_code="JUSTIFICATION_QUALITY", evidence=evidence)

    def _eval_single_vendor(
        self, ctx: ScenarioContext, c: CheckSpec
    ) -> Decision:
        evidence: list[EvidenceItem] = []
        out = self.llm.evaluate(_prompt_single_vendor(ctx))
        return _parse_llm_out(out, fallback_code="SINGLE_VENDOR_REASONABLENESS", evidence=evidence)

    def _eval_attachment_relevance(
        self, ctx: ScenarioContext, c: CheckSpec
    ) -> Decision:
        evidence: list[EvidenceItem] = []
        if not ctx.attachments:
            return Decision(
                verdict="REQUEST_MORE_INFO",
                reason_codes=["MISSING_ATTACHMENTS"],
                rationale="첨부 문서가 없어 관련성/충분성 판단이 불가합니다.",
                missing_info=["attachments"],
                evidence=evidence,
            )
        out = self.llm.evaluate(_prompt_attachment(ctx))
        return _parse_llm_out(out, fallback_code="ATTACHMENT_RELEVANCE", evidence=evidence)

    def _eval_three_way_match(
        self, ctx: ScenarioContext, c: CheckSpec
    ) -> Decision:
        evidence: list[EvidenceItem] = []
        if not (ctx.po_id and ctx.gr_id and ctx.invoice_id):
            return Decision(
                verdict="REQUEST_MORE_INFO",
                reason_codes=["MISSING_3WAY_KEYS"],
                rationale="3-way match를 위해 PO/GR/Invoice ID가 필요합니다.",
                missing_info=["po_id", "gr_id", "invoice_id"],
                evidence=evidence,
            )

        po  = self.erp.get_po(ctx.po_id)
        gr  = self.erp.get_gr(ctx.gr_id)
        inv = self.erp.get_invoice(ctx.invoice_id)

        evidence += [
            tool_evidence("erp.get_po",      "Fetched PO",      {"po": po}),
            tool_evidence("erp.get_gr",      "Fetched GR",      {"gr": gr}),
            tool_evidence("erp.get_invoice", "Fetched Invoice", {"invoice": inv}),
        ]

        tol     = float(c.params.get("tolerance", 0.0))
        po_amt  = float(po.get("total_amount",  0.0))
        gr_amt  = float(gr.get("total_amount",  0.0))
        inv_amt = float(inv.get("total_amount", 0.0))
        mismatch = (
            abs(po_amt - gr_amt)  > tol or
            abs(po_amt - inv_amt) > tol or
            abs(gr_amt - inv_amt) > tol
        )

        if not mismatch:
            return Decision(
                verdict="PASS",
                reason_codes=["THREE_WAY_MATCH_OK"],
                rationale="PO/GR/Invoice 금액이 허용 오차 내에서 일치합니다.",
                evidence=evidence,
            )

        out = self.llm.evaluate(_prompt_three_way_mismatch(po, gr, inv))
        return _parse_llm_out(out, fallback_code="THREE_WAY_MISMATCH", evidence=evidence)