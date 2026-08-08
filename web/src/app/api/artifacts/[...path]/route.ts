import { AI_MULTI_AGENT_URL, orchHeaders } from "@/lib/services";

export const dynamic = "force-dynamic";

// Read-only proxy for vision run evidence (report.html, screenshots) served by
// the orchestrator's GET /artifacts/{path}. The browser cannot send the
// orchestrator bearer token itself, so this route injects it server-side -
// artifact links in the chat stay plain <a href> tags.
export async function GET(
  _req: Request,
  { params }: { params: { path: string[] } },
) {
  const rel = (params.path ?? []).map(encodeURIComponent).join("/");
  if (!rel) return new Response("missing path", { status: 400 });
  try {
    const r = await fetch(`${AI_MULTI_AGENT_URL}/artifacts/${rel}`, {
      cache: "no-store",
      headers: orchHeaders(),
    });
    if (!r.ok) {
      return new Response(`artifact not available (${r.status})`, {
        status: r.status,
      });
    }
    return new Response(r.body, {
      status: 200,
      headers: {
        "content-type":
          r.headers.get("content-type") ?? "application/octet-stream",
        "cache-control": "no-store",
      },
    });
  } catch {
    return new Response("orchestrator unreachable", { status: 502 });
  }
}
