from __future__ import annotations

from app.models import Decision, OrchestratorOutput, ScenarioContext
from app.core.policy import load_policy, get_checks
from app.core.rules_engine import RulesEngine
from app.core.llm_evaluator import LlmEvaluator, LLMClient
from app.core.anomaly_detector import AnomalyDetector
from app.core.audit_logger import append_audit_event, log_decision
from app.tools.rag_tool import RAGTool
from app.tools.erp_tool import ERPTool
from app.tools.history_tool import HistoryTool


class Orchestrator:
    def __init__(self) -> None:
        self.rules = RulesEngine()
        self.llm_eval = LlmEvaluator(llm=LLMClient(), rag=RAGTool(), erp=ERPTool())
        self.anomaly = AnomalyDetector(history=HistoryTool())

    def run(self, ctx: ScenarioContext) -> OrchestratorOutput:
        append_audit_event(ctx, phase="meta", event="run_start", data={"policy_version": ctx.policy_version, "stage": ctx.stage})

        policy = load_policy(ctx.policy_version)

        # --- Type0 ---
        type0_checks = get_checks(policy, ctx.stage, "type0")
        append_audit_event(ctx, phase="type0", event="checks_loaded", data={"checks": [c.id for c in type0_checks]})
        d0 = self.rules.run(ctx, type0_checks)
        log_decision(ctx, "type0", d0)
        if d0.verdict in ("BLOCK", "REQUEST_MORE_INFO", "HOLD"):
            final = d0
            log_decision(ctx, "final", final)
            return OrchestratorOutput(run_id=ctx.run_id, stage=ctx.stage, type0=d0, final=final, audit_log=ctx.audit_log)

        # --- Type1 ---
        type1_checks = get_checks(policy, ctx.stage, "type1")
        append_audit_event(ctx, phase="type1", event="checks_loaded", data={"checks": [c.id for c in type1_checks]})
        d1 = self.llm_eval.run(ctx, type1_checks)
        log_decision(ctx, "type1", d1)
        if d1.verdict in ("BLOCK", "REQUEST_MORE_INFO", "HOLD"):
            final = d1
            log_decision(ctx, "final", final)
            return OrchestratorOutput(run_id=ctx.run_id, stage=ctx.stage, type0=d0, type1=d1, final=final, audit_log=ctx.audit_log)

        # --- Type2 ---
        type2_checks = get_checks(policy, ctx.stage, "type2")
        append_audit_event(ctx, phase="type2", event="checks_loaded", data={"checks": [c.id for c in type2_checks]})
        d2 = self.anomaly.run(ctx, type2_checks)
        log_decision(ctx, "type2", d2)
        if d2.verdict in ("BLOCK", "REQUEST_MORE_INFO", "HOLD"):
            final = d2
            log_decision(ctx, "final", final)
            return OrchestratorOutput(run_id=ctx.run_id, stage=ctx.stage, type0=d0, type1=d1, type2=d2, final=final, audit_log=ctx.audit_log)

        final = Decision(verdict="PASS", rationale="Type0/Type1/Type2를 모두 통과했습니다.")
        log_decision(ctx, "final", final)
        append_audit_event(ctx, phase="meta", event="run_end", data={"final_verdict": final.verdict})

        return OrchestratorOutput(run_id=ctx.run_id, stage=ctx.stage, type0=d0, type1=d1, type2=d2, final=final, audit_log=ctx.audit_log)
