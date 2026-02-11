import { useEffect, useState } from "react";

export function AuditPanel({ runId }: { runId: string }) {
  const [events, setEvents] = useState<any[]>([]);

  useEffect(() => {
    fetch(`/api/audit/runs/${runId}`)
      .then(r => r.json())
      .then(d => setEvents(d.events ?? []));
  }, [runId]);

  return (
    <div style={{ padding: 12, borderLeft: "1px solid #ddd", width: 420, overflow: "auto" }}>
      <h3>Audit Trail</h3>
      {events.map((e, i) => (
        <div key={i} style={{ marginBottom: 10 }}>
          <div><b>{e.event_type}</b> / stage={e.stage}</div>
          {e.decision && <div>decision: {e.decision}</div>}
          {e.tool && <div>tool: {e.tool.name}</div>}
          <pre style={{ fontSize: 12, whiteSpace: "pre-wrap" }}>{JSON.stringify(e, null, 2)}</pre>
        </div>
      ))}
    </div>
  );
}
