# Databases

There are **two separate databases**. They hold different things and never share
a connection.

| DB | Engine | Owner | Holds | Persistence |
|----|--------|-------|-------|-------------|
| web DB | Neon Postgres (cloud) | web (Drizzle) | workflow definitions, sessions, one metadata row per run | Neon cloud |
| orchestrator-db | Postgres in the ai-multi-agent stack (SQLite file as dev fallback) | orchestrator | detailed per-step input/output JSON | Docker volume `orch-db-data` |

The split is deliberate: the web keeps only *what a workflow is* and *that a run
happened*; the heavy per-step IO lives in orchestrator-db, which the web reads on
demand through the orchestrator REST API (`GET /runs/{id}`) rather than storing
itself.

## Web DB (Neon) - schema

Defined in `web/src/db/schema.ts` (Drizzle).

- **workflows** `(id uuid, name, created_at)` - a saved workflow.
- **workflow_steps** `(id, workflow_id, order, step_key, unit_id, unit_type,
  source, prompt_template, api_config jsonb, depends_on jsonb, human_involved,
  max_attempts, timeout_sec)` - the ordered steps of a workflow. `unit_type` is
  `ai_agent | automation_tool`; `depends_on` records which prior steps a prompt
  references (for `{{stepKey.output}}`), not scheduling.
- **sessions** `(id, workflow_id, title, created_at)` - a chat session groups
  runs of one workflow; sessions run independently.
- **workflow_runs** `(id, workflow_id, session_id, orchestrator_run_id, input
  jsonb, status, created_at)` - **one row per run**. `orchestrator_run_id` is the
  pointer into orchestrator-db. `input` is kept so a session's chat history can be
  rebuilt on reload. No per-step IO here.

## orchestrator-db - schema

Defined in `ai-multi-agent/shared/db.py`. Same DDL works on Postgres and SQLite.

- **runs** `(id TEXT pk, workflow_id, status, created_at)` - one row per run.
  `status`: `running | paused_for_human | done | failed`.
- **step_runs** `(id TEXT pk, run_id, step_key, agent, status, input_json,
  output_json, attempts, max_attempts, started_at, done, fail_reason)` - one row
  per step of a run. `input_json` / `output_json` are JSON strings. Indexed by
  `run_id`.

`runs.id` == `workflow_runs.orchestrator_run_id` in the web DB. That is the only
link between the two databases; there is no cross-DB foreign key.

### Test cases (excel_reader `mode=test_cases`)

Three more tables in the same DB. **One Excel data row -> one row in each**:

- **pre_condition** `(id TEXT pk, raw, steps_json, created_at)` - `raw` is the
  precondition cell as typed; `steps_json` is the JSON array of fragments split
  out of it by the step's regex.
- **test_step** `(id TEXT pk, raw, expected_raw, steps_json, expected_json,
  result_json, created_at)` - `raw` / `expected_raw` are the two cells as typed;
  `steps_json` and `expected_json` are their split fragments (fragment N of
  `steps_json` pairs with fragment N of `expected_json`); `result_json` is the
  **actual outcome of really running** those steps, `NULL` until something writes
  it via `db.set_test_step_result(test_step_id, result)`. Intended shape:
  `[{"seq": 1, "actual": "...", "status": "pass"|"fail"|"skip", "note": ""}]`.
- **test_case** `(id TEXT pk, pre_condition_id, test_step_id, raw, run_id,
  step_key, step_id, workflow_id, source_file, sheet, row_index, created_at)` -
  the parent: the raw test case text plus pointers to the two rows above. The
  provenance columns record which run/step/file/sheet/row produced it.

Indexed by `run_id`, `pre_condition_id`, `test_step_id`. There are no FK
constraints (same style as `runs` / `step_runs`), so deletes go through
`db.delete_test_cases(run_id, step_key)`, which clears the children via a
subquery on `test_case` before dropping the parents. `db.save_test_cases` calls it
first, making a re-run of the same step replace its rows instead of duplicating
them.

JSON columns are `TEXT` (`json.dumps`) so one DDL works on both SQLite and
Postgres. On Postgres they can still be queried by casting: `(steps_json)::jsonb`.

Typical queries:

```sql
-- every case of a run, with its split fragments
SELECT c.row_index, c.raw, p.steps_json AS precondition_steps,
       s.steps_json AS steps, s.expected_json, s.result_json
  FROM test_case c
  LEFT JOIN pre_condition p ON p.id = c.pre_condition_id
  LEFT JOIN test_step   s ON s.id = c.test_step_id
 WHERE c.run_id = '<run id>'
 ORDER BY c.row_index;

-- cases whose actual result is still missing
SELECT c.raw FROM test_case c
  JOIN test_step s ON s.id = c.test_step_id
 WHERE s.result_json IS NULL;

-- Postgres only: cases with more steps than expected results
SELECT c.raw FROM test_case c JOIN test_step s ON s.id = c.test_step_id
 WHERE jsonb_array_length((s.steps_json)::jsonb)
     > jsonb_array_length((s.expected_json)::jsonb);
```

`shared/db.py` helpers: `save_test_cases`, `get_test_cases(run_id)` (JSON columns
already decoded), `set_test_step_result`, `delete_test_cases`.

### Postgres vs SQLite

`db.py` chooses the backend at import time: **Postgres** if `ORCH_DATABASE_URL` is
set, otherwise the **SQLite** file at `SQLITE_PATH`. The Docker stacks default
`ORCH_DATABASE_URL` to the in-network `orchestrator-db`, so Docker = Postgres.
SQLite is only the zero-config local/eager fallback.

### Putting orchestrator-db on Neon

Set `ORCH_DATABASE_URL` to the Neon connection string. Nothing else changes -
the pool is already configured for Neon's serverless behavior
(`check=ConnectionPool.check_connection`, `max_idle=60`), which is what keeps a
pooled connection from failing with *"SSL connection has been closed
unexpectedly"* after an idle period.

| Where | How |
|-------|-----|
| Local / Docker | put `ORCH_DATABASE_URL=postgresql://...neon.tech/...?sslmode=require` in the root `.env`. Both compose files read it as an override (`${ORCH_DATABASE_URL:-<local orchestrator-db>}`), so setting it points api + workers at Neon; leaving it empty keeps the local Postgres container. |
| Render | set `ORCH_DATABASE_URL` in the dashboard - `render.yaml` already declares it as a `sync: false` secret. |

Tables are created on startup (`orchestrator/app.py` calls `db.init_db()`, and the
DDL is all `CREATE TABLE IF NOT EXISTS`), so there is no migration step. To create
them ahead of time:

```sh
ORCH_DATABASE_URL='postgresql://...' python -c "from shared import db; db.init_db()"
```

Keep this Neon database (or branch) SEPARATE from the web's Neon DB - they hold
different things and `init_db` only manages the tables listed above.

## Inspecting orchestrator-db in Docker

```bash
# from the ai-multi-agent stack directory (or use the root all-in-one file)
docker compose exec orchestrator-db psql -U orch -d orchestrator

#   \dt                                   list tables (runs, step_runs)
#   SELECT id, workflow_id, status FROM runs ORDER BY created_at DESC LIMIT 10;
#   SELECT step_key, agent, status, attempts, done
#     FROM step_runs WHERE run_id = '<run id>' ORDER BY started_at;
#   SELECT output_json FROM step_runs WHERE id = '<step id>';
```

One-liner without opening a shell:

```bash
docker compose exec -T orchestrator-db \
  psql -U orch -d orchestrator -c "SELECT count(*) FROM runs;"
```

### Persistence

- orchestrator-db data lives in the named volume `orch-db-data`.
- `docker compose down` keeps the volume; `docker compose down -v` **deletes** it.
- The web's Neon DB is independent of Docker entirely.

## Injection safety

All orchestrator-db queries are parameterized (`?` placeholders, translated to
`%s` for Postgres). The only dynamic SQL is the partial `UPDATE` in `upsert_step`,
which builds its `SET` clause from a fixed set of literal column names and binds
every value - no user data reaches the SQL text. The web DB uses Drizzle's
parameterized query builder. Neither path concatenates user input into SQL.
