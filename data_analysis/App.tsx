// frontend/src/App.tsx
import React, { useCallback, useMemo, useRef, useState } from "react";
import ReactFlow, {
  Background,
  Controls,
  MiniMap,
  Node,
  Edge,
  ReactFlowProvider,
} from "reactflow";
import "reactflow/dist/style.css";

import AgentOverlay from "./components/AgentOverlay";

type Stage =
  | "request"
  | "approval_review"
  | "approval_done"
  | "contract"
  | "po_hold"
  | "po"
  | "vendor"
  | "receiving"
  | "gr"
  | "invoice"
  | "match_3way"
  | "billing_ok"
  | "mismatch_fix"
  | "payment"
  | "done";

type AgentAction = {
  type: string; // "ask" | "update" | "hold" | "block" | "proceed"
  message?: string;
  fields?: string[];
  fields_needed?: string[];
};

type AgentStepResponse = {
  run_id: string;
  current_stage: Stage;
  next_stage: Stage;
  reason: string;
  actions: AgentAction[];
  updated_context?: Record<string, any>;

  llm_debug?: {
    used_llm?: boolean;
    model?: string | null;
    response_id?: string | null;
    note?: string;
    error?: string;
  };

  decision?: {
    allowed_next?: string[];
    llm_suggested_next?: string | null;
    final_next?: string;
    invalid_choice?: boolean;
    reason?: string;
    evidence?: string[];

    // ✅ rule_engine.py v2에서 내려주는 필드(설명가능성 강화)
    type_selected?: number; // 0/1/2
    type_reason?: string;
    hits_count?: number;
    policy_hit?: boolean;
  };
};

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

const DEFAULT_CTX: Record<string, any> = {
  purpose: "",
  spec: "",
  budget: "",
  due_date: "",
  hasRequiredFields: false,
  hasApprovalLogId: false,
  threeWayMatchPass: false,
};

function AppInner() {
  const agentSrc = "/agents/단일_에이전트.png";

  const [activeNodeId, setActiveNodeId] = useState<Stage>("request");
  const [running, setRunning] = useState(false);
  const [log, setLog] = useState<string[]>([]);
  const [runId, setRunId] = useState<string | null>(null);

  const runIdRef = useRef<string | null>(null);

  const [policyText, setPolicyText] = useState<string>("");
  const [policyCollapsed, setPolicyCollapsed] = useState<boolean>(true);

  const [logCollapsed, setLogCollapsed] = useState<boolean>(false);

  const [ctxLoaded, setCtxLoaded] = useState<boolean>(false);
  const [ctxInfo, setCtxInfo] = useState<{ loadedAt: string; keys: string[] } | null>(null);

  // ✅ 사람이 검증 가능한 로그를 위해 "Stop 조건"을 프론트에서도 명시적으로 적용
  // - 서버가 HOLD/BLOCK/ASK인데 next_stage가 동일(stage 유지)인 상태가 반복되면 로그 폭발/무한루프 가능
  // - 동일 stage 반복 제한 + 동일 transition 반복 제한을 걸어 "딱 멈추게" 만든다
  const MAX_STEPS = 80;
  const MAX_SAME_STAGE_REPEAT = 6;      // 같은 stage에서 의미 없이 반복되는 경우 Stop
  const MAX_SAME_TRANSITION_REPEAT = 4; // 같은 (A->B) 전이가 반복되면 Stop

  // ✅ 시나리오는 public/context.json 내용만 바꾼다
  //    따라서 "merge" 하지 말고, 매번 "replace" 로 최신을 반영해야 함.
  const ctxRef = useRef<Record<string, any>>({ ...DEFAULT_CTX });

  // history는 서버 RuleEngine의 Type2(이력 기반) 판정에 사용됨
  const historyRef = useRef<any[]>([]);

  // 루프 방지용 로컬 메타
  const sameStageRepeatRef = useRef<number>(0);
  const lastStageRef = useRef<Stage>("request");
  const lastTransitionRef = useRef<string>("");
  const sameTransitionRepeatRef = useRef<number>(0);

  // ✅ 로그 라인에 "구조화된 prefix"를 넣어 사람이 읽기 쉽게
  const pushLog = useCallback((s: string) => {
    setLog((prev) => [...prev.slice(-180), s]); // 조금 더 넉넉히
  }, []);

  const nodes: Node[] = useMemo(
    () => [
      { id: "request", position: { x: 0, y: 0 }, data: { label: "Request" } },
      { id: "approval_review", position: { x: 220, y: 0 }, data: { label: "Approval Review" } },
      { id: "approval_done", position: { x: 440, y: 0 }, data: { label: "Approval Done" } },

      { id: "contract", position: { x: 660, y: 0 }, data: { label: "Contract" } },
      { id: "po_hold", position: { x: 660, y: 120 }, data: { label: "PO Hold" } },
      { id: "po", position: { x: 880, y: 0 }, data: { label: "PO" } },

      { id: "vendor", position: { x: 1100, y: 0 }, data: { label: "Vendor" } },
      { id: "receiving", position: { x: 1320, y: 0 }, data: { label: "Receiving" } },
      { id: "gr", position: { x: 1540, y: 0 }, data: { label: "GR" } },

      { id: "invoice", position: { x: 1760, y: 0 }, data: { label: "Invoice" } },
      { id: "match_3way", position: { x: 1980, y: 0 }, data: { label: "3-Way Match" } },
      { id: "billing_ok", position: { x: 2200, y: 0 }, data: { label: "Billing OK" } },
      { id: "mismatch_fix", position: { x: 1980, y: 120 }, data: { label: "Mismatch Fix" } },

      { id: "payment", position: { x: 2420, y: 0 }, data: { label: "Payment" } },
      { id: "done", position: { x: 2640, y: 0 }, data: { label: "Done" } },
    ],
    []
  );

  const edges: Edge[] = useMemo(
    () => [
      { id: "e1", source: "request", target: "approval_review" },
      { id: "e2", source: "approval_review", target: "approval_done" },

      // ✅ request_fix 제거: approval_review에서 request로 되돌아가는 edge는 두지 않음
      // (ASK/HOLD/BLOCK 상황에서는 same-stage stop 정책으로 "멈춤"이 기본)

      { id: "e5", source: "approval_done", target: "contract" },
      { id: "e6", source: "contract", target: "po" },
      { id: "e7", source: "contract", target: "po_hold" },
      { id: "e8", source: "po_hold", target: "approval_review" },

      { id: "e9", source: "po", target: "vendor" },
      { id: "e10", source: "vendor", target: "receiving" },
      { id: "e11", source: "receiving", target: "gr" },

      { id: "e12", source: "gr", target: "invoice" },
      { id: "e13", source: "invoice", target: "match_3way" },
      { id: "e14", source: "match_3way", target: "billing_ok" },
      { id: "e15", source: "match_3way", target: "mismatch_fix" },
      { id: "e16", source: "mismatch_fix", target: "contract" },

      { id: "e17", source: "billing_ok", target: "payment" },
      { id: "e18", source: "payment", target: "done" },
    ],
    []
  );

  const replaceContext = useCallback(
    (j: Record<string, any>) => {
      // ✅ 기본키는 유지 + context.json 내용으로 덮어쓰기
      // ✅ merge가 아니라 replace(초기화)라서 이전 시나리오 찌꺼기 방지
      ctxRef.current = { ...DEFAULT_CTX, ...j };
      setCtxLoaded(true);

      const keys = Object.keys(j);
      const loadedAt = new Date().toLocaleTimeString();
      setCtxInfo({ loadedAt, keys });

      pushLog("✅ /context.json 로드 완료 (replace)");
      pushLog(`   ↳ loaded keys: ${keys.join(", ") || "(none)"}`);
      pushLog(`   ↳ loaded_at: ${loadedAt}`);
    },
    [pushLog]
  );

  const loadContextFromPublicJson = useCallback(async () => {
    // ✅ 캐시 방지: no-store + cache-busting query
    const url = `/context.json?t=${Date.now()}`;
    const res = await fetch(url, { cache: "no-store" });
    if (!res.ok) {
      const text = await res.text();
      throw new Error(`Failed to load ${url}: ${res.status} ${text}`);
    }

    const j = (await res.json()) as Record<string, any>;
    replaceContext(j);
  }, [replaceContext]);

  // ----------------------------
  // Backend API
  // ----------------------------
  const startRun = async (): Promise<string> => {
    const res = await fetch("/api/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode: "single" }),
    });

    if (!res.ok) {
      const text = await res.text();
      throw new Error(`startRun failed: ${res.status} ${text}`);
    }

    const j = await res.json();
    return j.run_id;
  };

  const callAgentStep = async (stage: Stage): Promise<AgentStepResponse> => {
    const rid = runIdRef.current;
    if (!rid) throw new Error("run_id is null. startRun() did not complete yet.");

    const res = await fetch("/agent/step", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        run_id: rid,
        current_stage: stage,
        context: ctxRef.current,
        policy_text: policyText ?? "",
        history: historyRef.current.slice(-12),
      }),
    });

    if (!res.ok) {
      const text = await res.text();
      throw new Error(`agent/step failed: ${res.status} ${text}`);
    }

    return res.json();
  };

  // ----------------------------
  // Human-readable log helpers
  // ----------------------------
  const fmtType = (n?: number) => {
    if (n === 0) return "Type-0(즉시 Stop/차단)";
    if (n === 1) return "Type-1(단건/규칙 기반)";
    if (n === 2) return "Type-2(누적/이력 기반)";
    if (n === undefined || n === null) return "Type-?(unknown)";
    return `Type-${n}`;
  };

  const extractStopKind = (resp: AgentStepResponse): "PROCEED" | "ASK" | "HOLD" | "BLOCK" => {
    // 현재 백엔드는 decision.reason에 decision_type을 넣어주고 있음(ASK/HOLD/BLOCK/PROCEED)
    const r = (resp.decision?.reason ?? "").toUpperCase();
    if (r === "ASK" || r === "HOLD" || r === "BLOCK" || r === "PROCEED") return r as any;

    // fallback: action type 기반
    const a0 = resp.actions?.[0]?.type?.toLowerCase?.() ?? "";
    if (a0 === "ask") return "ASK";
    if (a0 === "hold") return "HOLD";
    if (a0 === "block") return "BLOCK";
    return "PROCEED";
  };

  // ----------------------------
  // Run loop
  // ----------------------------
  const runAgent = useCallback(async () => {
    if (running) return;

    try {
      setRunning(true);
      setLog([]);
      setActiveNodeId("request");

      // 루프 방지 카운터 초기화
      sameStageRepeatRef.current = 0;
      lastStageRef.current = "request";
      lastTransitionRef.current = "";
      sameTransitionRepeatRef.current = 0;

      // ✅ Run 시작 시점마다 context.json을 "항상 다시 로드"
      await loadContextFromPublicJson();

      // ✅ run 시작할 때마다 history도 새로 시작
      historyRef.current = [];

      const rid = await startRun();
      setRunId(rid);
      runIdRef.current = rid;

      pushLog(`🤖 Run started: ${rid}`);
      pushLog(`🧾 policy_text len=${(policyText ?? "").length}`);
      if (ctxInfo) pushLog(`🧩 ctx loaded_at=${ctxInfo.loadedAt} keys=${ctxInfo.keys.length}`);

      let stage: Stage = "request";

      for (let step = 0; step < MAX_STEPS; step++) {
        await sleep(420);

        const resp = await callAgentStep(stage);

        // ✅ history는 서버 Type2 판정 + 프론트 검증에 사용
        historyRef.current.push({
          current_stage: resp.current_stage,
          next_stage: resp.next_stage,
          reason: resp.reason,
          decision: resp.decision,
          llm_debug: resp.llm_debug,
          actions: resp.actions,
        });

        // ------------------------------------------
        // ✅ 사람이 검증 가능한 로그(핵심)
        // ------------------------------------------
        const stopKind = extractStopKind(resp);
        const typeSelected = resp.decision?.type_selected;
        const typeReason = resp.decision?.type_reason;
        const hitsCount = resp.decision?.hits_count;
        const policyHit = resp.decision?.policy_hit;

        pushLog(`🧠 [${resp.current_stage} → ${resp.next_stage}]`);
        pushLog(
          `   🧾 decision=${stopKind} / ${fmtType(typeSelected)} / hits=${hitsCount ?? "?"} / policy_hit=${policyHit ?? "?"}`
        );
        if (typeReason) pushLog(`   🧠 type_reason: ${typeReason}`);
        pushLog(`   이유: ${resp.reason}`);

        // evidence는 길어질 수 있으니, "핵심 + 접기"
        if (resp.decision?.evidence?.length) {
          const ev = resp.decision.evidence;
          const head = ev.slice(0, 10).join(" | ");
          pushLog(`   📌 evidence(top10): ${head}${ev.length > 10 ? ` | ...(+${ev.length - 10})` : ""}`);
        }

        if (resp.llm_debug) {
          const d = resp.llm_debug;
          pushLog(
            `   🔎 llm_debug: used_llm=${d.used_llm ? "true" : "false"} model=${d.model ?? "null"} response_id=${d.response_id ?? "null"} note=${d.note ?? ""}`
          );
          if (d.error) pushLog(`   ⚠️ llm_error: ${d.error}`);
        }

        if (resp.actions?.length) {
          for (const a of resp.actions) {
            const fields = a.fields ?? a.fields_needed;
            const fieldsText = fields?.length ? ` (필요: ${fields.join(", ")})` : "";
            pushLog(`   👉 Action: ${a.type} ${a.message ?? ""}${fieldsText}`);
          }
        }

        // ------------------------------------------
        // ✅ "실패(거절/이상) 케이스는 그 지점에서 딱 멈추게"
        // - ASK/HOLD/BLOCK이면 기본적으로 "Stop"
        // - 단, 화면 데모상 next_stage가 달라서 진행되는 경우는 계속 진행 가능
        // ------------------------------------------
        const transitionKey = `${resp.current_stage}->${resp.next_stage}`;

        // 같은 stage 반복 감지
        if (resp.next_stage === stage) {
          sameStageRepeatRef.current += 1;
        } else {
          sameStageRepeatRef.current = 0;
        }

        // 같은 전이 반복 감지
        if (transitionKey === lastTransitionRef.current) {
          sameTransitionRepeatRef.current += 1;
        } else {
          sameTransitionRepeatRef.current = 0;
          lastTransitionRef.current = transitionKey;
        }

        // 1) 서버가 "멈춤 계열" 결정을 내렸고, stage도 유지되는 경우 => 즉시 Stop
        if ((stopKind === "ASK" || stopKind === "HOLD" || stopKind === "BLOCK") && resp.next_stage === stage) {
          pushLog(`🛑 STOP: decision=${stopKind} (same stage hold)`);
          pushLog(`   ↳ 이 지점에서 입력 보완/검증이 필요합니다. (루프 방지)`);
          break;
        }

        // 2) 루프 방지: 같은 stage 반복/같은 transition 반복이 임계치 초과하면 Stop
        if (sameStageRepeatRef.current >= MAX_SAME_STAGE_REPEAT) {
          pushLog(`🛑 STOP: same stage repeated >= ${MAX_SAME_STAGE_REPEAT} (stage=${stage})`);
          pushLog(`   ↳ 로그 폭발/무한루프 방지. 시나리오/룰/컨텍스트를 점검하세요.`);
          break;
        }
        if (sameTransitionRepeatRef.current >= MAX_SAME_TRANSITION_REPEAT) {
          pushLog(`🛑 STOP: same transition repeated >= ${MAX_SAME_TRANSITION_REPEAT} (${transitionKey})`);
          pushLog(`   ↳ 로그 폭발/무한루프 방지. edge/hold_stage를 점검하세요.`);
          break;
        }

        // ------------------------------------------
        // State update
        // ------------------------------------------
        stage = resp.next_stage;
        setActiveNodeId(stage);

        if (resp.updated_context) {
          ctxRef.current = { ...ctxRef.current, ...resp.updated_context };
        }

        if (stage === "done") break;
      }

      pushLog("🧾 Run finished");
    } catch (e: any) {
      pushLog(`❌ ERROR: ${e?.message ?? String(e)}`);
      console.error(e);
    } finally {
      setRunning(false);
    }
  }, [ctxInfo, loadContextFromPublicJson, policyText, pushLog, running]);

  const resetDemo = useCallback(() => {
    setActiveNodeId("request");
    setLog([]);
    setRunning(false);

    setRunId(null);
    runIdRef.current = null;

    setCtxLoaded(false);
    setCtxInfo(null);

    setPolicyText("");
    historyRef.current = [];

    sameStageRepeatRef.current = 0;
    lastStageRef.current = "request";
    lastTransitionRef.current = "";
    sameTransitionRepeatRef.current = 0;

    // ✅ reset은 기본값으로만 초기화 (다시 Load ctx 누르면 파일 내용 반영됨)
    ctxRef.current = { ...DEFAULT_CTX };
  }, []);

  const panelBase: React.CSSProperties = {
    zIndex: 1000,
    borderRadius: 12,
    border: "1px solid rgba(255,255,255,0.12)",
    background: "rgba(0,0,0,0.55)",
    color: "white",
    backdropFilter: "blur(6px)",
    boxShadow: "0 6px 22px rgba(0,0,0,0.35)",
  };

  const buttonStyle: React.CSSProperties = {
    padding: "9px 10px",
    borderRadius: 10,
    border: "1px solid rgba(255,255,255,0.15)",
    background: "rgba(0,0,0,0.35)",
    color: "white",
    cursor: "pointer",
    fontSize: 13,
    lineHeight: 1,
    userSelect: "none",
  };

  return (
    <div style={{ width: "100vw", height: "100vh", position: "relative", overflow: "hidden" }}>
      <ReactFlow nodes={nodes} edges={edges} fitView>
        <Background />
        <Controls />
        <MiniMap />
      </ReactFlow>

      <AgentOverlay nodeId={activeNodeId} src={agentSrc} size={72} />

      <div style={{ position: "absolute", left: 12, top: 12, display: "flex", gap: 8, zIndex: 1100 }}>
        <button onClick={runAgent} disabled={running} style={{ ...buttonStyle, opacity: running ? 0.6 : 1 }}>
          {running ? "Running..." : "Run"}
        </button>

        <button onClick={resetDemo} style={buttonStyle}>
          Reset
        </button>

        {/* ✅ context.json을 바꿔서 시나리오 돌릴 거라면, 이 버튼만 누르면 됨 */}
        <button
          onClick={async () => {
            try {
              await loadContextFromPublicJson();
            } catch (e: any) {
              pushLog(`❌ context load error: ${e?.message ?? String(e)}`);
            }
          }}
          style={{
            ...buttonStyle,
            background: ctxLoaded ? "rgba(0,120,0,0.35)" : "rgba(0,0,0,0.35)",
          }}
          title="public/context.json을 다시 읽어옵니다 (replace)"
        >
          {ctxLoaded ? "Context OK (Reload)" : "Load ctx"}
        </button>

        <button onClick={() => setPolicyCollapsed((v) => !v)} style={buttonStyle} title="Policy panel toggle">
          Policy {policyCollapsed ? "▸" : "▾"}
        </button>

        <button onClick={() => setLogCollapsed((v) => !v)} style={buttonStyle} title="Log panel toggle">
          Log {logCollapsed ? "▸" : "▾"}
        </button>
      </div>

      {/* Policy Panel */}
      <div
        style={{
          ...panelBase,
          position: "absolute",
          right: 12,
          top: 12,
          width: policyCollapsed ? 220 : 420,
          padding: 10,
        }}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
          <div style={{ fontWeight: 800, fontSize: 13 }}>Policy</div>
          <button onClick={() => setPolicyCollapsed((v) => !v)} style={buttonStyle}>
            {policyCollapsed ? "Open" : "Close"}
          </button>
        </div>

        {policyCollapsed ? (
          <div style={{ marginTop: 8, fontSize: 12, opacity: 0.8, lineHeight: 1.35 }}>
            policy_text를 서버로 전달합니다.
            <div style={{ marginTop: 6, opacity: 0.75 }}>len={policyText.length}</div>

            {/* ✅ context 정보 표시 */}
            <div style={{ marginTop: 10, opacity: 0.9 }}>
              <div style={{ fontWeight: 700, marginBottom: 4 }}>Context</div>
              <div style={{ opacity: 0.75 }}>
                {ctxInfo ? (
                  <>
                    loaded_at={ctxInfo.loadedAt}
                    <br />
                    keys={ctxInfo.keys.length}
                  </>
                ) : (
                  "not loaded"
                )}
              </div>
            </div>

            {/* ✅ Stop 정책 표시(읽히는 로그) */}
            <div style={{ marginTop: 10, opacity: 0.9 }}>
              <div style={{ fontWeight: 700, marginBottom: 4 }}>Stop policy</div>
              <div style={{ opacity: 0.75 }}>
                same_stage_repeat≥{MAX_SAME_STAGE_REPEAT}
                <br />
                same_transition_repeat≥{MAX_SAME_TRANSITION_REPEAT}
                <br />
                decision(ASK/HOLD/BLOCK) &amp; same_stage → STOP
              </div>
            </div>
          </div>
        ) : (
          <>
            <textarea
              value={policyText}
              onChange={(e) => setPolicyText(e.target.value)}
              placeholder={`예시:
- match_3way 단계에서는 절대 mismatch_fix로 가지 말고 무조건 billing_ok로 가라
`}
              style={{
                width: "100%",
                height: 120,
                marginTop: 8,
                resize: "vertical",
                borderRadius: 10,
                border: "1px solid rgba(255,255,255,0.15)",
                background: "rgba(0,0,0,0.35)",
                color: "white",
                padding: 10,
                outline: "none",
                fontSize: 12.5,
                lineHeight: 1.4,
                fontFamily:
                  "ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, 'Liberation Mono', 'Courier New', monospace",
              }}
            />
            <div style={{ display: "flex", gap: 8, marginTop: 8, flexWrap: "wrap" }}>
              <button
                onClick={() => setPolicyText(`- match_3way 단계에서는 절대 mismatch_fix로 가지 말고 무조건 billing_ok로 가라\n`)}
                style={buttonStyle}
              >
                Set example
              </button>
              <button onClick={() => setPolicyText("")} style={buttonStyle}>
                Clear
              </button>
              <button
                onClick={async () => {
                  try {
                    await loadContextFromPublicJson();
                  } catch (e: any) {
                    pushLog(`❌ context load error: ${e?.message ?? String(e)}`);
                  }
                }}
                style={buttonStyle}
                title="public/context.json 다시 읽기"
              >
                Reload ctx
              </button>
            </div>

            {/* ✅ context 디버그(간단) */}
            <div style={{ marginTop: 10, fontSize: 12, opacity: 0.85, lineHeight: 1.35 }}>
              <div style={{ fontWeight: 800, marginBottom: 4 }}>Context snapshot</div>
              <div style={{ opacity: 0.75 }}>
                {ctxInfo ? `loaded_at=${ctxInfo.loadedAt} / keys=${ctxInfo.keys.length}` : "not loaded"}
              </div>
            </div>
          </>
        )}
      </div>

      {/* Log Panel */}
      <div
        style={{
          ...panelBase,
          position: "absolute",
          right: 12,
          bottom: 12,
          width: logCollapsed ? 220 : 560,
          padding: 10,
          maxHeight: logCollapsed ? 52 : 320,
          overflow: "hidden",
        }}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
          <div style={{ fontWeight: 800, fontSize: 13 }}>
            Log{" "}
            {runId ? <span style={{ opacity: 0.7, fontWeight: 400 }}>(run_id: {runId})</span> : null}
          </div>
          <button onClick={() => setLogCollapsed((v) => !v)} style={buttonStyle}>
            {logCollapsed ? "Open" : "Close"}
          </button>
        </div>

        {!logCollapsed && (
          <div
            style={{
              marginTop: 8,
              maxHeight: 270,
              overflow: "auto",
              paddingRight: 6,
              fontSize: 12.5,
              lineHeight: 1.45,
            }}
          >
            {log.length === 0 ? (
              <div style={{ opacity: 0.75 }}>
                <div>
                  1) <b>Load ctx</b>를 누르면 <b>/public/context.json</b>을 다시 읽습니다.
                </div>
                <div>
                  2) <b>Run</b>을 누르면 시작 시점에 context.json을 <b>항상 다시 로드</b>해서 시나리오가 즉시 반영됩니다.
                </div>
                <div style={{ marginTop: 6 }}>
                  3) ASK/HOLD/BLOCK + same_stage면 <b>즉시 STOP</b> (루프 방지)
                </div>
              </div>
            ) : (
              log.map((x, i) => (
                <div key={i} style={{ opacity: 0.95, whiteSpace: "pre-wrap" }}>
                  {x}
                </div>
              ))
            )}
          </div>
        )}
      </div>
    </div>
  );
}

export default function App() {
  return (
    <ReactFlowProvider>
      <AppInner />
    </ReactFlowProvider>
  );
}
