import { NextRequest, NextResponse } from "next/server";
import { eq } from "drizzle-orm";
import { db, schema } from "@/db";
import { AI_MULTI_AGENT_URL, orchHeaders } from "@/lib/services";

export const dynamic = "force-dynamic";

// Proxy orchestrator GET /runs/{id} (status + per-step input/output).
export async function GET(
  _req: NextRequest,
  { params }: { params: { id: string } },
) {
  const r = await fetch(`${AI_MULTI_AGENT_URL}/runs/${params.id}`, {
    cache: "no-store",
    headers: orchHeaders(),
  });
  const data = await r.json();
  return NextResponse.json(data, { status: r.status });
}

// PATCH { status } -> copy the orchestrator's status onto the web's row.
//
// workflow_runs.status was written once at insert ("running") and never again,
// so every list in the UI reported every past run as still running. The
// orchestrator stays the source of truth; this row is a cache, refreshed
// whenever a client observes a status change (run finished, paused, interrupted
// by a restart). `params.id` is the ORCHESTRATOR run id, not the row id.
const ALLOWED = new Set([
  "running",
  "paused_for_human",
  "interrupted",
  "done",
  "failed",
]);

export async function PATCH(
  req: NextRequest,
  { params }: { params: { id: string } },
) {
  const body = (await req.json().catch(() => ({}))) as { status?: string };
  const status = body.status;
  if (!status || !ALLOWED.has(status)) {
    return NextResponse.json(
      { error: `status must be one of ${[...ALLOWED].join(", ")}` },
      { status: 400 },
    );
  }

  const updated = await db
    .update(schema.workflowRuns)
    .set({ status })
    .where(eq(schema.workflowRuns.orchestratorRunId, params.id))
    .returning({ id: schema.workflowRuns.id });

  if (updated.length === 0) {
    return NextResponse.json({ error: "unknown runId" }, { status: 404 });
  }
  return NextResponse.json({ ok: true, status });
}
