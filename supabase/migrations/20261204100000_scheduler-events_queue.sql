-- scheduler-events queue tables (owner: scheduler-events spec).
-- Row level security is on for the four public tables. The engine roles get policies that match
-- their grants; web-panel adds the policies for anon and authenticated. target_id, paper_id and journal_space_id carry no foreign key: web-panel's tables
-- come later. jobs.parent_job_id names the job that enqueued a job (a target_check job for the run
-- jobs it creates, R3.6); it references public.jobs itself and is cleared when the parent is
-- deleted. Schema `engine` and the necro_* roles come from worker-foundation's first migration.

-- ---------------------------------------------------------------------------------------------
-- public tables
-- ---------------------------------------------------------------------------------------------

CREATE TABLE public.jobs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  kind text NOT NULL CHECK (kind IN (
    'resolve_target', 'institution_search', 'claim_mapping', 'check_failed_notice', 'notify',
    'render_pdf', 'recipe_learning', 'confidential_cleanup', 'notify_digest', 'target_check',
    'link_pulse', 'ecosystem_scan', 'code_pulse', 'full_replication'
  )),
  phase text NOT NULL,
  status text NOT NULL DEFAULT 'queued' CHECK (status IN (
    'queued', 'claimed', 'deferred', 'done', 'failed', 'check_failed'
  )),
  target_id uuid,
  paper_id uuid,
  run_id uuid,
  parent_job_id uuid REFERENCES public.jobs (id) ON DELETE SET NULL,
  journal_space_id uuid,
  request_source text CHECK (request_source IN (
    'panel', 'schedule', 'event', 'catch_up', 'crew', 'submission'
  )),
  requested_level int CHECK (requested_level BETWEEN 0 AND 3),
  confidential boolean NOT NULL,
  requesting_account uuid,
  priority int NOT NULL,
  dedupe_key text,
  available_at timestamptz NOT NULL DEFAULT now(),
  attempt_count int NOT NULL DEFAULT 0,
  interrupt_count int NOT NULL DEFAULT 0,
  lease_owner text,
  lease_expires_at timestamptz,
  first_claimed_at timestamptz,
  reason text,
  earliest_run_at timestamptz,
  event_ids uuid[] NOT NULL DEFAULT '{}',
  payload jsonb NOT NULL DEFAULT '{}',
  result jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT jobs_not_own_parent CHECK (parent_job_id IS DISTINCT FROM id)
);

CREATE TABLE public.runs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  paper_id uuid,
  job_id uuid NOT NULL,
  target_id uuid,
  journal_space_id uuid,
  run_type text NOT NULL CHECK (run_type IN ('link_pulse', 'code_pulse', 'full_replication')),
  requested_level int CHECK (requested_level BETWEEN 0 AND 3),
  achieved_level int CHECK (achieved_level BETWEEN 0 AND 3),
  stage text NOT NULL DEFAULT 'queued',
  confidential boolean NOT NULL,
  outcome text CHECK (outcome IN ('working', 'repaired', 'unrepairable', 'data_missing')),
  reason_code text,
  closed_reason text CHECK (closed_reason IN ('reported', 'check_failed')),
  failed_at timestamptz,
  failed_stage text,
  failed_service text,
  created_at timestamptz NOT NULL DEFAULT now(),
  closed_at timestamptz,
  elapsed_s double precision,
  active_s double precision,
  tokens jsonb,
  cost_usd numeric(12, 4),
  cpu_s double precision,
  CONSTRAINT runs_paper_required CHECK (paper_id IS NOT NULL OR stage IN ('queued', 'resolving')),
  -- The router stores the final outcome when the run enters `reported`, before the run is closed,
  -- so an outcome may sit on an open run (a restart or another worker reads it from here). A run
  -- that closes `check_failed` has none (R7.3, R8.2); the trigger below lets that close clear it.
  CONSTRAINT runs_outcome_reported CHECK (
    outcome IS NULL OR closed_reason IS DISTINCT FROM 'check_failed'
  )
);

CREATE TABLE public.run_stages (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  run_id uuid NOT NULL REFERENCES public.runs (id),
  stage text NOT NULL,
  started_at timestamptz,
  ended_at timestamptz,
  duration_s double precision,
  outcome text,
  error_class text,
  reason_code text,
  details jsonb,
  log_store text CHECK (log_store IN ('main', 'reports')),
  log_key text,
  tokens jsonb,
  cost_usd numeric(12, 4),
  cpu_s double precision,
  worker_id text,
  CONSTRAINT run_stages_log_key_scope CHECK (log_key LIKE 'logs/' || run_id::text || '/%')
);

CREATE TABLE public.worker_heartbeats (
  worker_id text PRIMARY KEY,
  pool text NOT NULL CHECK (pool IN ('general', 'verifier', 'repairer')),
  host text,
  version text,
  started_at timestamptz NOT NULL DEFAULT now(),
  last_seen_at timestamptz NOT NULL DEFAULT now(),
  current_job_id uuid,
  state text NOT NULL CHECK (state IN ('running', 'stopped')),
  private_key_configured boolean NOT NULL DEFAULT false
);

-- One open job per (kind, dedupe_key) (R3.3).
CREATE UNIQUE INDEX jobs_open_dedupe ON public.jobs (kind, dedupe_key)
  WHERE status IN ('queued', 'claimed', 'deferred') AND dedupe_key IS NOT NULL;
-- Exactly one run-derived job of these kinds per run.
CREATE UNIQUE INDEX jobs_one_per_run ON public.jobs (kind, run_id)
  WHERE kind IN ('claim_mapping', 'recipe_learning', 'render_pdf', 'check_failed_notice');
-- At most one queued notify job (R23.5).
CREATE UNIQUE INDEX jobs_one_queued_notify ON public.jobs (kind)
  WHERE kind = 'notify' AND status = 'queued';
CREATE INDEX jobs_claim_order ON public.jobs (status, available_at, priority);

-- One open run per paper (R6.1).
CREATE UNIQUE INDEX runs_one_open_per_paper ON public.runs (paper_id)
  WHERE closed_reason IS NULL AND paper_id IS NOT NULL;

CREATE INDEX run_stages_run ON public.run_stages (run_id);

-- ---------------------------------------------------------------------------------------------
-- engine tables
-- ---------------------------------------------------------------------------------------------

CREATE TABLE engine.target_schedules (
  target_id uuid NOT NULL,
  run_type text NOT NULL CHECK (run_type IN ('link_pulse', 'code_pulse')),
  next_due_at timestamptz,
  last_completed_at timestamptz,
  PRIMARY KEY (target_id, run_type)
);

CREATE TABLE engine.target_digests (
  target_id uuid PRIMARY KEY,
  last_enqueued_at timestamptz
);

CREATE TABLE engine.ecosystem_events (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  kind text NOT NULL CHECK (kind IN ('pypi_yanked', 'python_eol')),
  package text,
  version text,
  python_version text,
  detected_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX ecosystem_events_identity ON engine.ecosystem_events (
  kind, COALESCE(package, ''), COALESCE(version, ''), COALESCE(python_version, '')
);

CREATE TABLE engine.submission_intakes (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  submission_id text NOT NULL,
  version text NOT NULL,
  journal_space_id uuid,
  editor_id uuid,
  title text,
  submitted_on date,
  payload_ref jsonb,
  target_id uuid,
  job_id uuid,
  received_at timestamptz NOT NULL DEFAULT now(),
  payload_deleted_at timestamptz,
  UNIQUE (submission_id, version)
);

CREATE TABLE engine.cleanup_states (
  run_id uuid NOT NULL,
  participant text NOT NULL,
  pool text,
  state text NOT NULL CHECK (state IN ('pending', 'done', 'failed')),
  attempts int NOT NULL DEFAULT 0,
  last_error text,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (run_id, participant)
);

CREATE TABLE engine.operator_alerts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  kind text NOT NULL,
  run_id uuid,
  detail jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  resolved_at timestamptz
);

CREATE TABLE engine.scheduler_config (
  id int PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  night_start time NOT NULL,
  night_end time NOT NULL,
  night_tz text NOT NULL,
  daily_limit int NOT NULL,
  daily_limit_tz text NOT NULL,
  exempt_accounts uuid[] NOT NULL DEFAULT '{}',
  lease_s int NOT NULL,
  worker_stale_after_s int NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now()
);

INSERT INTO engine.scheduler_config (
  id, night_start, night_end, night_tz, daily_limit, daily_limit_tz, exempt_accounts, lease_s,
  worker_stale_after_s
) VALUES (1, '01:30', '07:30', 'Europe/Istanbul', 20, 'Europe/Istanbul', '{}', 900, 90);

-- Reference data: role -> pool, pool -> (kind, phase), run type -> allowed stage transitions.
CREATE TABLE engine.role_pools (
  role text PRIMARY KEY,
  pool text NOT NULL CHECK (pool IN ('general', 'verifier', 'repairer'))
);

INSERT INTO engine.role_pools (role, pool) VALUES
  ('necro_scheduler', 'general'),
  ('necro_verifier', 'verifier'),
  ('necro_repairer', 'repairer');

CREATE TABLE engine.pool_phases (
  pool text NOT NULL CHECK (pool IN ('general', 'verifier', 'repairer')),
  kind text NOT NULL,
  phase text NOT NULL,
  PRIMARY KEY (pool, kind, phase)
);

-- Mirrors claimability.POOL_PHASES, which is the single source of truth: each pool's (kind, phase)
-- pairs. Non-run jobs carry the phase of the pool that owns them. A run job carries the name of
-- its stage, or `route` while the general pool applies the state machine; `queued` and `general`
-- are the phases of a new run job. The report and notification kinds are never routed by the
-- general pool.
INSERT INTO engine.pool_phases (pool, kind, phase) VALUES
  ('general', 'resolve_target', 'general'),
  ('general', 'institution_search', 'general'),
  ('general', 'target_check', 'general'),
  ('general', 'ecosystem_scan', 'general'),
  ('general', 'confidential_cleanup', 'general'),
  ('verifier', 'claim_mapping', 'verifier'),
  ('verifier', 'render_pdf', 'verifier'),
  ('verifier', 'notify', 'verifier'),
  ('verifier', 'notify_digest', 'verifier'),
  ('verifier', 'check_failed_notice', 'verifier'),
  ('verifier', 'confidential_cleanup', 'verifier'),
  ('repairer', 'recipe_learning', 'repairer'),
  ('repairer', 'confidential_cleanup', 'repairer');

-- The stages each pool owns, for every kind of run.
INSERT INTO engine.pool_phases (pool, kind, phase)
SELECT s.pool, k.kind, s.phase
FROM (VALUES ('link_pulse'), ('code_pulse'), ('full_replication')) AS k (kind)
CROSS JOIN (VALUES
  ('general', 'queued'),
  ('general', 'general'),
  ('general', 'resolving'),
  ('general', 'link_check'),
  ('general', 'building_environment'),
  ('general', 'running'),
  ('verifier', 'verifying'),
  ('verifier', 'reported'),
  ('repairer', 'repairing')
) AS s (pool, phase);

-- Every job but the report and notification kinds is routed by the general pool.
INSERT INTO engine.pool_phases (pool, kind, phase)
SELECT 'general', k.kind, 'route'
FROM (VALUES
  ('resolve_target'), ('institution_search'), ('claim_mapping'), ('recipe_learning'),
  ('confidential_cleanup'), ('target_check'), ('link_pulse'), ('ecosystem_scan'),
  ('code_pulse'), ('full_replication')
) AS k (kind);
CREATE TABLE engine.allowed_transitions (
  run_type text NOT NULL CHECK (run_type IN ('link_pulse', 'code_pulse', 'full_replication')),
  from_stage text NOT NULL,
  to_stage text NOT NULL,
  PRIMARY KEY (run_type, from_stage, to_stage)
);

-- Mirrors statemachine.is_allowed over RUN_STAGES: stage order, the repair and verify routes,
-- closing to `reported` and retrying the same stage.
INSERT INTO engine.allowed_transitions (run_type, from_stage, to_stage) VALUES
  ('link_pulse', 'queued', 'queued'),
  ('link_pulse', 'queued', 'resolving'),
  ('link_pulse', 'queued', 'reported'),
  ('link_pulse', 'resolving', 'resolving'),
  ('link_pulse', 'resolving', 'link_check'),
  ('link_pulse', 'resolving', 'reported'),
  ('link_pulse', 'link_check', 'link_check'),
  ('link_pulse', 'link_check', 'reported'),
  ('link_pulse', 'reported', 'reported'),
  ('code_pulse', 'queued', 'queued'),
  ('code_pulse', 'queued', 'resolving'),
  ('code_pulse', 'queued', 'reported'),
  ('code_pulse', 'resolving', 'resolving'),
  ('code_pulse', 'resolving', 'link_check'),
  ('code_pulse', 'resolving', 'reported'),
  ('code_pulse', 'link_check', 'link_check'),
  ('code_pulse', 'link_check', 'building_environment'),
  ('code_pulse', 'link_check', 'repairing'),
  ('code_pulse', 'link_check', 'verifying'),
  ('code_pulse', 'link_check', 'reported'),
  ('code_pulse', 'building_environment', 'building_environment'),
  ('code_pulse', 'building_environment', 'running'),
  ('code_pulse', 'building_environment', 'repairing'),
  ('code_pulse', 'building_environment', 'verifying'),
  ('code_pulse', 'building_environment', 'reported'),
  ('code_pulse', 'running', 'running'),
  ('code_pulse', 'running', 'repairing'),
  ('code_pulse', 'running', 'verifying'),
  ('code_pulse', 'running', 'reported'),
  ('code_pulse', 'repairing', 'repairing'),
  ('code_pulse', 'repairing', 'verifying'),
  ('code_pulse', 'repairing', 'reported'),
  ('code_pulse', 'verifying', 'verifying'),
  ('code_pulse', 'verifying', 'reported'),
  ('code_pulse', 'reported', 'reported'),
  ('full_replication', 'queued', 'queued'),
  ('full_replication', 'queued', 'resolving'),
  ('full_replication', 'queued', 'reported'),
  ('full_replication', 'resolving', 'resolving'),
  ('full_replication', 'resolving', 'link_check'),
  ('full_replication', 'resolving', 'reported'),
  ('full_replication', 'link_check', 'link_check'),
  ('full_replication', 'link_check', 'building_environment'),
  ('full_replication', 'link_check', 'repairing'),
  ('full_replication', 'link_check', 'verifying'),
  ('full_replication', 'link_check', 'reported'),
  ('full_replication', 'building_environment', 'building_environment'),
  ('full_replication', 'building_environment', 'running'),
  ('full_replication', 'building_environment', 'repairing'),
  ('full_replication', 'building_environment', 'verifying'),
  ('full_replication', 'building_environment', 'reported'),
  ('full_replication', 'running', 'running'),
  ('full_replication', 'running', 'repairing'),
  ('full_replication', 'running', 'verifying'),
  ('full_replication', 'running', 'reported'),
  ('full_replication', 'repairing', 'repairing'),
  ('full_replication', 'repairing', 'verifying'),
  ('full_replication', 'repairing', 'reported'),
  ('full_replication', 'verifying', 'verifying'),
  ('full_replication', 'verifying', 'reported'),
  ('full_replication', 'reported', 'reported');

-- ---------------------------------------------------------------------------------------------
-- triggers
-- ---------------------------------------------------------------------------------------------

CREATE FUNCTION engine.runs_outcome_once() RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
  -- The one change allowed: an open run that closes check_failed drops the outcome the router
  -- stored on entering `reported` (a closed check_failed run has no outcome, R8.2).
  v_dropped boolean := COALESCE(
    OLD.closed_reason IS NULL AND NEW.closed_reason = 'check_failed'
      AND NEW.outcome IS NULL AND NEW.reason_code IS NULL,
    false);
BEGIN
  IF OLD.outcome IS NOT NULL AND NEW.outcome IS DISTINCT FROM OLD.outcome AND NOT v_dropped THEN
    RAISE EXCEPTION 'runs.outcome is set once' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF OLD.reason_code IS NOT NULL AND NEW.reason_code IS DISTINCT FROM OLD.reason_code
     AND NOT v_dropped THEN
    RAISE EXCEPTION 'runs.reason_code is set once' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END;
$$;

CREATE FUNCTION engine.confidential_fixed() RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF NEW.confidential IS DISTINCT FROM OLD.confidential THEN
    RAISE EXCEPTION 'confidential is fixed at insert' USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END;
$$;

REVOKE EXECUTE ON FUNCTION engine.runs_outcome_once(), engine.confidential_fixed()
  FROM PUBLIC, anon, authenticated;

CREATE TRIGGER runs_outcome_once BEFORE UPDATE ON public.runs
  FOR EACH ROW EXECUTE FUNCTION engine.runs_outcome_once();
CREATE TRIGGER jobs_confidential_fixed BEFORE UPDATE ON public.jobs
  FOR EACH ROW EXECUTE FUNCTION engine.confidential_fixed();
CREATE TRIGGER runs_confidential_fixed BEFORE UPDATE ON public.runs
  FOR EACH ROW EXECUTE FUNCTION engine.confidential_fixed();

-- ---------------------------------------------------------------------------------------------
-- view
-- ---------------------------------------------------------------------------------------------

-- The view runs as its caller, who has no access to schema `engine`; the staleness threshold
-- (the single worker_stale_after of scheduler_config) is read through this definer function.
CREATE FUNCTION public.worker_stale_after() RETURNS interval
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
  SELECT make_interval(secs => worker_stale_after_s) FROM engine.scheduler_config WHERE id = 1
$$;

REVOKE EXECUTE ON FUNCTION public.worker_stale_after() FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.worker_stale_after() TO authenticated, necro_scheduler;

CREATE VIEW public.worker_status WITH (security_invoker = true) AS
SELECT h.worker_id, h.pool, h.host, h.version, h.started_at, h.last_seen_at, h.current_job_id,
       h.state, h.private_key_configured,
       (now() - h.last_seen_at > public.worker_stale_after()) AS stale
FROM public.worker_heartbeats AS h;

-- ---------------------------------------------------------------------------------------------
-- row level security and grants
-- ---------------------------------------------------------------------------------------------

ALTER TABLE public.jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.run_stages ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.worker_heartbeats ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.jobs, public.runs, public.run_stages, public.worker_heartbeats,
  public.worker_status FROM anon, authenticated;
GRANT SELECT ON public.jobs, public.runs, public.run_stages, public.worker_heartbeats,
  public.worker_status TO authenticated;

GRANT SELECT, INSERT, UPDATE, DELETE ON
  public.jobs, public.runs, public.run_stages, public.worker_heartbeats,
  engine.target_schedules, engine.target_digests, engine.ecosystem_events,
  engine.submission_intakes, engine.cleanup_states, engine.operator_alerts
  TO necro_scheduler;
-- The reference tables are read-only for every engine role: the intake process connects as
-- necro_scheduler and is network-facing, so it must not be able to change the night window, the
-- daily limit, the role-to-pool map, the pool phases or the allowed stage transitions. The
-- worker's rewrite of scheduler_config goes through engine.set_scheduler_config (functions
-- migration); the other three tables change only by migration.
GRANT SELECT ON
  engine.scheduler_config, engine.role_pools, engine.pool_phases, engine.allowed_transitions
  TO necro_scheduler;
GRANT SELECT ON public.worker_status TO necro_scheduler;

GRANT SELECT ON public.runs, public.run_stages TO necro_verifier;
GRANT SELECT ON public.runs, public.run_stages, public.jobs TO necro_reporter;
GRANT SELECT (id, achieved_level), UPDATE (achieved_level) ON public.runs TO necro_code_pulse;

-- Row level security filters every role without BYPASSRLS, so each engine role needs a policy that
-- matches its grants above and no more (R24). Column privileges still limit necro_code_pulse to
-- id and achieved_level. anon and authenticated get no policy here; web-panel adds theirs.
CREATE POLICY engine_scheduler_all ON public.jobs
  FOR ALL TO necro_scheduler USING (true) WITH CHECK (true);
CREATE POLICY engine_scheduler_all ON public.runs
  FOR ALL TO necro_scheduler USING (true) WITH CHECK (true);
CREATE POLICY engine_scheduler_all ON public.run_stages
  FOR ALL TO necro_scheduler USING (true) WITH CHECK (true);
CREATE POLICY engine_scheduler_all ON public.worker_heartbeats
  FOR ALL TO necro_scheduler USING (true) WITH CHECK (true);

CREATE POLICY engine_verifier_select ON public.runs FOR SELECT TO necro_verifier USING (true);
CREATE POLICY engine_verifier_select ON public.run_stages FOR SELECT TO necro_verifier USING (true);

CREATE POLICY engine_reporter_select ON public.runs FOR SELECT TO necro_reporter USING (true);
CREATE POLICY engine_reporter_select ON public.run_stages FOR SELECT TO necro_reporter USING (true);
CREATE POLICY engine_reporter_select ON public.jobs FOR SELECT TO necro_reporter USING (true);

CREATE POLICY engine_code_pulse_select ON public.runs FOR SELECT TO necro_code_pulse USING (true);
CREATE POLICY engine_code_pulse_update ON public.runs
  FOR UPDATE TO necro_code_pulse USING (true) WITH CHECK (true);
