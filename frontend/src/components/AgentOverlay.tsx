import React, { useMemo } from "react";
import { useStore } from "reactflow";

type Props = {
  nodeId?: string | null;
  size?: number;
  src: string;
};

export default function AgentOverlay({ nodeId, size = 64, src }: Props) {
  const nodes = useStore((s) => s.getNodes());
  const transform = useStore((s) => s.transform); // [tx, ty, zoom]

  const { hidden, x, y } = useMemo(() => {
    if (!nodeId) return { hidden: true, x: 0, y: 0 };

    const n = nodes.find((x) => x.id === nodeId);
    if (!n) return { hidden: true, x: 0, y: 0 };

    const x0 = n.positionAbsolute?.x ?? n.position.x;
    const y0 = n.positionAbsolute?.y ?? n.position.y;

    const w = n.width ?? 180;
    const h = n.height ?? 44;
    const cx = x0 + w / 2;
    const cy = y0 + h / 2;

    const [tx, ty, zoom] = transform;
    const screenX = cx * zoom + tx;
    const screenY = cy * zoom + ty;

    // 화면 좌표 기준으로 "노드 위쪽"에 위치
    const px = screenX - size / 2;
    const py = screenY - size;

    return { hidden: false, x: px, y: py };
  }, [nodeId, nodes, transform, size]);

  return (
    <div
      style={{
        position: "absolute",
        inset: 0,              // ✅ 캔버스 전체를 덮는 오버레이 레이어
        pointerEvents: "none", // ✅ 노드 드래그/줌 방해 금지
        zIndex: 9999,          // ✅ MiniMap/Background 위로
      }}
    >
      <img
        src={src}
        alt="agent"
        draggable={false}
        style={{
          display: hidden ? "none" : "block",
          position: "absolute",
          left: x,
          top: y,
          width: size,
          height: size,
          transition: "transform 220ms ease, left 220ms ease, top 220ms ease",
          filter: "drop-shadow(0 6px 14px rgba(0,0,0,0.35))",
        }}
      />
    </div>
  );
}
