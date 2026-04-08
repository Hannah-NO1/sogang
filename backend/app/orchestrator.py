from __future__ import annotations

import logging
from typing import Optional

from app.models import Decision, OrchestratorOutput, PhaseDecisions, RunState, ScenarioContext
from app.core.policy import load_policy, get_checks, CheckType
from app.core.rules_engine import RulesEngine
from app.core.llm_evaluator import LlmEvaluator, LLMClient
from app.core.anomaly_detector import AnomalyDetector
from app.core.audit_logger import append_audit_event, log_decision
from app.tools.erp_tool import ERPTool
from app.tools.history_tool import HistoryTool

logger = logging.getLogger(__name__)

_PASS = Decision(verdict="PASS", rationale="Type0/Type1/Type2를 모두 통과했습니다.")


class Orchestrator:
    def __init__(self) -> None:
        self.rules    = RulesEngine()
        self.llm_eval = LlmEvaluator(llm=LLMClient(), erp=ERPTool())
        self.anomaly  = AnomalyDetector(history=HistoryTool())

    def run(self, ctx: ScenarioContext) -> OrchestratorOutput:
        state = RunState()

        self._audit(ctx, state, phase="meta", event="run_start",
                    data={"policy_version": ctx.policy_version, "stage": ctx.stage})

        policy = load_policy(ctx.policy_version)

        d0 = self._run_phase(ctx, state, phase="type0",
                             checks=get_checks(policy, ctx.stage, CheckType.TYPE0),
                             runner=self.rules.run)

        d1 = self._run_phase(ctx, state, phase="type1",
                             checks=get_checks(policy, ctx.stage, CheckType.TYPE1),
                             runner=self.llm_eval.run) if not d0.is_stopped() else None

        d2 = self._run_phase(ctx, state, phase="type2",
                             checks=get_checks(policy, ctx.stage, CheckType.TYPE2),
                             runner=self.anomaly.run) if (d1 and not d1.is_stopped()) else None

        final = self._resolve_final(d0, d1, d2)

        log_decision(ctx, "final", final)
        self._audit(ctx, state, phase="meta", event="run_end",
                    data={"final_verdict": final.verdict})

        return self._build_output(ctx, state, d0=d0, d1=d1, d2=d2, final=final)

    # ── private ───────────────────────────────────────────────────────

    def _run_phase(
        self,
        ctx: ScenarioContext,
        state: RunState,
        *,
        phase: str,
        checks: list,
        runner,
    ) -> Decision:
        self._audit(ctx, state, phase=phase, event="checks_loaded",
                    data={"checks": [c.id for c in checks]})

        if not checks:
            logger.debug("stage=%s phase=%s: check 없음 → PASS", ctx.stage, phase)
            decision = Decision(verdict="PASS", rationale=f"{phase}: 적용할 check가 없습니다.")
        else:
            decision = runner(ctx, checks)

        log_decision(ctx, phase, decision)
        return decision

    @staticmethod
    def _resolve_final(
        d0: Decision,
        d1: Optional[Decision],
        d2: Optional[Decision],
    ) -> Decision:
        for d in (d0, d1, d2):
            if d is not None and d.is_stopped():
                return d
        return _PASS

    @staticmethod
    def _audit(
        ctx: ScenarioContext,
        state: RunState,
        *,
        phase: str,
        event: str,
        data: dict,
    ) -> None:
        append_audit_event(ctx, phase=phase, event=event, data=data)
        state.audit_log.extend(ctx.audit_log[len(state.audit_log):])

    @staticmethod
    def _build_output(
        ctx: ScenarioContext,
        state: RunState,
        *,
        d0: Decision,
        d1: Optional[Decision],
        d2: Optional[Decision],
        final: Decision,
    ) -> OrchestratorOutput:
        return OrchestratorOutput(
            run_id=ctx.run_id,
            stage=ctx.stage,
            phases=PhaseDecisions(type0=d0, type1=d1, type2=d2),
            final=final,
            audit_log=state.audit_log,
        )