"use client";

import { useEffect, useMemo, useRef, useState } from "react";

type Step = {
  stepKey: string;
  status: string;
  input: Record<string, unknown> | null;
  output: Record<string, unknown> | null;
  done: boolean;
  attempts: number;
  fail_reason: string | null;
};
type RunView = { status: string; steps: Step[] };

// Lightweight step shape from the workflow definition, for the DAG.
type DagStep = {
  stepKey: string;
  unitId: string;
  unitType: string;
  humanInvolved: boolean;
  dependsOn: string[];
};

type Msg =
  | { id: number; role: "user"; text: string; file?: string }
  | { id: number; role: "status"; text: string }
  | { id: number; role: "assistant"; steps: Step[]; status: string };

// distribute Omit over the union so excess-property checks stay per-variant
type DistOmit<T, K extends keyof T> = T extends unknown ? Omit<T, K> : never;
type MsgInput = DistOmit<Msg, "id">;

export default function SessionPage({ params }: { params: { id: string } }) {
  const sessionId = params.id;
  const [workflowId, setWorkflowId] = useState<string>("");
  const [title, setTitle] = useState<string>("");
  const [wfName, setWfName] = useState<string>("");
  const [dagSteps, setDagSteps] = useState<DagStep[]>([]);
  const [stepStatus, setStepStatus] = useState<Record<string, string>>({});
  const [subAgentStatus, setSubAgentStatus] = useState<Record<string, {status: string, detail: string}>>({});
  // Minimum display time for sub-agent "running" state so the animation is visible
  const saTimers = useRef<Record<string, { queued: {status: string, detail: string} | null; lastRunning: number }>>({});
  const SA_MIN_DISPLAY_MS = 600;

  function queueSubAgentUpdate(agent: string, status: string, detail: string) {
    const now = Date.now();
    const entry = saTimers.current[agent] ?? { queued: null, lastRunning: 0 };
    saTimers.current[agent] = entry;

    if (status === "running") {
      // Always apply "running" immediately so animation starts
      entry.lastRunning = now;
      entry.queued = null;
      setSubAgentStatus((m) => ({ ...m, [agent]: { status, detail } }));
      return;
    }

    // For non-running statuses, ensure minimum display time for the running state
    const elapsed = now - entry.lastRunning;
    if (entry.lastRunning > 0 && elapsed < SA_MIN_DISPLAY_MS) {
      // Queue the update to fire after remaining time
      entry.queued = { status, detail };
      const remaining = SA_MIN_DISPLAY_MS - elapsed;
      setTimeout(() => {
        const cur = saTimers.current[agent];
        if (cur?.queued) {
          setSubAgentStatus((m) => ({ ...m, [agent]: cur.queued! }));
          cur.queued = null;
          cur.lastRunning = 0;
        }
      }, remaining);
    } else {
      entry.queued = null;
      entry.lastRunning = 0;
      setSubAgentStatus((m) => ({ ...m, [agent]: { status, detail } }));
    }
  }
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [text, setText] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [running, setRunning] = useState(false);
  const [runId, setRunId] = useState<string | null>(null);
  const [pausedStep, setPausedStep] = useState<string | null>(null);
  const [stepOutputs, setStepOutputs] = useState<Record<string, unknown>>({});

  const esRef = useRef<EventSource | null>(null);
  const idRef = useRef(0);
  const chatRef = useRef<HTMLDivElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  // Load session meta, workflow steps (for the DAG), and past-run history.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const s = await fetch(`/api/sessions/${sessionId}`, { cache: "no-store" }).then((r) => r.json());
        if (cancelled || !s?.session) return;
        const wfId = s.session.workflowId as string;
        setWorkflowId(wfId);
        setTitle(s.session.title ?? "Session");
        setWfName(s.workflowName ?? wfId);

        const wf = await fetch(`/api/workflows/${wfId}`, { cache: "no-store" }).then((r) => r.json());
        if (!cancelled && Array.isArray(wf?.steps)) {
          setDagSteps(
            wf.steps.map((st: Record<string, unknown>) => ({
              stepKey: String(st.stepKey),
              unitId: String(st.unitId),
              unitType: String(st.unitType),
              humanInvolved: Boolean(st.humanInvolved),
              dependsOn: Array.isArray(st.dependsOn) ? (st.dependsOn as string[]) : [],
            })),
          );
        }

        await reconstruct(cancelled);
      } catch {
        /* ignore load errors */
      }
    })();
    return () => {
      cancelled = true;
      esRef.current?.close();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId]);

  useEffect(() => {
    // autoscroll to newest message
    chatRef.current?.scrollTo({ top: chatRef.current.scrollHeight });
  }, [msgs]);

  // Rebuild the chat from this session's persisted runs. For each run, show the
  // user input, then fetch its step detail from the orchestrator. If a run is
  // still running, reattach its live stream.
  async function reconstruct(cancelled: boolean) {
    const runs: {
      orchestratorRunId: string;
      input: Record<string, unknown> | null;
      status: string;
    }[] = await fetch(`/api/sessions/${sessionId}/runs`, { cache: "no-store" }).then((r) => r.json());
    if (cancelled || !Array.isArray(runs)) return;

    let lastStatus: Record<string, string> = {};
    for (const run of runs) {
      const inp = run.input ?? {};
      const req = typeof inp.request === "string" ? inp.request : "(no text)";
      const f = typeof inp.file === "string" ? inp.file : undefined;
      push({ role: "user", text: req || "(no text)", file: f });

      // The web DB's workflow_runs.status is only ever "running" (never updated
      // after the run ends). The orchestrator is the source of truth, so read the
      // live status from GET /runs/{id} and branch on THAT, not run.status.
      let data: RunView;
      try {
        data = (await fetch(`/api/runs/${run.orchestratorRunId}`, { cache: "no-store" }).then((r) =>
          r.json(),
        )) as RunView;
      } catch {
        pushStatus(`failed to load run ${run.orchestratorRunId}`);
        continue;
      }

      lastStatus = {};
      for (const st of data.steps ?? []) lastStatus[st.stepKey] = st.status;

      if (data.status === "running" || data.status === "paused_for_human") {
        setRunning(true);
        setRunId(run.orchestratorRunId);
        if (data.status === "paused_for_human") {
          // steps run strictly in order, so the pause point is the last done step
          const done = (data.steps ?? []).filter((s) => s.status === "done");
          const last = done[done.length - 1];
          if (last) {
            setPausedStep(last.stepKey);
            if (last.output != null) {
              setStepOutputs((m) => ({ ...m, [last.stepKey]: last.output }));
            }
          }
          pushStatus("resuming (paused for human review)");
        } else {
          pushStatus("resuming live run");
        }
        startSSE(run.orchestratorRunId);
      } else {
        push({ role: "assistant", steps: data.steps ?? [], status: data.status });
      }
    }
    if (!cancelled && Object.keys(lastStatus).length) setStepStatus(lastStatus);
  }

  function push(m: MsgInput) {
    setMsgs((prev) => [...prev, { ...m, id: ++idRef.current } as Msg]);
  }
  function pushStatus(t: string) {
    push({ role: "status", text: t });
  }

  function startSSE(id: string) {
    esRef.current?.close();
    const es = new EventSource(`/api/runs/${id}/events`);
    esRef.current = es;
    es.onmessage = (ev) => {
      let e: Record<string, unknown>;
      try {
        e = JSON.parse(ev.data);
      } catch {
        return;
      }
      const type = e.type as string;
      if (type === "snapshot") {
        // Baseline sent on (re)subscribe. Essential when reattaching to a run
        // that already finished while this page was unmounted: the terminal
        // run_status event fired before we subscribed, so the snapshot is the
        // only signal it is done.
        const snapSteps = e.steps as Record<string, string> | undefined;
        if (snapSteps) setStepStatus((m) => ({ ...m, ...snapSteps }));
        const snapStatus = e.status as string;
        if (snapStatus === "done" || snapStatus === "failed") {
          es.close();
          finalize(id, snapStatus);
        }
        return;
      }
      if (type === "step_status") {
        const k = e.stepKey as string;
        const st = e.status as string;
        setStepStatus((m) => ({ ...m, [k]: st }));
        const fr = e.fail_reason ? ` (${e.fail_reason})` : "";
        pushStatus(`${k} -> ${st}${fr}`);
        if (st === "done" && e.output !== undefined) {
          setStepOutputs((m) => ({ ...m, [k]: e.output }));
        }
      } else if (type === "step_progress") {
        // live sub-step narration from long-running units (ui_navigator):
        // keeps a multi-minute navigation visibly alive in the chat
        pushStatus(`${e.stepKey}: ${e.detail}`);
      } else if (type === "step_reask") {
        setStepStatus((m) => ({ ...m, [e.stepKey as string]: "running" }));
        pushStatus(`${e.stepKey} -> re-ask (attempt ${e.attempt})`);
      } else if (type === "sub_agent_status") {
        queueSubAgentUpdate(e.subAgent as string, e.status as string, (e.detail as string) || "");
      } else if (type === "run_status") {
        const status = e.status as string;
        if (status === "paused_for_human") {
          const ps = (e.pausedStep as string) ?? null;
          setPausedStep(ps);
          if (ps) setStepStatus((m) => ({ ...m, [ps]: "paused_for_human" }));
          pushStatus(`paused for human review: ${e.pausedStep}`);
        } else if (status === "running") {
          setPausedStep(null);
        } else if (status === "done" || status === "failed") {
          es.close();
          finalize(id, status);
        }
      }
    };
    es.onerror = () => { /* browser auto-reconnects */ };
  }

  async function finalize(id: string, status: string) {
    try {
      const r = await fetch(`/api/runs/${id}`, { cache: "no-store" });
      const data = (await r.json()) as RunView;
      push({ role: "assistant", steps: data.steps ?? [], status });
      const fin: Record<string, string> = {};
      for (const st of data.steps ?? []) fin[st.stepKey] = st.status;
      setStepStatus(fin);
    } catch {
      pushStatus("failed to load final result");
    } finally {
      setRunning(false);
      setRunId(null);
      setPausedStep(null);
    }
  }

  async function send() {
    if (running) return;
    const t = text.trim();
    if (!t && !file) return;

    let msgText = t || (file ? `Running Test Suite: ${file.name}` : "(no text)");
    push({ role: "user", text: msgText, file: file?.name });
    
    const input: Record<string, unknown> = { request: t };
    if (file) {
      input.file = file.name;
      input.fileSize = file.size;
      try {
        input.file_b64 = await readB64(file);
      } catch {
        pushStatus("failed to read attached file");
        setRunning(false);
        return;
      }
    }
    setText("");
    setFile(null);
    if (fileInputRef.current) fileInputRef.current.value = "";
    setStepOutputs({});
    setStepStatus({});
    setSubAgentStatus({});
    setRunning(true);

    try {
      const r = await fetch("/api/runs", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ workflowId, sessionId, input }),
      });
      const d = await r.json();
      if (!r.ok) {
        pushStatus(`run failed: ${d.error ?? r.status} ${d.detail ?? ""}`);
        setRunning(false);
        return;
      }
      setRunId(d.runId);
      pushStatus("workflow started");
      startSSE(d.runId);
    } catch {
      pushStatus("network error starting run");
      setRunning(false);
    }
  }

  async function resume() {
    if (!runId) return;
    pushStatus("continue -> resuming");
    setPausedStep(null);
    await fetch(`/api/runs/${runId}/resume`, { method: "POST" });
  }

  function onKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  }

  return (
    <div>
      <h1>
        {title || "Session"}{" "}
        {wfName && <span className="muted" style={{ fontSize: 13 }}>({wfName})</span>}{" "}
        {running && <span className="badge running">running</span>}
        {pausedStep && <span className="badge paused_for_human">paused</span>}
      </h1>
      <p className="muted">
        Type a message and/or attach a file, then press Enter to start the
        workflow. Steps stream in below and light up in the diagram on the right.
      </p>

      <div className="session-grid">
        <div className="card" style={{ padding: 0, overflow: 'hidden', background: '#000', display: 'flex', flexDirection: 'column', resize: 'horizontal', minWidth: '300px', maxWidth: '800px', width: '380px' }}>
          <div style={{ padding: '8px 12px', background: 'var(--panel2)', borderBottom: '1px solid var(--border)', fontSize: 13, fontWeight: 600, color: 'var(--muted)', display: 'flex', alignItems: 'center', gap: 8 }}>
            <div style={{ width: 8, height: 8, borderRadius: '50%', background: 'var(--err)', animation: 'pulse 2s infinite' }}></div>
            LIVE DEVICE VIEW
          </div>
          <iframe 
            src="http://192.168.10.103:8080/" 
            title="Device Livestream"
            style={{ width: '100%', aspectRatio: '9/16', border: 'none', background: '#000', display: 'block' }}
          />
        </div>

        <div className="card">
          <div className="chat" ref={chatRef}>
            {msgs.length === 0 && (
              <p className="muted">No messages yet. Send one to start.</p>
            )}
            {msgs.map((m) => {
              if (m.role === "user") {
                return (
                  <div className="bubble user" key={m.id}>
                    {m.text}
                    {m.file && <div className="filechip">file: {m.file}</div>}
                  </div>
                );
              }
              if (m.role === "status") {
                return (
                  <div className="bubble status" key={m.id}>{m.text}</div>
                );
              }
              return <AssistantMsg key={m.id} steps={m.steps} status={m.status} />;
            })}
          </div>

          {pausedStep && runId && (
            <div className="card" style={{ borderColor: "var(--warn)", marginTop: 10 }}>
              <p className="muted" style={{ margin: "0 0 8px" }}>
                Step <b>{pausedStep}</b> finished and needs human review.
              </p>
              {stepOutputs[pausedStep] !== undefined && (
                <>
                  <div className="row" style={{ justifyContent: "space-between", marginBottom: 6 }}>
                    <span className="muted">Output JSON</span>
                    <button
                      className="secondary"
                      onClick={() => downloadJson(pausedStep, stepOutputs[pausedStep])}
                    >
                      Download JSON
                    </button>
                  </div>
                  <pre style={{ maxHeight: 260 }}>
                    {JSON.stringify(stepOutputs[pausedStep], redactB64, 2)}
                  </pre>
                </>
              )}
              <button onClick={resume}>Continue</button>
            </div>
          )}

          <div className="composer">
            <div style={{ flex: 1 }}>
              <textarea
                value={text}
                onChange={(e) => setText(e.target.value)}
                onKeyDown={onKeyDown}
                placeholder={running ? "Workflow running..." : "Message (Enter to send, Shift+Enter for newline)"}
                disabled={running}
              />
              <button id="btn-upload-demo" onClick={async () => {
                const res = await fetch("/test_suite_v2.xlsx");
                const blob = await res.blob();
                const file = new File([blob], "test_suite_v2.xlsx", { type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" });
                setFile(file);
              }} style={{ position: 'absolute', bottom: 10, right: 10, zIndex: 1000, opacity: 0.1, pointerEvents: 'auto' }}>U</button>
              {file && <div id="demo-attached" className="filechip">attached: {file.name}</div>}
            </div>
            <input
              ref={fileInputRef}
              type="file"
              style={{ display: "none" }}
              onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            />
            <button
              className="secondary"
              disabled={running}
              onClick={() => fileInputRef.current?.click()}
            >
              Attach
            </button>
            <button onClick={send} disabled={running || (!text.trim() && !file)}>
              Send
            </button>
          </div>
        </div>

        <div>
          <RunDag steps={dagSteps} status={stepStatus} subAgentStatus={subAgentStatus} running={running} />
          <AgentPanel running={running} />
        </div>
      </div>

      <div className="row">
        <a href={workflowId ? `/workflow/${workflowId}` : "/"} className="muted">
          ← Sessions
        </a>
        {workflowId && (
          <a
            href={`/workflow/${workflowId}`}
            className="muted"
            title="Open the session list to start another parallel session"
          >
            + New parallel session
          </a>
        )}
      </div>
    </div>
  );
}

// hide inline base64 image payloads when displaying JSON (they are walls of
// text; the images themselves render as thumbnails elsewhere)
function redactB64(_key: string, value: unknown): unknown {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    const obj = value as Record<string, unknown>;
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(obj)) {
      out[k] = k.endsWith("_b64") ? `<${String(v).length} base64 chars>` : v;
    }
    return out;
  }
  return value;
}

// download any JSON-serializable value as <name>.json
function downloadJson(name: string, data: unknown) {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${name}.json`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

// read a File as base64 (strip the data: URL prefix)
function readB64(f: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => {
      const res = String(r.result);
      const comma = res.indexOf(",");
      resolve(comma >= 0 ? res.slice(comma + 1) : res);
    };
    r.onerror = () => reject(r.error);
    r.readAsDataURL(f);
  });
}

const STATUS_COLOR: Record<string, string> = {
  done: "var(--ok)",
  running: "var(--accent)",
  failed: "var(--err)",
  paused_for_human: "var(--warn)",
};

// intersection of a ray from a node center with the node's rect border (+gap)
function borderPoint(
  cx: number,
  cy: number,
  dx: number,
  dy: number,
  halfW: number,
  halfH: number,
  gap: number,
): [number, number] {
  const tx = dx !== 0 ? halfW / Math.abs(dx) : Infinity;
  const ty = dy !== 0 ? halfH / Math.abs(dy) : Infinity;
  const t = Math.min(tx, ty) + gap;
  return [cx + dx * t, cy + dy * t];
}

// Live DAG for a run: nodes in a vertical chain (run order), colored by status.
// Dashed accent edges mark variable references to non-adjacent prior steps.
function RunDag({
  steps,
  status,
  subAgentStatus,
  running,
}: {
  steps: DagStep[];
  status: Record<string, string>;
  subAgentStatus: Record<string, {status: string, detail: string}>;
  running: boolean;
}) {
  const NW = 190, NH = 48, VGAP = 34, PAD = 14;

  const layout = useMemo(() => {
    const pos = new Map<string, { x: number; y: number; h: number }>();
    let currentY = PAD;
    steps.forEach((s, i) => {
      const h = s.unitId === "ui_navigator" ? 145 : NH;
      pos.set(s.stepKey, { x: PAD, y: currentY, h });
      currentY += h + VGAP;
    });
    return {
      pos,
      width: PAD * 2 + NW + 40,
      height: currentY + PAD,
    };
  }, [steps]);

  const { pos, width, height } = layout;

  return (
    <div className="card dag-panel">
      <div className="row" style={{ justifyContent: "space-between", marginBottom: 8 }}>
        <h2 style={{ margin: 0 }}>Diagram</h2>
        <span className="muted">{running ? "live" : "run order"}</span>
      </div>
      {steps.length === 0 ? (
        <p className="muted">No steps.</p>
      ) : (
        <div style={{ overflowX: "auto" }}>
          <svg width={width} height={height} style={{ display: "block", maxWidth: "none" }}>
            <defs>
              <marker id="rdag-arrow" viewBox="0 0 10 10" refX={9} refY={5}
                markerWidth={7} markerHeight={7} orient="auto-start-reverse">
                <path d="M 0 0 L 10 5 L 0 10 z" fill="var(--muted)" />
              </marker>
              <marker id="rdag-ref" viewBox="0 0 10 10" refX={9} refY={5}
                markerWidth={7} markerHeight={7} orient="auto-start-reverse">
                <path d="M 0 0 L 10 5 L 0 10 z" fill="var(--accent)" />
              </marker>
            </defs>
            {/* solid chain edges: step i -> i+1 (run order) */}
            {steps.slice(0, -1).map((s, i) => {
              const next = steps[i + 1];
              const a = pos.get(s.stepKey);
              const b = pos.get(next.stepKey);
              if (!a || !b) return null;
              const acx = a.x + NW / 2, acy = a.y + a.h / 2;
              const bcx = b.x + NW / 2, bcy = b.y + b.h / 2;
              let dx = bcx - acx, dy = bcy - acy;
              const len = Math.hypot(dx, dy) || 1;
              dx /= len; dy /= len;
              const [sx, sy] = borderPoint(acx, acy, dx, dy, NW / 2, a.h / 2, 0);
              const [ex, ey] = borderPoint(bcx, bcy, -dx, -dy, NW / 2, b.h / 2, 4);
              return (
                <path key={`${s.stepKey}->${next.stepKey}`} d={`M ${sx} ${sy} L ${ex} ${ey}`}
                  fill="none" stroke="var(--muted)" strokeWidth={1.25} markerEnd="url(#rdag-arrow)" />
              );
            })}
            {/* dashed edges: variable refs to non-adjacent prior steps */}
            {steps.flatMap((s, i) =>
              (s.dependsOn ?? []).map((dep) => {
                const j = steps.findIndex((x) => x.stepKey === dep);
                if (j < 0 || j === i - 1) return null;
                const a = pos.get(dep);
                const b = pos.get(s.stepKey);
                if (!a || !b) return null;
                const acx = a.x + NW / 2, acy = a.y + a.h / 2;
                const bcx = b.x + NW / 2, bcy = b.y + b.h / 2;
                let dx = bcx - acx, dy = bcy - acy;
                const len = Math.hypot(dx, dy) || 1;
                dx /= len; dy /= len;
                const [sx, sy] = borderPoint(acx, acy, dx, dy, NW / 2, a.h / 2, 0);
                const [ex, ey] = borderPoint(bcx, bcy, -dx, -dy, NW / 2, b.h / 2, 4);
                return (
                  <path key={`ref-${dep}->${s.stepKey}`} d={`M ${sx} ${sy} L ${ex} ${ey}`}
                    fill="none" stroke="var(--accent)" strokeWidth={1.25}
                    strokeDasharray="4 3" markerEnd="url(#rdag-ref)" />
                );
              }),
            )}
            {/* nodes colored by live status */}
            {steps.map((s) => {
              const p = pos.get(s.stepKey);
              if (!p) return null;
              const st = status[s.stepKey] ?? "pending";
              const color = STATUS_COLOR[st] ?? "var(--border)";
              const active = st === "running";
              const subAgents = ["ui_perceiver", "ui_planner", "ui_executor", "ui_verifier", "ui_healer"];
              return (
                <g key={s.stepKey} transform={`translate(${p.x}, ${p.y})`}>
                  <rect width={NW} height={p.h} rx={8} fill="var(--panel2)"
                    stroke={color} strokeWidth={active ? 2 : 1}>
                    {active && (
                      <animate attributeName="opacity" values="1;0.55;1" dur="1.2s" repeatCount="indefinite" />
                    )}
                  </rect>
                  <text x={12} y={20} fill="var(--text)" fontSize={13} fontWeight={600}>
                    {s.stepKey.length > 22 ? s.stepKey.slice(0, 21) + "…" : s.stepKey}
                  </text>
                  <text x={12} y={38} fill="var(--muted)" fontSize={11}>
                    {st}{s.humanInvolved ? " · human" : ""}
                  </text>
                  {s.unitId === "ui_navigator" && (
                    <g transform="translate(12, 54)">
                      {subAgents.map((sa, j) => {
                        const saData = subAgentStatus[sa] ?? { status: "pending", detail: "" };
                        const saStatus = saData.status;
                        const saColor = STATUS_COLOR[saStatus] ?? "var(--border)";
                        const saActive = saStatus === "running";
                        return (
                          <g key={sa} transform={`translate(0, ${j * 16})`}>
                            <circle cx={4} cy={0} r={3} fill={saColor}>
                              {saActive && <animate attributeName="opacity" values="1;0.2;1" dur="0.8s" repeatCount="indefinite" />}
                            </circle>
                            <text x={14} y={3} fill={saActive ? "var(--text)" : "var(--muted)"} fontSize={10}>
                              {sa.replace("ui_", "").toUpperCase()} {saData.detail ? `- ${saData.detail}` : ""}
                            </text>
                          </g>
                        );
                      })}
                    </g>
                  )}
                </g>
              );
            })}
          </svg>
        </div>
      )}
      <div className="row" style={{ marginTop: 8, gap: 6 }}>
        <span className="badge pending">pending</span>
        <span className="badge running">running</span>
        <span className="badge done">done</span>
        <span className="badge failed">failed</span>
      </div>
    </div>
  );
}

type AgentStat = { agent: string; inflight: number; state: "busy" | "idle" };

// Live worker/agent busy-idle snapshot, proxied from the orchestrator's
// GET /agents. Polls while a run is active; one static read otherwise.
function AgentPanel({ running }: { running: boolean }) {
  const [agents, setAgents] = useState<AgentStat[]>([]);

  useEffect(() => {
    let cancelled = false;
    async function pull() {
      try {
        const r = await fetch("/api/agents", { cache: "no-store" });
        const data = (await r.json()) as AgentStat[];
        if (!cancelled && Array.isArray(data)) setAgents(data);
      } catch {
        /* orchestrator unreachable -> leave last snapshot */
      }
    }
    pull();
    if (!running) return () => { cancelled = true; };
    const t = setInterval(pull, 1500);
    return () => {
      cancelled = true;
      clearInterval(t);
    };
  }, [running]);

  return (
    <div className="card" style={{ marginTop: 12 }}>
      <div className="row" style={{ justifyContent: "space-between", marginBottom: 8 }}>
        <h2 style={{ margin: 0 }}>Agents</h2>
        <span className="muted">{running ? "live" : "idle"}</span>
      </div>
      {agents.length === 0 ? (
        <p className="muted" style={{ margin: 0 }}>
          No agent data - is the orchestrator running?
        </p>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          {agents.map((a) => (
            <div className="row" key={a.agent} style={{ justifyContent: "space-between" }}>
              <span style={{ fontSize: 13 }}>{a.agent}</span>
              <span className="row" style={{ gap: 6 }}>
                {a.inflight > 0 && <span className="tag">{a.inflight} in-flight</span>}
                <span className={`badge ${a.state === "busy" ? "running" : "pending"}`}>
                  {a.state}
                </span>
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function AssistantMsg({ steps, status }: { steps: Step[]; status: string }) {
  return (
    <div className="bubble assistant" style={{ maxWidth: "92%" }}>
      <div className="row" style={{ marginBottom: 6 }}>
        <b>Result</b>
        <span className={`badge ${status}`}>{status}</span>
      </div>
      {steps.map((s) => (
        <StepResultCard key={s.stepKey} step={s} />
      ))}
    </div>
  );
}

// ---- step output rendering -------------------------------------------------
// Vision units return structured outputs the chat can render meaningfully
// (outcome badges, screenshots, a link to the evidence report) instead of raw
// JSON. Shape detection keys off distinctive fields; anything unknown falls
// back to the original generic ai_agent/excel_reader rendering.

type Obj = Record<string, unknown>;
const asStr = (v: unknown): string | null => (typeof v === "string" ? v : null);
const asNum = (v: unknown): number | null => (typeof v === "number" ? v : null);
const asObj = (v: unknown): Obj | null =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Obj) : null;
const asArr = (v: unknown): Obj[] =>
  Array.isArray(v) ? (v.filter((x) => x && typeof x === "object") as Obj[]) : [];

// basename of a server-side path ("C:\...\step_01_after.png" -> "step_01_after.png")
function baseName(p: unknown): string | null {
  const s = asStr(p);
  if (!s) return null;
  const parts = s.split(/[\\/]/);
  return parts[parts.length - 1] || null;
}

function visionKind(out: Obj | null): "detector" | "report" | "navigator" | "parser" | "generic" {
  if (!out) return "generic";
  if (asStr(out.som_thumb_b64)) return "detector";
  if (asStr(out.report_html)) return "report";
  if (asStr(out.final_outcome) !== null && Array.isArray(out.steps)) return "navigator";
  if (Array.isArray(out.steps) && asStr(out.parser)) return "parser";
  return "generic";
}

function OutcomeBadge({ outcome }: { outcome: string | null }) {
  if (!outcome) return null;
  return (
    <span className={`badge ${outcome === "Success" ? "done" : "failed"}`}>
      {outcome}
    </span>
  );
}

function ArtifactLink({ run, file, label }: { run: string | null; file: string | null; label: string }) {
  if (!run || !file) return null;
  return (
    <a
      href={`/api/artifacts/${encodeURIComponent(run)}/${encodeURIComponent(file)}`}
      target="_blank"
      rel="noreferrer"
      className="tag"
      style={{ textDecoration: "none" }}
    >
      {label}
    </a>
  );
}

function ParserResult({ out }: { out: Obj }) {
  const goal = asStr(out.goal);
  const items = asArr(out.steps);
  const pres = Array.isArray(out.preconditions)
    ? (out.preconditions as unknown[]).map(String).filter(Boolean)
    : [];
  return (
    <div style={{ marginTop: 6 }}>
      {goal && <div className="muted" style={{ fontSize: 13 }}>goal: {goal}</div>}
      {pres.length > 0 && (
        <div style={{ fontSize: 12.5, marginTop: 4 }}>
          <span className="muted">preconditions:</span>{" "}
          {pres.map((p, i) => (
            <span key={i} className="tag">{p}</span>
          ))}
        </div>
      )}
      <ol style={{ margin: "6px 0 0", paddingLeft: 20, fontSize: 13 }}>
        {items.map((st, i) => (
          <li key={i}>
            {asStr(st.instruction) ?? "(empty)"}
            {asStr(st.expected) && (
              <span className="muted"> &rarr; {asStr(st.expected)}</span>
            )}
          </li>
        ))}
      </ol>
      <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
        parser: {asStr(out.parser) ?? "?"} &middot; {items.length} steps
        {asStr(out.source)?.startsWith("excel") ? " · from Excel" : ""}
      </div>
    </div>
  );
}

const PRE_COLOR: Record<string, string> = {
  met: "var(--ok)",
  not_met: "var(--err)",
  unverified: "var(--warn)",
};

const NAV_STEP_COLOR: Record<string, string> = {
  success: "var(--ok)",
  failed: "var(--err)",
  skipped: "var(--muted)",
};

function NavigatorResult({ out }: { out: Obj }) {
  const metrics = asObj(out.metrics) ?? {};
  const run = asStr(out.run_name);
  const err = asStr(out.error);
  const navSteps = asArr(out.steps);
  const chaos = asArr(out.chaos_events);
  return (
    <div style={{ marginTop: 6 }}>
      <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
        <OutcomeBadge outcome={asStr(out.final_outcome)} />
        <span className="tag">completion {asNum(metrics.completion_rate) ?? 0}%</span>
        <span className="tag">
          heals {asNum(metrics.heal_attempts) ?? 0}
          {(asNum(metrics.steps_saved_by_healing) ?? 0) > 0
            ? ` (${metrics.steps_saved_by_healing} saved)` : ""}
        </span>
        <span className="tag">{asNum(metrics.avg_step_latency_ms) ?? 0} ms/step</span>
        <ArtifactLink run={run} file="execution_log.json" label="execution log" />
      </div>
      {err && <div style={{ marginTop: 6, color: "var(--err)" }}>{err}</div>}
      {asArr(out.preconditions).length > 0 && (
        <div style={{ marginTop: 6, fontSize: 12.5 }}>
          {asArr(out.preconditions).map((p, i) => {
            const st = asStr(p.status) ?? "unverified";
            return (
              <div key={i} style={{ color: PRE_COLOR[st] ?? "var(--muted)" }}>
                {st === "met" ? "\u2713" : st === "not_met" ? "\u2717" : "\u26A0"}{" "}
                precondition: {asStr(p.text)}{" "}
                <span className="muted">({asStr(p.detail)})</span>
              </div>
            );
          })}
        </div>
      )}
      {chaos.map((c, i) => (
        <div key={i} className="muted" style={{ fontSize: 12.5, marginTop: 6 }}>
          &#9889; adaptability event: {asStr(c.detail)}
        </div>
      ))}
      <div style={{ marginTop: 8, display: "flex", flexDirection: "column", gap: 4 }}>
        {navSteps.map((st, i) => {
          const stStatus = asStr(st.status) ?? "?";
          if (stStatus === "suite_header") {
            return (
              <div key={i} style={{ fontSize: 14, fontWeight: 700, color: "var(--text)", margin: "14px 0 8px", paddingBottom: 6, borderBottom: "1px solid var(--border)" }}>
                {asStr(st.index) || asStr(st.instruction)}
              </div>
            );
          }
          const heals = asArr(st.heals);
          const plan = asObj(st.plan);
          const expected = asStr(st.expected);
          return (
            <div key={i} style={{ fontSize: 13, marginBottom: 8 }}>
              <div className="row" style={{ gap: 6, alignItems: "baseline" }}>
                <span style={{ color: NAV_STEP_COLOR[stStatus] ?? "var(--muted)", fontWeight: 700 }}>
                  {stStatus === "success" ? "\u2713" : stStatus === "failed" ? "\u2717" : "\u25CB"}
                </span>
                <span className="muted">{asNum(st.index) ?? i + 1}.</span>
                <span style={{ flex: 1 }}>{asStr(st.instruction)}</span>
                {plan && <span className="tag">{asStr(plan.action)}</span>}
                {heals.map((h, j) => (
                  <span key={j} className="tag" title={asStr(h.detail) ?? ""}>
                    heal T{asNum(h.tier)}
                  </span>
                ))}
              </div>
              {expected && (
                <div className="muted" style={{ fontSize: 12, paddingLeft: 34 }}>
                  expected: {expected}
                </div>
              )}
            </div>
          );
        })}
      </div>
      {navSteps.some((st) => asStr(st.root_cause)) && (
        <div style={{ marginTop: 6, fontSize: 12.5, color: "var(--err)" }}>
          {navSteps
            .filter((st) => asStr(st.root_cause))
            .map((st, i) => (
              <div key={i}>step {asNum(st.index)}: {asStr(st.root_cause)}</div>
            ))}
        </div>
      )}
      <div className="row" style={{ gap: 6, marginTop: 8, flexWrap: "wrap" }}>
        {navSteps.map((st, i) => {
          const thumb = asStr(st.thumb_after_b64);
          if (!thumb) return null;
          const shots = asObj(st.screenshots);
          const file = baseName(shots?.after_retry ?? shots?.after);
          const img = (
            <img
              src={`data:image/jpeg;base64,${thumb}`}
              alt={`step ${asNum(st.index) ?? i + 1} after`}
              title={asStr(st.instruction) ?? ""}
              style={{ height: 64, borderRadius: 6, border: "1px solid var(--border)" }}
            />
          );
          return run && file ? (
            <a key={i} href={`/api/artifacts/${encodeURIComponent(run)}/${encodeURIComponent(file)}`}
              target="_blank" rel="noreferrer">{img}</a>
          ) : (
            <span key={i}>{img}</span>
          );
        })}
      </div>
    </div>
  );
}

function ReportResult({ out }: { out: Obj }) {
  const run = asStr(out.run_name);
  const failed = asArr(out.failed_steps);
  return (
    <div style={{ marginTop: 6 }}>
      <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
        <OutcomeBadge outcome={asStr(out.final_outcome)} />
        <span className="tag">completion {asNum(out.completion_rate) ?? 0}%</span>
      </div>
      {asStr(out.summary_text) && (
        <p style={{ margin: "8px 0 0", fontSize: 13.5 }}>{asStr(out.summary_text)}</p>
      )}
      {failed.length > 0 && (
        <div style={{ marginTop: 6, fontSize: 12.5, color: "var(--err)" }}>
          {failed.map((f, i) => (
            <div key={i}>
              step {asNum(f.step)}: {asStr(f.root_cause) ?? "unknown cause"}
            </div>
          ))}
        </div>
      )}
      <div className="row" style={{ gap: 8, marginTop: 10 }}>
        {run ? (
          <button
            onClick={() =>
              window.open(`/api/artifacts/${encodeURIComponent(run)}/report.html`, "_blank")
            }
          >
            Open full report
          </button>
        ) : (
          <span className="muted" style={{ fontSize: 12.5 }}>
            report at {asStr(out.report_html)}
          </span>
        )}
        <ArtifactLink run={run} file="report.md" label="report.md" />
      </div>
    </div>
  );
}

function DetectorResult({ out }: { out: Obj }) {
  const run = asStr(out.run_name);
  const det = asObj(out.detector) ?? {};
  const ocr = asObj(out.ocr) ?? {};
  const thumb = asStr(out.som_thumb_b64);
  const img = thumb && (
    <img
      src={`data:image/jpeg;base64,${thumb}`}
      alt="Set-of-Marks"
      style={{ maxWidth: 420, width: "100%", borderRadius: 8, border: "1px solid var(--border)" }}
    />
  );
  return (
    <div style={{ marginTop: 6 }}>
      <div className="row" style={{ gap: 6, flexWrap: "wrap", marginBottom: 8 }}>
        <span className="tag">{asNum(out.element_count) ?? 0} elements</span>
        <span className="tag">
          detector {asStr(det.backend) ?? "?"} ({asNum(det.latency_ms) ?? 0} ms)
        </span>
        <span className="tag">ocr {asStr(ocr.backend) ?? "?"}</span>
        <ArtifactLink run={run} file="screen_som.png" label="full SoM image" />
      </div>
      {run ? (
        <a href={`/api/artifacts/${encodeURIComponent(run)}/screen_som.png`}
          target="_blank" rel="noreferrer">{img}</a>
      ) : (
        img
      )}
    </div>
  );
}

function StepResultCard({ step }: { step: Step }) {
  const out = step.output as Obj | null;
  const kind = visionKind(out);
  const text = out ? asStr(out.text) : null;
  const totalRows = out ? asNum(out.total_rows) : null;
  const sheetCount = out && Array.isArray(out.sheets) ? (out.sheets as unknown[]).length : null;
  const err = out ? asStr(out.error) : null;
  const src = out ? asStr(out.source) : null;
  return (
    <div className="step-card" style={{ marginBottom: 8 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <span>
          <b>{step.stepKey}</b>
          <span className="tag">attempts: {step.attempts}</span>
          {step.fail_reason && <span className="tag">{step.fail_reason}</span>}
        </span>
        <span className={`badge ${step.status}`}>{step.status}</span>
      </div>
      {out && kind === "parser" && <ParserResult out={out} />}
      {out && kind === "navigator" && <NavigatorResult out={out} />}
      {out && kind === "report" && <ReportResult out={out} />}
      {out && kind === "detector" && <DetectorResult out={out} />}
      {kind === "generic" && (
        <>
          {text && <div style={{ marginTop: 6 }}>{text}</div>}
          {err && <div style={{ marginTop: 6, color: "var(--err)" }}>{err}</div>}
          {totalRows !== null && !err && (
            <div className="muted" style={{ marginTop: 6 }}>
              parsed {totalRows} rows across {sheetCount} sheet
              {sheetCount === 1 ? "" : "s"}
              {src === "sample" ? " (sample - no file uploaded)" : ""}
            </div>
          )}
        </>
      )}
      {kind !== "generic" && err && kind !== "navigator" && (
        <div style={{ marginTop: 6, color: "var(--err)" }}>{err}</div>
      )}
    </div>
  );
}
