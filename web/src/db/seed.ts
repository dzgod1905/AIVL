/**
 * Seed demo workflows.
 * Run: DATABASE_URL=... npm run db:seed  (after db:push)
 *
 * Every seeded unitId must exist in the orchestrator catalog (derived from
 * each tool's SPEC in ai-multi-agent/node/registry.py) - unknown ids are
 * rejected by POST /runs. Current units: ai_agent, excel_reader, tc_parser,
 * ui_detector, ui_navigator, report_generator. Per-step timeoutSec values are
 * deliberate (a navigation run takes minutes -> 600s).
 */
import "dotenv/config";
import { db, schema } from "./index";

type Step = {
  stepKey: string;
  unitId:
    | "ai_agent"
    | "excel_reader"
    | "tc_parser"
    | "ui_detector"
    | "ui_navigator"
    | "report_generator";
  humanInvolved?: boolean;
  dependsOn?: string[];
  promptTemplate?: string;
  config?: Record<string, unknown>;
  maxAttempts?: number;
  timeoutSec?: number;
};

async function seedWorkflow(name: string, steps: Step[]) {
  const [wf] = await db.insert(schema.workflows).values({ name }).returning();
  await db.insert(schema.workflowSteps).values(
    steps.map((s, i) => ({
      workflowId: wf.id,
      order: i,
      stepKey: s.stepKey,
      unitId: s.unitId,
      unitType: "ai_agent" as const,
      source: "ai" as const,
      promptTemplate: s.promptTemplate ?? null,
      apiConfig: s.config ?? {},
      dependsOn: s.dependsOn ?? [],
      humanInvolved: s.humanInvolved ?? false,
      maxAttempts: s.maxAttempts ?? 5,
      timeoutSec: s.timeoutSec ?? 30,
    })),
  );
  console.log(`seeded "${name}" -> ${wf.id}`);
}

async function main() {
  // A. Linear with human pause. The AI step re-asks once (simulate_incomplete
  //    default 1) then pauses for human review before the run completes.
  await seedWorkflow("Demo Linear (human pause)", [
    { stepKey: "excel", unitId: "excel_reader", config: { take_input_from: "session" } },
    {
      stepKey: "summary",
      unitId: "ai_agent",
      dependsOn: ["excel"],
      humanInvolved: true,
      promptTemplate: "Summarize this data: {{excel.output}}",
    },
  ]);

  // B. Chain: parse -> plan -> report, each AI step references the prior output.
  await seedWorkflow("Demo Chain (parse -> plan -> report)", [
    { stepKey: "excel", unitId: "excel_reader", config: { take_input_from: "session" } },
    {
      stepKey: "plan",
      unitId: "ai_agent",
      dependsOn: ["excel"],
      promptTemplate: "From {{excel.output}}, build a step-by-step plan.",
    },
    {
      stepKey: "report",
      unitId: "ai_agent",
      dependsOn: ["plan"],
      promptTemplate: "Write a report for this plan: {{plan.output}}",
    },
  ]);

  // C. Re-ask x3: the AI step reports done=false 3 times before done=true.
  await seedWorkflow("Demo Re-ask (x3)", [
    {
      stepKey: "draft",
      unitId: "ai_agent",
      config: { simulate_incomplete: 3, session: true },
      maxAttempts: 8,
      timeoutSec: 30,
    },
  ]);

  // D. Timeout: the AI step is stuck (always done=false) -> failed at
  //    maxAttempts / timeoutSec (proves the re-ask loop does not hang).
  await seedWorkflow("Demo Timeout (stuck agent)", [
    { stepKey: "excel", unitId: "excel_reader", config: { take_input_from: "session" } },
    {
      stepKey: "stuck",
      unitId: "ai_agent",
      dependsOn: ["excel"],
      config: { stuck: true },
      maxAttempts: 3,
      timeoutSec: 5,
    },
  ]);

  // E. Vision UI Navigation (challenge #7): parse -> navigate -> report.
  //    Type the test case in the chat, e.g.:
  //    "Mo Climate, bat AC, dat nhiet do ghe lai 22 do, sau do bat Bluetooth"
  await seedWorkflow("Vision UI Navigation (AAOS)", [
    {
      stepKey: "parse",
      unitId: "tc_parser",
      config: { take_input_from: "session", parser_mode: "auto" },
      timeoutSec: 90,
      maxAttempts: 1,
    },
    {
      stepKey: "navigate",
      unitId: "ui_navigator",
      dependsOn: ["parse"],
      promptTemplate: "{{parse.output}}",
      config: { reset_device: true, verify: "full", self_healing: true },
      timeoutSec: 600,
      maxAttempts: 1,
    },
    {
      stepKey: "report",
      unitId: "report_generator",
      dependsOn: ["navigate"],
      promptTemplate: "{{navigate.output}}",
      timeoutSec: 120,
      maxAttempts: 1,
    },
  ]);

  // F. Self-healing demo: same pipeline, but the theme flips mid-run (chaos).
  await seedWorkflow("Vision Self-Healing Demo (theme flip)", [
    {
      stepKey: "parse",
      unitId: "tc_parser",
      config: { take_input_from: "session", parser_mode: "auto" },
      timeoutSec: 90,
      maxAttempts: 1,
    },
    {
      stepKey: "navigate",
      unitId: "ui_navigator",
      dependsOn: ["parse"],
      promptTemplate: "{{parse.output}}",
      config: { reset_device: true, chaos: "theme", self_healing: true },
      timeoutSec: 600,
      maxAttempts: 1,
    },
    {
      stepKey: "report",
      unitId: "report_generator",
      dependsOn: ["navigate"],
      promptTemplate: "{{navigate.output}}",
      timeoutSec: 120,
      maxAttempts: 1,
    },
  ]);

  // G. Perception only: what does the agent's eye see right now?
  await seedWorkflow("Vision Detector (perception demo)", [
    {
      stepKey: "detect",
      unitId: "ui_detector",
      config: { detector: "auto", ocr: "auto" },
      timeoutSec: 120,
      maxAttempts: 1,
    },
  ]);

  console.log("seed done.");
  process.exit(0);
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
