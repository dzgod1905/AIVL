import { neon } from "@neondatabase/serverless";
import { drizzle as drizzleNeon } from "drizzle-orm/neon-http";
import { drizzle as drizzlePostgres } from "drizzle-orm/postgres-js";
import postgres from "postgres";
import * as schema from "./schema";

const url = process.env.DATABASE_URL;

if (!url) {
  throw new Error("DATABASE_URL is not set.");
}

/**
 * Local PostgreSQL
 *
 * postgresql://orch:password@localhost:5432/orchestrator
 */
const isLocal =
  url.includes("localhost") ||
  url.includes("127.0.0.1") ||
  url.includes("host.docker.internal");

/**
 * Export a single db object.
 *
 * Local  -> postgres-js
 * Neon   -> neon-http
 */
export const db = isLocal
  ? drizzlePostgres(postgres(url), { schema })
  : drizzleNeon(neon(url), { schema });

export { schema };