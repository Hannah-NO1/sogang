// frontend/src/components/AgentOverlay.tsx
import React, { useCallback, useRef } from "react";
import { useStore } from "reactflow";

// ── 상수 ──────────────────────────────────────────────────────────────

/**
 * stage → 에이전트 이미지 경로 매핑
 * - request / receiving / gr  → Request Agent  (직원: 요청 + 물품 수령)
 * - approval_*                → Approval Agent (승인 권한자)
 * - contract / po / vendor    → Buyer Agent    (구매 담당자)
 * - invoice ~ payment         → Payable Agent  (회계/지급)
 * - done                      → Audit Agent    (독립 감사인)
 *
 * 파일명이 다를 경우 이 맵만 수정하면 됩니다.
 */
const STAGE_AGENT_IMAGE: Record<string, string> = {
  // Request Agent — 직원 (요청 + 물품 확인)
  "request":         "/agents/요청_에이전트.png",
  "receiving":       "/agents/요청_에이전트.png",
  "gr":              "/agents/요청_에이전트.png",

  // Approval Agent — 승인 권한자
  "approval_review": "/agents/승인_에이전트.png",
  "approval_done":   "/agents/승인_에이전트.png",

  // Buyer Agent — 계약/발주
  "contract":        "/agents/구매_계약_에이전트.png",
  "po":              "/agents/구매_계약_에이전트.png",
  "vendor":          "/agents/구매_계약_에이전트.png",

  // Payable Agent — 청구서/지급
  "invoice":         "/agents/회계_지급_에이전트.png",
  "match_3way":      "/agents/회계_지급_에이전트.png",
  "billing_ok":      "/agents/회계_지급_에이전트.png",
  "payment":         "/agents/회계_지급_에이전트.png",

  // Audit Agent — 제3자 감사 (이미지 없으면 단일_에이전트로 대체)
  "done":            "/agents/단일_에이전트.png",
};

const FALLBACK_POS  = { x: 12, y: 12 } as const;
const DEFAULT_NODE_W = 180;
const DEFAULT_NODE_H = 44;

// ── Props ─────────────────────────────────────────────────────────────

type Props = {
  nodeId?: string | null;
  size?: number;
  /** STAGE_AGENT_IMAGE 매핑에 없는 stage일 때 사용할 기본 이미지 */
  src: string;
  /** 이미지 로드 실패 시 fallback */
  fallbackSrc?: string;
};

// ── 컴포넌트 ──────────────────────────────────────────────────────────

export default function AgentOverlay({
  nodeId,
  size = 64,
  src,
  fallbackSrc = "/agents/단일_에이전트.png",
}: Props) {
  const nodes     = useStore((s) => s.getNodes());
  const transform = useStore((s) => s.transform); // [tx, ty, zoom]

  const lastGoodPosRef = useRef<{ x: number; y: number } | null>(null);

  // ── 이미지 소스 ────────────────────────────────────────────────────
  // stage별 매핑 우선 → 없으면 prop으로 받은 src 사용
  const imgSrc = (nodeId && STAGE_AGENT_IMAGE[nodeId]) || src;

  // ── 위치 계산 ──────────────────────────────────────────────────────
  let pos: { hidden: boolean; x: number; y: number; isFallback: boolean };

  if (!nodeId) {
    pos = { hidden: true, x: 0, y: 0, isFallback: false };
  } else {
    const n = nodes.find((nd) => nd.id === nodeId);

    if (!n) {
      // 노드를 못 찾은 경우 — 마지막 좋은 위치 재사용
      const fb = lastGoodPosRef.current ?? FALLBACK_POS;
      pos = { hidden: false, x: fb.x, y: fb.y, isFallback: true };
    } else {
      const x0 = n.positionAbsolute?.x ?? n.position.x;
      const y0 = n.positionAbsolute?.y ?? n.position.y;
      const w  = (n.width  ?? 0) > 0 ? n.width!  : DEFAULT_NODE_W;
      const h  = (n.height ?? 0) > 0 ? n.height! : DEFAULT_NODE_H;

      const [tx, ty, zoom] = transform;
      const px = (x0 + w / 2) * zoom + tx - size / 2;
      const py = (y0 + h / 2) * zoom + ty - size;

      lastGoodPosRef.current = { x: px, y: py };
      pos = { hidden: false, x: px, y: py, isFallback: false };
    }
  }

  // ── fallback 이미지 핸들러 ─────────────────────────────────────────
  const handleError = useCallback(
    (e: React.SyntheticEvent<HTMLImageElement>) => {
      const el = e.currentTarget;
      if (el.src.endsWith(fallbackSrc)) return; // 무한 루프 방지
      el.src = fallbackSrc;
    },
    [fallbackSrc],
  );

  // ── 렌더 ──────────────────────────────────────────────────────────
  return (
    <div
      style={{
        position: "absolute",
        inset: 0,
        pointerEvents: "none",
        zIndex: 9999,
      }}
    >
      <img
        src={imgSrc}
        alt="agent"
        draggable={false}
        loading="eager"
        onError={handleError}
        style={{
          display:   pos.hidden ? "none" : "block",
          position:  "absolute",
          left:      pos.x,
          top:       pos.y,
          width:     size,
          height:    size,
          transform: "translate3d(0,0,0)",
          transition: "left 220ms ease, top 220ms ease",
          filter:    "drop-shadow(0 6px 14px rgba(0,0,0,0.35))",
          opacity:   pos.isFallback ? 0.75 : 1,
        }}
      />
    </div>
  );
}