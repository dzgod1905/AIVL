# AIVL docs

Reference docs for the workflow builder + multi-agent backend.

| Doc | What it covers |
|-----|----------------|
| [overview.md](overview.md) | Project overview (Vietnamese): architecture, tech stack, directory layout, how to run, and env vars. Start here. |
| [communication.md](communication.md) | How the pieces talk: components, ports, endpoints, and the bearer-token auth between them. |
| [database.md](database.md) | The two separate databases (web Neon vs orchestrator-db), their tables, what is stored where, and how to inspect them. |
| [flow.md](flow.md) | A single workflow run end to end: from "Start" in the UI to persisted step output. |
| [security.md](security.md) | Threat model, what is enforced in code, and what must be configured per deployment. |
| [deployment.md](deployment.md) | Running the two backend stacks on different machines, with the web app on a third host. |
| [adding-a-tool.md](adding-a-tool.md) | Add a new tool (unit) or category to the ai-multi-agent node registry. The one-file-plus-one-line flow. |
| [design/](design/README.md) | AD/DD design set: Architecture Design + Detailed Design per feature (12 DDs) for the vision agent. |
| [vision-agent.md](vision-agent.md) | Vision-Based UI Navigation Agent (challenge #7): architecture, the 6 TEX agents, device gateway contract, how to run/demo, DETR track. |
| [vision-handbook.md](vision-handbook.md) | CV knowledge from basics to advanced (Vietnamese), every concept mapped to a file/function in this repo. The study guide. |
| [vision-presentation.md](vision-presentation.md) | Pitch script, demo run-through, numbers to memorize, and expected judge Q&A with answers. |
| [presentation/slides.html](presentation/slides.html) | The presentation deck itself (open in a browser; arrow keys; Ctrl+P for PDF). |
| [device-runbook.md](device-runbook.md) | Running on a real Android device / Head Unit: preflight, adb backend, VDP integration, troubleshooting. |

## The pieces at a glance

- **web** (Next.js): the builder UI + server-side API routes. Talks only to the orchestrator.
- **ai-multi-agent** (one deployable stack): the orchestrator API, the Celery workers, Redis (broker), and orchestrator-db (Postgres).
- **automation-server** (a second deployable stack): the automation-tool catalog + invoke surface. Reached by the orchestrator over the network.

The two backend stacks are independent Docker Compose projects so they can live on
different machines. See [deployment.md](deployment.md).
