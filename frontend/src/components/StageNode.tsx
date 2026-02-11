import { Handle, Position, NodeProps } from "reactflow";

export default function StageNode({ data }: NodeProps) {
  return (
    <div
      style={{
        padding: "10px 14px",
        background: "white",
        borderRadius: 6,
        border: "1px solid #e5e7eb",
        minWidth: 120,
        textAlign: "center",
        fontSize: 13,
      }}
    >
      {/* 위/아래 핸들(엣지 연결점) */}
      <Handle type="target" position={Position.Left} />
      <div style={{ fontWeight: 600 }}>{data?.label ?? "Stage"}</div>
      <Handle type="source" position={Position.Right} />
    </div>
  );
}
