from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Literal, Optional, Tuple
from datetime import datetime, date
from functools import lru_cache
import json
import os

from app.tools.policy_tool import PolicyTool, PolicySnapshot
from app.tools.masterdata_tool import MasterDataTool
from app.tools.history_tool import HistoryTool

DecisionType = Literal["PROCEED", "HOLD", "BLOCK", "ASK"]
RuleType = Literal["TYPE0", "TYPE1", "TYPE2", "SCENARIO"]
ExecType = Literal["TYPE0", "TYPE1", "TYPE2"]

# --------------------------------
# ✅ Evidence helpers (no blanks)
# --------------------------------
def _is_truthy_str(x: Any) -> bool:
    if x is None:
        return False
    s = str(x).strip()
    return s != ""


def _debug_evidence_enabled() -> bool:
    # DEBUG_EVIDENCE=true/1/on/yes
    v = str(os.getenv("DEBUG_EVIDENCE", "")).strip().lower()
    return v in ("1", "true", "yes", "y", "on")


def _ev(
    evidence: List[str],
    *,
    msg: Optional[str] = None,
    key: Optional[str] = None,
    value: Any = None,
    allow_empty: bool = False,
    debug_only: bool = False,
) -> None:
    """
    evidence에 빈 문자열/None/공백은 넣지 않음.
    debug_only=True면 DEBUG_EVIDENCE 활성화일 때만 기록.
    """
    if debug_only and not _debug_evidence_enabled():
        return

    if msg is not None:
        if allow_empty:
            evidence.append(str(msg))
            return
        if _is_truthy_str(msg):
            evidence.append(str(msg).strip())
        return

    if key is not None:
        if allow_empty:
            evidence.append(f"{key}={value}")
            return
        if value is None:
            return
        if isinstance(value, (list, dict, tuple, set)) and len(value) == 0:
            return
        sv = str(value).strip()
        if sv == "":
            return
        evidence.append(f"{key}={sv}")


# --------------------------------
# ✅ ExecType extraction (scenario meta)
# --------------------------------
def _extract_exec_type_from_meta(meta: Any) -> Optional[ExecType]:
    """
    우선순위:
      1) meta["exec_type"]가 "TYPE0/1/2"면 그대로
      2) meta["d3_type"]에 "Type-0/1/2" 포함이면 매핑
    """
    if not isinstance(meta, dict):
        return None

    v = meta.get("exec_type")
    if isinstance(v, str):
        vv = v.strip().upper()
        if vv in ("TYPE0", "TYPE1", "TYPE2"):
            return vv  # type: ignore

    d3 = meta.get("d3_type")
    if isinstance(d3, str):
        s = d3.lower()
        if "type-0" in s:
            return "TYPE0"
        if "type-1" in s:
            return "TYPE1"
        if "type-2" in s:
            return "TYPE2"

    return None


# --------------------------------
# ✅ request_fix 제거를 위한 hold_stage 정규화
# --------------------------------
def _normalize_hold_stage(stage: str, hold_stage: Optional[str]) -> str:
    """
    request_fix stage를 제거했으므로:
      - hold_stage가 없거나 잘못된 값이면 기본은 "request"
      - hold_stage가 "request_fix"면 "request"로 강제 치환
      - 그 외 hold_stage가 문자열이면 그대로(단, 빈 문자열은 request)
    """
    hs = (hold_stage or "").strip()
    if not hs:
        return "request"

    # legacy 제거
    if hs == "request_fix":
        return "request"

    return hs


@dataclass
class RuleHit:
    scenario_id: str
    rule_type: RuleType
    decision: DecisionType
    message: str
    hold_stage: Optional[str] = None
    fields_needed: Optional[List[str]] = None
    evidence: Optional[List[str]] = None


def _is_missing_value(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, str):
        return v.strip() == ""
    if isinstance(v, (list, dict, tuple, set)):
        return len(v) == 0
    return False


def get_path(obj: Any, path: str) -> Any:
    if not path:
        return None
    cur = obj
    for p in path.split("."):
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
    return cur


def _missing_fields_by_path(ctx: Dict[str, Any], required: List[str]) -> List[str]:
    missing: List[str] = []
    for k in required:
        v = get_path(ctx, k) if "." in k else ctx.get(k)
        if _is_missing_value(v):
            missing.append(k)
    return missing


def _parse_date_maybe(v: Any) -> Optional[date]:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return None
    s = str(v).strip()
    if not s:
        return None
    try:
        return datetime.fromisoformat(s).date()
    except Exception:
        return None


# -------------------------
# ✅ Registry-only strict loader
# -------------------------
def _registry_file() -> str:
    # backend/app/core -> backend/app/rules/scenarios.json
    here = os.path.dirname(__file__)
    return os.path.normpath(os.path.join(here, "..", "rules", "scenarios.json"))


def _normalize_registry(raw: Any) -> Dict[str, Dict[str, Any]]:
    """
    지원 포맷:
      1) [ {id:"S01", ...}, ... ]                       (list root)
      2) { "scenarios": [ {id:"S01", ...}, ... ] }      (wrapper-list)
      3) { "scenarios": { "S01": {...}, "S02": {...} } }(wrapper-map)
      4) { "S01": {...}, "S02": {...} }                 (map root - 선택 지원)
    반환:
      { "S01": scenario_obj, ... } 로 정규화
    """
    if raw is None:
        return {}

    if isinstance(raw, list):
        out: Dict[str, Dict[str, Any]] = {}
        for item in raw:
            if isinstance(item, dict) and str(item.get("id") or "").strip():
                sid = str(item["id"]).strip()
                out[sid] = item
        return out

    if isinstance(raw, dict) and "scenarios" in raw:
        sc = raw.get("scenarios")

        if isinstance(sc, dict):
            out2: Dict[str, Dict[str, Any]] = {}
            for k, v in sc.items():
                if isinstance(v, dict):
                    sid = str(v.get("id") or k).strip()
                    if sid:
                        out2[sid] = v
            return out2

        if isinstance(sc, list):
            out3: Dict[str, Dict[str, Any]] = {}
            for item in sc:
                if isinstance(item, dict) and str(item.get("id") or "").strip():
                    sid = str(item["id"]).strip()
                    out3[sid] = item
            return out3

        return {}

    if isinstance(raw, dict):
        out4: Dict[str, Dict[str, Any]] = {}
        for k, v in raw.items():
            if isinstance(v, dict):
                sid = str(v.get("id") or k).strip()
                if sid:
                    out4[sid] = v
        return out4

    return {}


@lru_cache(maxsize=1)
def _load_registry() -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """
    NOTE:
      - registry:file / registry:count 같은 반복 evidence는 debug_only로만 기록
    """
    evidence: List[str] = []
    fp = _registry_file()
    _ev(evidence, msg=f"registry:file={fp}", debug_only=True)

    if not os.path.isfile(fp):
        _ev(evidence, msg="registry:error=file_missing")
        return {}, evidence

    try:
        with open(fp, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as e:
        _ev(evidence, msg=f"registry:error=json_parse_failed:{type(e).__name__}")
        return {}, evidence

    reg = _normalize_registry(raw)
    if not reg:
        _ev(evidence, msg="registry:error=registry_format_invalid")
        return {}, evidence

    _ev(evidence, msg=f"registry:count={len(reg)}", debug_only=True)
    return reg, evidence


class RuleEngine:
    """
    ✅ scenario_registry_only.strict.v1 (clean evidence + exec_type):
    - scenarios.json 레지스트리에서만 찾음
    - ctx.scenario_id로 지정된 1개 시나리오만 평가
    - 다른 시나리오는 평가/스캔/로드하지 않음
    - Type0/1/2 하드룰 없음 (registry meta만 사용)
    - PROCEED(=hit 없음)일 때 evidence를 비워서 로그를 깨끗하게
    - ✅ exec_type은 PROCEED여도 항상 반환 (Type1/2 강제 LLM 호출을 위한 진실의 원천)
    - ✅ request_fix stage 제거: hold_stage가 request_fix면 request로 치환
    """

    def __init__(self) -> None:
        self.policy_tool = PolicyTool()
        self.master_tool = MasterDataTool()
        self.history_tool = HistoryTool()

    def evaluate(
        self,
        stage: str,
        ctx: Dict[str, Any],
        policy_text: str,
        history: List[Dict[str, Any]],
    ) -> Tuple[List[RuleHit], List[str], Optional[ExecType]]:
        _p: PolicySnapshot = self.policy_tool.get_policy()

        evidence: List[str] = []
        _ev(evidence, msg="engine:RuleEngine.scenario_registry_only.strict.v1")

        hits: List[RuleHit] = []

        scenario_id = str(ctx.get("scenario_id") or "").strip()
        if not scenario_id:
            hits.append(
                RuleHit(
                    scenario_id="SYSTEM",
                    rule_type="SCENARIO",
                    decision="ASK",
                    message="scenario_id가 없습니다. 실행할 시나리오(S01 등)를 context.scenario_id에 지정해주세요.",
                    hold_stage="request",
                    fields_needed=["scenario_id"],
                    evidence=["missing=scenario_id"],
                )
            )
            return hits, evidence, None

        reg, reg_ev = _load_registry()
        evidence.extend(reg_ev)

        if not reg:
            hits.append(
                RuleHit(
                    scenario_id="SYSTEM",
                    rule_type="SCENARIO",
                    decision="ASK",
                    message=f"scenario_id={scenario_id}에 해당하는 시나리오를 scenarios.json에서 찾지 못했습니다.",
                    hold_stage="request",
                    fields_needed=["scenario_id"],
                    evidence=[f"scenario_id={scenario_id}", "registry_not_found=true"],
                )
            )
            return hits, evidence, None

        s = reg.get(scenario_id)
        if not s:
            hits.append(
                RuleHit(
                    scenario_id="SYSTEM",
                    rule_type="SCENARIO",
                    decision="ASK",
                    message=f"scenario_id={scenario_id}에 해당하는 시나리오를 scenarios.json에서 찾지 못했습니다.",
                    hold_stage="request",
                    fields_needed=["scenario_id"],
                    evidence=[f"scenario_id={scenario_id}", "registry_not_found=true"],
                )
            )
            return hits, evidence, None

        sid = str(s.get("id") or scenario_id).strip()
        _ev(evidence, msg=f"scenario:selected={sid}")

        # ✅ exec_type는 meta에서 추출 (없으면 None)
        meta = s.get("meta") if isinstance(s, dict) else None
        exec_type = _extract_exec_type_from_meta(meta)
        if exec_type:
            _ev(evidence, msg=f"scenario:exec_type={exec_type}")

        stages_cfg = s.get("stages") or {}
        if not isinstance(stages_cfg, dict):
            _ev(evidence, msg="scenario:error=stages_not_dict")
            return hits, evidence, exec_type

        stage_cfg = stages_cfg.get(stage)
        if stage_cfg is None:
            _ev(evidence, msg=f"scenario:stage_not_defined={stage}", debug_only=True)
            return hits, evidence, exec_type

        if not isinstance(stage_cfg, dict):
            _ev(evidence, msg=f"scenario:error=stage_cfg_not_dict stage={stage}")
            return hits, evidence, exec_type

        required_fields = stage_cfg.get("required_fields") or []
        if isinstance(required_fields, list) and required_fields:
            missing = _missing_fields_by_path(ctx, [str(x) for x in required_fields])

            _ev(evidence, msg=f"scenario:{sid}|required_check")
            _ev(evidence, key="check:missing", value=missing)

            if missing:
                missing_decision: DecisionType = str(stage_cfg.get("decision_on_missing") or "ASK")  # type: ignore
                if missing_decision not in ("ASK", "HOLD", "BLOCK", "PROCEED"):
                    missing_decision = "ASK"

                # ✅ hold_stage 정규화 (request_fix 제거)
                cfg_hold_stage = stage_cfg.get("hold_stage")
                hold_stage_norm = _normalize_hold_stage(stage, str(cfg_hold_stage) if cfg_hold_stage is not None else None)

                hits.append(
                    RuleHit(
                        scenario_id=sid,
                        rule_type="SCENARIO",
                        decision=missing_decision,
                        message=str(stage_cfg.get("missing_message") or "시나리오 실행에 필요한 필드가 누락되었습니다."),
                        hold_stage=hold_stage_norm,
                        fields_needed=missing,
                        evidence=[f"missing={missing}", "cause=required_fields"],
                    )
                )
                return hits, evidence, exec_type

        return hits, evidence, exec_type

    def decide(
        self,
        stage: str,
        ctx: Dict[str, Any],
        policy_text: str,
        history: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        hits, evidence, exec_type = self.evaluate(stage, ctx, policy_text, history)

        # ✅ PROCEED여도 exec_type은 반드시 반환
        if not hits:
            return {"decision": "PROCEED", "hit": None, "evidence": [], "exec_type": exec_type}

        _ev(evidence, msg=f"engine_file:{__file__}", debug_only=True)

        priority = {"BLOCK": 0, "HOLD": 1, "ASK": 2, "PROCEED": 3}
        top = sorted(hits, key=lambda h: priority[h.decision])[0]

        if top.evidence:
            for x in top.evidence:
                if _is_truthy_str(x):
                    _ev(evidence, msg=f"hit:{top.scenario_id}|{str(x).strip()}")

        return {"decision": top.decision, "hit": top, "evidence": evidence, "exec_type": exec_type}


# alias
RulesEngine = RuleEngine
