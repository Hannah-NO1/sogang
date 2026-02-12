// frontend/src/components/AgentOverlay.tsx
import React, { useMemo, useRef } from "react";
import { useStore } from "reactflow";

type Props = {
  nodeId?: string | null;
  size?: number;

  /** 기본(앞단) 에이전트 이미지 */
  src: string;

  /** 선택: 뒷단(invoice~done) 에이전트 이미지 */
  backofficeSrc?: string;

  /** 선택: src가 깨졌을 때 대체할 fallback */
  fallbackSrc?: string;
};

type Pos = { hidden: boolean; x: number; y: number; usedFallbackPos: boolean; stage?: string };

export default function AgentOverlay({
  nodeId,
  size = 64,
  src,
  backofficeSrc,
  fallbackSrc = "/agents/단일_에이전트.png",
}: Props) {
  const nodes = useStore((s) => s.getNodes());
  const transform = useStore((s) => s.transform); // [tx, ty, zoom]

  // ✅ "노드를 못 찾는 순간"에도 사라지지 않게 마지막 좌표 유지
  const lastGoodPosRef = useRef<{ x: number; y: number } | null>(null);

  // ✅ 뒷구간은 다른 에이전트로 "보이게"
  const backofficeStages = useMemo(
    () => new Set(["invoice", "match_3way", "billing_ok", "payment", "done"]),
    []
  );

  const imgSrc = useMemo(() => {
    if (nodeId && backofficeStages.has(nodeId) && backofficeSrc) return backofficeSrc;
    return src;
  }, [nodeId, src, backofficeSrc, backofficeStages]);

  const pos: Pos = useMemo(() => {
    if (!nodeId) {
      return { hidden: true, x: 0, y: 0, usedFallbackPos: false };
    }

    const n = nodes.find((x) => x.id === nodeId);

    // ✅ 노드를 못 찾는 경우: 마지막 위치가 있으면 그 위치 유지(=중간에 안 사라짐)
    if (!n) {
      if (lastGoodPosRef.current) {
        return {
          hidden: false,
          x: lastGoodPosRef.current.x,
          y: lastGoodPosRef.current.y,
          usedFallbackPos: true,
          stage: nodeId,
        };
      }
      // 마지막 위치도 없으면 좌상단에라도 표시(디버그/가시성)
      return { hidden: false, x: 12, y: 12, usedFallbackPos: true, stage: nodeId };
    }

    const x0 = n.positionAbsolute?.x ?? n.position.x;
    const y0 = n.positionAbsolute?.y ?? n.position.y;

    // width/height가 아직 0/undefined일 수 있어 안전값 부여
    const w = (typeof n.width === "number" && n.width > 0 ? n.width : 180);
    const h = (typeof n.height === "number" && n.height > 0 ? n.height : 44);

    const cx = x0 + w / 2;
    const cy = y0 + h / 2;

    const [tx, ty, zoom] = transform;
    const screenX = cx * zoom + tx;
    const screenY = cy * zoom + ty;

    // 노드 위쪽 중앙에 배치
    const px = screenX - size / 2;
    const py = screenY - size;

    // ✅ last good position 저장
    lastGoodPosRef.current = { x: px, y: py };

    return { hidden: false, x: px, y: py, usedFallbackPos: false, stage: nodeId };
  }, [nodeId, nodes, transform, size]);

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
        onError={(e) => {
          // ✅ 이미지가 깨지면 fallback으로 교체
          const el = e.currentTarget as HTMLImageElement;
          if (el.src.includes(fallbackSrc)) return; // 무한 루프 방지
          el.src = fallbackSrc;
        }}
        style={{
          display: pos.hidden ? "none" : "block",
          position: "absolute",
          left: pos.x,
          top: pos.y,
          width: size,
          height: size,

          // ✅ transform GPU 힌트 (렌더 안정화)
          transform: "translate3d(0,0,0)",
          transition: "left 220ms ease, top 220ms ease",
          filter: "drop-shadow(0 6px 14px rgba(0,0,0,0.35))",

          // ✅ 노드를 못 찾은 fallback 상태면 살짝 투명 (티 나게)
          opacity: pos.usedFallbackPos ? 0.75 : 1,
        }}
      />
    </div>
  );
}
