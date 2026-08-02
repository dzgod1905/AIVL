CREATE TABLE IF NOT EXISTS "sessions" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"workflow_id" uuid NOT NULL,
	"title" text DEFAULT 'Session' NOT NULL,
	"created_at" timestamp DEFAULT now() NOT NULL
);
--> statement-breakpoint
CREATE TABLE IF NOT EXISTS "workflow_runs" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"workflow_id" uuid NOT NULL,
	"session_id" uuid,
	"orchestrator_run_id" text NOT NULL,
	"input" jsonb DEFAULT '{}'::jsonb,
	"status" text DEFAULT 'running' NOT NULL,
	"created_at" timestamp DEFAULT now() NOT NULL
);
--> statement-breakpoint
CREATE TABLE IF NOT EXISTS "workflow_steps" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"workflow_id" uuid NOT NULL,
	"order" integer DEFAULT 0 NOT NULL,
	"step_key" text NOT NULL,
	"unit_id" text NOT NULL,
	"unit_type" text NOT NULL,
	"source" text NOT NULL,
	"prompt_template" text,
	"api_config" jsonb DEFAULT '{}'::jsonb,
	"depends_on" jsonb DEFAULT '[]'::jsonb,
	"human_involved" boolean DEFAULT false NOT NULL,
	"max_attempts" integer DEFAULT 5 NOT NULL,
	"timeout_sec" integer DEFAULT 30 NOT NULL
);
--> statement-breakpoint
CREATE TABLE IF NOT EXISTS "workflows" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"name" text NOT NULL,
	"created_at" timestamp DEFAULT now() NOT NULL
);
