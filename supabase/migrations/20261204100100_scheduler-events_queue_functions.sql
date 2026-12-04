-- scheduler-events queue functions (owner: scheduler-events spec).
-- Every function is SECURITY DEFINER with a fixed search_path and runs as the migration owner, who
-- owns the tables and so is not filtered by row level security. The caller's worker pool comes
-- from the database role through engine.role_pools, never from an argument. Inside a definer
-- function current_user is the owner, so the caller is read from the `role` setting (set by SET
-- ROLE, as PostgREST and the tests do) and, when no role was set, from session_user (the role a
-- worker logs in with). SET ROLE only reaches roles the session may already use.

-- ---------------------------------------------------------------------------------------------
-- helpers (no grants: only the definer functions below and enqueue_job call them)
-- ---------------------------------------------------------------------------------------------

CREATE FUNCTION engine.caller_role() RETURNS text
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_role text := current_setting('role');
BEGIN
  IF v_role = 'none' THEN
    RETURN session_user::text;
  END IF;
  RETURN v_role;
END;
$$;

-- Claim rank of a job kind, highest priority first; mirrors claimability priority_rank (R2.1).
CREATE FUNCTION engine.job_priority(p_kind text) RETURNS int
LANGUAGE sql
IMMUTABLE
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
  SELECT CASE p_kind
    WHEN 'resolve_target' THEN 0
    WHEN 'institution_search' THEN 1
    WHEN 'claim_mapping' THEN 2
    WHEN 'check_failed_notice' THEN 3
    WHEN 'notify' THEN 4
    WHEN 'render_pdf' THEN 5
    WHEN 'recipe_learning' THEN 6
    WHEN 'confidential_cleanup' THEN 7
    WHEN 'notify_digest' THEN 8
    WHEN 'target_check' THEN 9
    WHEN 'link_pulse' THEN 9
    WHEN 'ecosystem_scan' THEN 9
    WHEN 'code_pulse' THEN 10
    WHEN 'full_replication' THEN 11
  END
$$;

-- Stores a stage result for a run: it ends the open row the executor started for the same stage
-- and start time (so a stage has one row), and inserts a new row when there is none. Used by
-- complete_phase and by the pool-safe end_stage below.
CREATE FUNCTION engine.store_stage_row(p_run uuid, p_worker text, p_result jsonb) RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
BEGIN
  UPDATE public.run_stages AS s
  SET ended_at = (p_result->>'ended_at')::timestamptz,
      duration_s = (p_result->>'duration_s')::double precision,
      outcome = p_result->>'outcome',
      error_class = p_result->>'error_class',
      reason_code = p_result->>'reason_code',
      details = CASE WHEN jsonb_typeof(p_result->'details') = 'object' THEN p_result->'details' END,
      log_store = p_result->>'log_store',
      log_key = p_result->>'log_key',
      tokens = CASE WHEN jsonb_typeof(p_result->'tokens') = 'object' THEN p_result->'tokens' END,
      cost_usd = (p_result->>'cost_usd')::numeric,
      cpu_s = (p_result->>'cpu_s')::double precision,
      worker_id = p_worker
  WHERE s.id = (
    SELECT o.id FROM public.run_stages AS o
    WHERE o.run_id = p_run
      AND o.stage = p_result->>'stage'
      AND o.started_at = (p_result->>'started_at')::timestamptz
      AND o.ended_at IS NULL
    ORDER BY o.id
    LIMIT 1
  );
  IF FOUND THEN
    RETURN;
  END IF;
  INSERT INTO public.run_stages (
    run_id, stage, started_at, ended_at, duration_s, outcome, error_class, reason_code,
    details, log_store, log_key, tokens, cost_usd, cpu_s, worker_id
  ) VALUES (
    p_run,
    p_result->>'stage',
    (p_result->>'started_at')::timestamptz,
    (p_result->>'ended_at')::timestamptz,
    (p_result->>'duration_s')::double precision,
    p_result->>'outcome',
    p_result->>'error_class',
    p_result->>'reason_code',
    CASE WHEN jsonb_typeof(p_result->'details') = 'object' THEN p_result->'details' END,
    p_result->>'log_store',
    p_result->>'log_key',
    CASE WHEN jsonb_typeof(p_result->'tokens') = 'object' THEN p_result->'tokens' END,
    (p_result->>'cost_usd')::numeric,
    (p_result->>'cpu_s')::double precision,
    p_worker
  );
END;
$$;

REVOKE EXECUTE ON FUNCTION engine.caller_role(), engine.job_priority(text),
  engine.store_stage_row(uuid, text, jsonb)
  FROM PUBLIC, anon, authenticated;

-- ---------------------------------------------------------------------------------------------
-- claim, lease, release, phase completion
-- ---------------------------------------------------------------------------------------------

-- Claims the next job of the caller's pool (R1.2, R1.4, R2, R6.2, R13.2, R13.5, R17, R23.1).
-- The rules agree with claimability.claimable and claimability.pick. A night window whose start
-- equals its end makes no night-only job claimable.
CREATE FUNCTION engine.claim_job(p_worker text, p_now timestamptz) RETURNS SETOF public.jobs
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_role text := engine.caller_role();
  v_pool text;
  v_cfg engine.scheduler_config%ROWTYPE;
  v_local time;
  v_night boolean;
  v_today date;
  v_job public.jobs;
BEGIN
  SELECT pool INTO v_pool FROM engine.role_pools WHERE role = v_role;
  IF v_pool IS NULL THEN
    RAISE EXCEPTION 'role % has no worker pool', v_role USING ERRCODE = 'insufficient_privilege';
  END IF;
  SELECT * INTO v_cfg FROM engine.scheduler_config WHERE id = 1;
  v_local := (p_now AT TIME ZONE v_cfg.night_tz)::time;
  v_night := CASE
    WHEN v_cfg.night_start = v_cfg.night_end THEN NULL
    WHEN v_cfg.night_start < v_cfg.night_end
      THEN v_local >= v_cfg.night_start AND v_local < v_cfg.night_end
    ELSE v_local >= v_cfg.night_start OR v_local < v_cfg.night_end
  END;
  v_today := (p_now AT TIME ZONE v_cfg.daily_limit_tz)::date;

  SELECT j.* INTO v_job
  FROM public.jobs AS j
  WHERE (
      (j.status IN ('queued', 'deferred') AND j.available_at <= p_now)
      OR (j.status = 'claimed' AND j.lease_expires_at IS NOT NULL AND j.lease_expires_at <= p_now)
    )
    -- Kind and phase belong to the pool: the seeded rows, plus the phases claimability.POOL_PHASES
    -- adds (new run jobs, every stage a pool owns for any run kind, `route` for general).
    AND (
      EXISTS (
        SELECT 1 FROM engine.pool_phases AS pp
        WHERE pp.pool = v_pool AND pp.kind = j.kind AND pp.phase = j.phase
      )
      OR (v_pool = 'general' AND j.phase = 'route'
          AND j.kind NOT IN ('render_pdf', 'notify', 'notify_digest', 'check_failed_notice'))
      OR (j.kind IN ('link_pulse', 'code_pulse', 'full_replication') AND (
            (v_pool = 'general' AND j.phase IN (
              'queued', 'general', 'resolving', 'link_check', 'building_environment', 'running'))
            OR (v_pool = 'verifier' AND j.phase IN ('verifying', 'reported'))
            OR (v_pool = 'repairer' AND j.phase = 'repairing')))
    )
    -- Night window (R2.2, R2.3); the other sources of code_pulse run at any time (R2.4).
    AND (
      NOT (j.kind = 'full_replication'
           OR (j.kind = 'code_pulse' AND j.request_source IN ('schedule', 'event', 'catch_up')))
      OR v_night IS TRUE
    )
    -- One open run per paper: another run's paper holds the job (R6.2, R13.5).
    AND NOT (
      j.kind IN ('link_pulse', 'code_pulse', 'full_replication')
      AND j.paper_id IS NOT NULL
      AND EXISTS (
        SELECT 1 FROM public.runs AS r
        WHERE r.paper_id = j.paper_id AND r.closed_reason IS NULL AND r.stage <> 'reported'
          AND r.id IS DISTINCT FROM j.run_id
      )
    )
    -- Daily limit: only a first claim is held; re-claims are not (R17.1, R17.2, R17.5).
    AND NOT (
      j.kind IN ('link_pulse', 'code_pulse', 'full_replication')
      AND j.first_claimed_at IS NULL
      AND j.requesting_account IS NOT NULL
      AND NOT (j.requesting_account = ANY (v_cfg.exempt_accounts))
      AND (
        SELECT count(*) FROM public.jobs AS c
        WHERE c.kind IN ('link_pulse', 'code_pulse', 'full_replication')
          AND c.requesting_account = j.requesting_account
          AND c.first_claimed_at IS NOT NULL
          AND (c.first_claimed_at AT TIME ZONE v_cfg.daily_limit_tz)::date = v_today
      ) >= v_cfg.daily_limit
    )
  ORDER BY engine.job_priority(j.kind), j.available_at, j.id
  LIMIT 1
  FOR UPDATE OF j SKIP LOCKED;

  IF NOT FOUND THEN
    RETURN;
  END IF;

  UPDATE public.jobs
  SET status = 'claimed',
      lease_owner = p_worker,
      lease_expires_at = p_now + make_interval(secs => v_cfg.lease_s),
      first_claimed_at = COALESCE(first_claimed_at, p_now),
      attempt_count = attempt_count + CASE WHEN v_job.status = 'claimed' THEN 1 ELSE 0 END,
      reason = CASE WHEN reason = 'daily_limit' THEN NULL ELSE reason END,
      updated_at = p_now
  WHERE id = v_job.id
  RETURNING * INTO v_job;
  RETURN NEXT v_job;
END;
$$;

-- Extends the lease for the current owner only (R1.3, R1.5).
CREATE FUNCTION engine.renew_lease(p_job uuid, p_worker text, p_now timestamptz) RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_role text := engine.caller_role();
BEGIN
  IF NOT EXISTS (SELECT 1 FROM engine.role_pools WHERE role = v_role) THEN
    RAISE EXCEPTION 'role % has no worker pool', v_role USING ERRCODE = 'insufficient_privilege';
  END IF;
  UPDATE public.jobs
  SET lease_expires_at = p_now + make_interval(
        secs => (SELECT lease_s FROM engine.scheduler_config WHERE id = 1)),
      updated_at = p_now
  WHERE id = p_job AND status = 'claimed' AND lease_owner = p_worker;
  RETURN FOUND;
END;
$$;

-- Puts a claimed job back in the queue without counting a retry (stop signal, R14.4).
CREATE FUNCTION engine.release_job(p_job uuid, p_worker text) RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_role text := engine.caller_role();
BEGIN
  IF NOT EXISTS (SELECT 1 FROM engine.role_pools WHERE role = v_role) THEN
    RAISE EXCEPTION 'role % has no worker pool', v_role USING ERRCODE = 'insufficient_privilege';
  END IF;
  UPDATE public.jobs
  SET status = 'queued', lease_owner = NULL, lease_expires_at = NULL, updated_at = now()
  WHERE id = p_job AND status = 'claimed' AND lease_owner = p_worker;
END;
$$;

-- Stores a stage result and hands the job to the `route` phase (design "Store and queue").
-- A run job stores one run_stages row from p_result (keys: stage, started_at, ended_at,
-- duration_s, outcome, error_class, reason_code, details, log_store, log_key, tokens, cost_usd,
-- cpu_s); any other job keeps p_result as its result. Only the lease owner may call it.
CREATE FUNCTION engine.complete_phase(p_job uuid, p_worker text, p_result jsonb) RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_role text := engine.caller_role();
  v_job public.jobs;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM engine.role_pools WHERE role = v_role) THEN
    RAISE EXCEPTION 'role % has no worker pool', v_role USING ERRCODE = 'insufficient_privilege';
  END IF;
  SELECT * INTO v_job FROM public.jobs
  WHERE id = p_job AND status = 'claimed' AND lease_owner = p_worker
  FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'job % is not leased by %', p_job, p_worker
      USING ERRCODE = 'object_not_in_prerequisite_state';
  END IF;

  IF v_job.kind IN ('link_pulse', 'code_pulse', 'full_replication') AND v_job.run_id IS NOT NULL THEN
    IF p_result->>'stage' IS NULL THEN
      RAISE EXCEPTION 'stage result without a stage' USING ERRCODE = 'invalid_parameter_value';
    END IF;
    PERFORM engine.store_stage_row(v_job.run_id, p_worker, p_result);
    UPDATE public.jobs
    SET phase = 'route', status = 'queued', available_at = now(), lease_owner = NULL,
        lease_expires_at = NULL, updated_at = now()
    WHERE id = p_job;
  ELSE
    UPDATE public.jobs
    SET result = p_result, phase = 'route', status = 'queued', available_at = now(),
        lease_owner = NULL, lease_expires_at = NULL, updated_at = now()
    WHERE id = p_job;
  END IF;
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- heartbeat and private key readiness
-- ---------------------------------------------------------------------------------------------

-- Upserts the worker's heartbeat row; the pool comes from the role (R14.2). A worker id that
-- belongs to another pool is refused.
CREATE FUNCTION engine.heartbeat(
  p_worker text, p_host text, p_version text, p_job uuid, p_state text, p_private_key boolean
) RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_role text := engine.caller_role();
  v_pool text;
BEGIN
  SELECT pool INTO v_pool FROM engine.role_pools WHERE role = v_role;
  IF v_pool IS NULL THEN
    RAISE EXCEPTION 'role % has no worker pool', v_role USING ERRCODE = 'insufficient_privilege';
  END IF;
  INSERT INTO public.worker_heartbeats AS h (
    worker_id, pool, host, version, started_at, last_seen_at, current_job_id, state,
    private_key_configured
  ) VALUES (
    p_worker, v_pool, p_host, p_version, now(), now(), p_job, p_state, COALESCE(p_private_key, false)
  )
  ON CONFLICT (worker_id) DO UPDATE
  SET host = EXCLUDED.host,
      version = EXCLUDED.version,
      last_seen_at = EXCLUDED.last_seen_at,
      current_job_id = EXCLUDED.current_job_id,
      state = EXCLUDED.state,
      private_key_configured = EXCLUDED.private_key_configured
  WHERE h.pool = EXCLUDED.pool;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'worker % belongs to another pool', p_worker
      USING ERRCODE = 'insufficient_privilege';
  END IF;
END;
$$;

-- True only when both the verifier and the repairer pool have a fresh running worker that
-- reports a private key (R16.9, Decision 5).
CREATE FUNCTION engine.private_key_ready(p_now timestamptz) RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
STABLE
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_stale interval;
BEGIN
  SELECT make_interval(secs => worker_stale_after_s) INTO v_stale
  FROM engine.scheduler_config WHERE id = 1;
  RETURN (
    SELECT count(DISTINCT h.pool) = 2
    FROM public.worker_heartbeats AS h
    WHERE h.pool IN ('verifier', 'repairer')
      AND h.state = 'running'
      AND h.private_key_configured
      AND p_now - h.last_seen_at <= v_stale
  );
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- run-derived jobs
-- ---------------------------------------------------------------------------------------------

-- Enqueues a job derived from a run; confidential and the identifiers are copied from the run
-- (R22.2). The allowed kinds depend on the caller's role (Decision 6).
CREATE FUNCTION engine.enqueue_follow_up(p_kind text, p_run_id uuid, p_payload jsonb) RETURNS uuid
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_role text := engine.caller_role();
  v_run public.runs;
  v_parent public.jobs;
  v_phase text;
  v_key text;
  v_id uuid;
BEGIN
  IF NOT (
    (v_role = 'necro_scheduler' AND p_kind IN (
      'claim_mapping', 'recipe_learning', 'confidential_cleanup', 'render_pdf',
      'check_failed_notice'))
    OR (v_role = 'necro_verifier' AND p_kind = 'notify')
  ) THEN
    RAISE EXCEPTION 'role % may not enqueue % jobs', v_role, p_kind
      USING ERRCODE = 'insufficient_privilege';
  END IF;

  IF p_run_id IS NOT NULL THEN
    SELECT * INTO v_run FROM public.runs WHERE id = p_run_id;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'run % does not exist', p_run_id USING ERRCODE = 'foreign_key_violation';
    END IF;
    SELECT * INTO v_parent FROM public.jobs WHERE id = v_run.job_id;
  ELSIF p_kind <> 'notify' THEN
    RAISE EXCEPTION '% needs a run', p_kind USING ERRCODE = 'invalid_parameter_value';
  END IF;

  v_phase := CASE p_kind
    WHEN 'recipe_learning' THEN 'repairer'
    WHEN 'confidential_cleanup' THEN 'general'
    ELSE 'verifier'
  END;
  v_key := CASE WHEN p_kind = 'notify' THEN NULL ELSE 'run:' || p_run_id::text END;

  INSERT INTO public.jobs (
    kind, phase, status, target_id, paper_id, run_id, parent_job_id, journal_space_id,
    requested_level, confidential, requesting_account, priority, dedupe_key, payload
  ) VALUES (
    p_kind, v_phase, 'queued', v_run.target_id, v_run.paper_id, p_run_id, v_parent.id,
    v_run.journal_space_id, v_run.requested_level, COALESCE(v_run.confidential, false),
    v_parent.requesting_account, engine.job_priority(p_kind), v_key,
    COALESCE(p_payload, '{}'::jsonb)
      || jsonb_strip_nulls(jsonb_build_object('run_id', p_run_id, 'paper_id', v_run.paper_id))
  )
  ON CONFLICT DO NOTHING
  RETURNING id INTO v_id;
  IF v_id IS NOT NULL THEN
    RETURN v_id;
  END IF;

  -- Already there: the one queued notify, the open job of this run, or the run's one job of the
  -- kinds that exist once per run (R23.5, R3.3).
  IF p_kind = 'notify' THEN
    SELECT id INTO v_id FROM public.jobs WHERE kind = 'notify' AND status = 'queued';
  ELSE
    SELECT id INTO v_id FROM public.jobs
    WHERE kind = p_kind AND dedupe_key = v_key AND status IN ('queued', 'claimed', 'deferred');
    IF v_id IS NULL THEN
      SELECT id INTO v_id FROM public.jobs WHERE kind = p_kind AND run_id = p_run_id
      ORDER BY created_at DESC LIMIT 1;
    END IF;
  END IF;
  RETURN v_id;
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- grants (R24.3)
-- ---------------------------------------------------------------------------------------------

REVOKE EXECUTE ON FUNCTION
  engine.claim_job(text, timestamptz),
  engine.renew_lease(uuid, text, timestamptz),
  engine.release_job(uuid, text),
  engine.complete_phase(uuid, text, jsonb),
  engine.heartbeat(text, text, text, uuid, text, boolean),
  engine.private_key_ready(timestamptz),
  engine.enqueue_follow_up(text, uuid, jsonb)
  FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION
  engine.claim_job(text, timestamptz),
  engine.renew_lease(uuid, text, timestamptz),
  engine.release_job(uuid, text),
  engine.complete_phase(uuid, text, jsonb),
  engine.heartbeat(text, text, text, uuid, text, boolean)
  TO necro_scheduler, necro_verifier, necro_repairer;

GRANT EXECUTE ON FUNCTION engine.private_key_ready(timestamptz) TO necro_scheduler;
GRANT EXECUTE ON FUNCTION engine.enqueue_follow_up(text, uuid, jsonb)
  TO necro_scheduler, necro_verifier;

-- ---------------------------------------------------------------------------------------------
-- pool-safe functions for the verifier and repairer pools (review follow-up fx11)
-- ---------------------------------------------------------------------------------------------

-- necro_verifier and necro_repairer hold no grant on the queue tables, and a compose service of
-- those pools holds no necro_scheduler DSN. Everything those pools do with the queue beyond claim,
-- renew, release and complete_phase goes through the functions below: read the run and its stage
-- rows, start and end a stage row, requeue or finish a job, and read and write the cleanup states
-- of a confidential run. Each one names the worker and acts only on a job that worker holds the
-- lease of (a claimed job whose lease_owner is the worker, of a kind and phase the caller's pool
-- owns), so a role reaches only the run and the job it is working on. The pool comes from the
-- database role, never from an argument. The functions are granted to those two roles only.
-- search_path puts pg_catalog first and pg_temp last, and every table name is qualified.

CREATE FUNCTION engine.caller_pool() RETURNS text
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_role text := engine.caller_role();
  v_pool text;
BEGIN
  SELECT rp.pool INTO v_pool FROM engine.role_pools AS rp WHERE rp.role = v_role;
  IF v_pool IS NULL THEN
    RAISE EXCEPTION 'role % has no worker pool', v_role USING ERRCODE = 'insufficient_privilege';
  END IF;
  RETURN v_pool;
END;
$$;

-- The job of the run that p_worker holds the lease of, in a phase the caller's pool owns.
CREATE FUNCTION engine.leased_run_job(p_run uuid, p_worker text) RETURNS public.jobs
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_pool text := engine.caller_pool();
  v_job public.jobs;
BEGIN
  SELECT j.* INTO v_job
  FROM public.jobs AS j
  WHERE j.run_id = p_run
    AND j.status = 'claimed'
    AND j.lease_owner = p_worker
    AND EXISTS (
      SELECT 1 FROM engine.pool_phases AS pp
      WHERE pp.pool = v_pool AND pp.kind = j.kind AND pp.phase = j.phase
    )
  ORDER BY j.updated_at DESC, j.id
  LIMIT 1;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'run % has no job leased by % in pool %', p_run, p_worker, v_pool
      USING ERRCODE = 'object_not_in_prerequisite_state';
  END IF;
  RETURN v_job;
END;
$$;

-- The leased confidential_cleanup job of a confidential run that is closed; nothing else may touch
-- the cleanup states or the stage log pointers of a run.
CREATE FUNCTION engine.leased_cleanup_job(p_run uuid, p_worker text) RETURNS public.jobs
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_job public.jobs;
BEGIN
  v_job := engine.leased_run_job(p_run, p_worker);
  IF v_job.kind <> 'confidential_cleanup' OR NOT EXISTS (
    SELECT 1 FROM public.runs AS r
    WHERE r.id = p_run AND r.confidential AND r.closed_reason IS NOT NULL
  ) THEN
    RAISE EXCEPTION 'run % is not a closed confidential run with a leased cleanup job', p_run
      USING ERRCODE = 'object_not_in_prerequisite_state';
  END IF;
  RETURN v_job;
END;
$$;

-- The job to requeue or finish: leased by p_worker, or one of the report and notification jobs
-- that complete_phase already handed back (nobody claims those in phase route, so the verifier
-- ends them from their stored result). The kind must belong to the caller's pool.
CREATE FUNCTION engine.pool_settle_job(p_job uuid, p_worker text) RETURNS public.jobs
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_pool text := engine.caller_pool();
  v_job public.jobs;
BEGIN
  SELECT j.* INTO v_job FROM public.jobs AS j WHERE j.id = p_job FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'job % does not exist', p_job USING ERRCODE = 'object_not_in_prerequisite_state';
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM engine.pool_phases AS pp WHERE pp.pool = v_pool AND pp.kind = v_job.kind
  ) THEN
    RAISE EXCEPTION 'pool % does not own % jobs', v_pool, v_job.kind
      USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF v_job.status = 'claimed' AND v_job.lease_owner = p_worker THEN
    RETURN v_job;
  END IF;
  IF v_pool = 'verifier'
     AND v_job.status = 'queued' AND v_job.phase = 'route' AND v_job.lease_owner IS NULL
     AND v_job.kind IN ('render_pdf', 'notify', 'notify_digest', 'check_failed_notice') THEN
    RETURN v_job;
  END IF;
  RAISE EXCEPTION 'job % is not leased by %', p_job, p_worker
    USING ERRCODE = 'object_not_in_prerequisite_state';
END;
$$;

-- The run of a job the worker holds (R4.1, R5.2).
CREATE FUNCTION engine.pool_run(p_run uuid, p_worker text) RETURNS SETOF public.runs
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
BEGIN
  PERFORM engine.leased_run_job(p_run, p_worker);
  RETURN QUERY SELECT r.* FROM public.runs AS r WHERE r.id = p_run;
END;
$$;

CREATE FUNCTION engine.pool_stage_rows(p_run uuid, p_worker text) RETURNS SETOF public.run_stages
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
BEGIN
  PERFORM engine.leased_run_job(p_run, p_worker);
  RETURN QUERY
    SELECT s.* FROM public.run_stages AS s WHERE s.run_id = p_run
    ORDER BY s.started_at NULLS FIRST, s.ended_at NULLS LAST, s.id;
END;
$$;

-- Opens the stage row of the leased job's own stage (outcome `started`, R5.2).
CREATE FUNCTION engine.pool_start_stage(p_run uuid, p_worker text, p_stage text, p_now timestamptz)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_job public.jobs;
BEGIN
  v_job := engine.leased_run_job(p_run, p_worker);
  IF v_job.kind NOT IN ('link_pulse', 'code_pulse', 'full_replication')
     OR v_job.phase IS DISTINCT FROM p_stage THEN
    RAISE EXCEPTION 'job % cannot start stage %', v_job.id, p_stage
      USING ERRCODE = 'invalid_parameter_value';
  END IF;
  INSERT INTO public.run_stages (run_id, stage, started_at, outcome, worker_id)
  VALUES (p_run, p_stage, p_now, 'started', p_worker);
END;
$$;

-- Ends a stage row (the keys of complete_phase's result). A pool ends a row of its own stage, or
-- marks any open row of the run `interrupted` when its worker died (R5.2).
CREATE FUNCTION engine.pool_end_stage(p_run uuid, p_worker text, p_result jsonb) RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_job public.jobs;
BEGIN
  v_job := engine.leased_run_job(p_run, p_worker);
  IF p_result->>'stage' IS NULL THEN
    RAISE EXCEPTION 'stage result without a stage' USING ERRCODE = 'invalid_parameter_value';
  END IF;
  IF p_result->>'stage' IS DISTINCT FROM v_job.phase
     AND p_result->>'outcome' IS DISTINCT FROM 'interrupted' THEN
    RAISE EXCEPTION 'job % cannot end a row of stage %', v_job.id, p_result->>'stage'
      USING ERRCODE = 'invalid_parameter_value';
  END IF;
  PERFORM engine.store_stage_row(p_run, p_worker, p_result);
END;
$$;

-- Queues a job again at one of the phases of its kind (the router's and the executor's requeue).
CREATE FUNCTION engine.pool_requeue(
  p_job uuid, p_worker text, p_phase text, p_available_at timestamptz, p_reason text,
  p_count_retry boolean
) RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_job public.jobs;
BEGIN
  v_job := engine.pool_settle_job(p_job, p_worker);
  IF NOT EXISTS (
    SELECT 1 FROM engine.pool_phases AS pp WHERE pp.kind = v_job.kind AND pp.phase = p_phase
  ) THEN
    RAISE EXCEPTION 'phase % is not a phase of % jobs', p_phase, v_job.kind
      USING ERRCODE = 'invalid_parameter_value';
  END IF;
  UPDATE public.jobs
  SET status = 'queued', phase = p_phase, available_at = p_available_at, lease_owner = NULL,
      lease_expires_at = NULL,
      attempt_count = attempt_count + CASE WHEN p_count_retry THEN 1 ELSE 0 END,
      reason = p_reason, updated_at = now()
  WHERE id = v_job.id;
END;
$$;

-- Ends a job that is not a run job; the router ends run jobs (general pool).
CREATE FUNCTION engine.pool_finish(p_job uuid, p_worker text, p_status text, p_result jsonb)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_job public.jobs;
BEGIN
  IF p_status NOT IN ('done', 'failed', 'check_failed') THEN
    RAISE EXCEPTION '% is not a final status', p_status USING ERRCODE = 'invalid_parameter_value';
  END IF;
  v_job := engine.pool_settle_job(p_job, p_worker);
  IF v_job.kind IN ('link_pulse', 'code_pulse', 'full_replication') THEN
    RAISE EXCEPTION 'a pool does not end % jobs', v_job.kind USING ERRCODE = 'insufficient_privilege';
  END IF;
  UPDATE public.jobs
  SET status = p_status, lease_owner = NULL, lease_expires_at = NULL,
      result = COALESCE(p_result, '{}'::jsonb), updated_at = now()
  WHERE id = v_job.id;
END;
$$;

-- The leased cleanup job (attempt count and phase), read by the last phase to decide the retry.
CREATE FUNCTION engine.pool_cleanup_job(p_job uuid, p_worker text)
RETURNS TABLE (
  id uuid, run_id uuid, status text, phase text, attempt_count int, updated_at timestamptz
)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_pool text := engine.caller_pool();
BEGIN
  RETURN QUERY
    SELECT j.id, j.run_id, j.status, j.phase, j.attempt_count, j.updated_at
    FROM public.jobs AS j
    WHERE j.id = p_job AND j.kind = 'confidential_cleanup' AND j.status = 'claimed'
      AND j.lease_owner = p_worker
      AND EXISTS (
        SELECT 1 FROM engine.pool_phases AS pp
        WHERE pp.pool = v_pool AND pp.kind = j.kind AND pp.phase = j.phase
      );
  IF NOT FOUND THEN
    RAISE EXCEPTION 'cleanup job % is not leased by %', p_job, p_worker
      USING ERRCODE = 'object_not_in_prerequisite_state';
  END IF;
END;
$$;

CREATE FUNCTION engine.pool_intake_for_run(p_run uuid, p_worker text) RETURNS uuid
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_intake uuid;
BEGIN
  PERFORM engine.leased_cleanup_job(p_run, p_worker);
  SELECT i.id INTO v_intake
  FROM engine.submission_intakes AS i
  JOIN public.runs AS r ON r.job_id = i.job_id
  WHERE r.id = p_run
  LIMIT 1;
  RETURN v_intake;
END;
$$;

CREATE FUNCTION engine.pool_cleanup_states(p_run uuid, p_worker text)
RETURNS SETOF engine.cleanup_states
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
BEGIN
  PERFORM engine.leased_cleanup_job(p_run, p_worker);
  RETURN QUERY
    SELECT c.* FROM engine.cleanup_states AS c WHERE c.run_id = p_run ORDER BY c.participant;
END;
$$;

-- Records one participant's result; the pool is the caller's, and a participant row that another
-- pool wrote is not overwritten.
CREATE FUNCTION engine.pool_record_cleanup(
  p_run uuid, p_worker text, p_participant text, p_state text, p_error text, p_now timestamptz
) RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_pool text := engine.caller_pool();
BEGIN
  PERFORM engine.leased_cleanup_job(p_run, p_worker);
  IF p_participant !~ '^[a-z][a-z0-9_]{0,62}$' THEN
    RAISE EXCEPTION 'invalid cleanup participant name' USING ERRCODE = 'invalid_parameter_value';
  END IF;
  IF p_state NOT IN ('pending', 'done', 'failed') THEN
    RAISE EXCEPTION 'invalid cleanup state' USING ERRCODE = 'invalid_parameter_value';
  END IF;
  INSERT INTO engine.cleanup_states AS c (
    run_id, participant, pool, state, attempts, last_error, updated_at
  ) VALUES (p_run, p_participant, v_pool, p_state, 1, p_error, p_now)
  ON CONFLICT (run_id, participant) DO UPDATE
  SET state = EXCLUDED.state, attempts = c.attempts + 1, last_error = EXCLUDED.last_error,
      updated_at = EXCLUDED.updated_at
  WHERE c.pool IS NOT DISTINCT FROM EXCLUDED.pool;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'cleanup participant % of run % belongs to another pool', p_participant, p_run
      USING ERRCODE = 'insufficient_privilege';
  END IF;
END;
$$;

-- Clears the log pointers of the run's stage rows once every log object is gone (R21.2).
CREATE FUNCTION engine.pool_clear_stage_logs(p_run uuid, p_worker text) RETURNS int
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_count int;
BEGIN
  PERFORM engine.leased_cleanup_job(p_run, p_worker);
  UPDATE public.run_stages
  SET log_store = NULL, log_key = NULL
  WHERE run_id = p_run AND (log_store IS NOT NULL OR log_key IS NOT NULL);
  GET DIAGNOSTICS v_count = ROW_COUNT;
  RETURN v_count;
END;
$$;

REVOKE EXECUTE ON FUNCTION
  engine.caller_pool(),
  engine.leased_run_job(uuid, text),
  engine.leased_cleanup_job(uuid, text),
  engine.pool_settle_job(uuid, text),
  engine.pool_run(uuid, text),
  engine.pool_stage_rows(uuid, text),
  engine.pool_start_stage(uuid, text, text, timestamptz),
  engine.pool_end_stage(uuid, text, jsonb),
  engine.pool_requeue(uuid, text, text, timestamptz, text, boolean),
  engine.pool_finish(uuid, text, text, jsonb),
  engine.pool_cleanup_job(uuid, text),
  engine.pool_intake_for_run(uuid, text),
  engine.pool_cleanup_states(uuid, text),
  engine.pool_record_cleanup(uuid, text, text, text, text, timestamptz),
  engine.pool_clear_stage_logs(uuid, text)
  FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION
  engine.pool_run(uuid, text),
  engine.pool_stage_rows(uuid, text),
  engine.pool_start_stage(uuid, text, text, timestamptz),
  engine.pool_end_stage(uuid, text, jsonb),
  engine.pool_requeue(uuid, text, text, timestamptz, text, boolean),
  engine.pool_finish(uuid, text, text, jsonb),
  engine.pool_cleanup_job(uuid, text),
  engine.pool_intake_for_run(uuid, text),
  engine.pool_cleanup_states(uuid, text),
  engine.pool_record_cleanup(uuid, text, text, text, text, timestamptz),
  engine.pool_clear_stage_logs(uuid, text)
  TO necro_verifier, necro_repairer;

-- ---------------------------------------------------------------------------------------------
-- scheduler configuration (review follow-up fx12)
-- ---------------------------------------------------------------------------------------------

-- necro_scheduler holds SELECT only on engine.scheduler_config (the intake process, which is
-- network-facing, connects with that role). A general worker mirrors its settings into the one row
-- at start through this function, which checks every value first and writes nothing else.
-- Only the general pool's role may call it.
CREATE FUNCTION engine.set_scheduler_config(
  p_night_start time,
  p_night_end time,
  p_night_tz text,
  p_daily_limit int,
  p_daily_limit_tz text,
  p_exempt_accounts uuid[],
  p_lease_s int,
  p_worker_stale_after_s int
) RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_role text := engine.caller_role();
BEGIN
  IF v_role IS DISTINCT FROM 'necro_scheduler' THEN
    RAISE EXCEPTION 'role % may not change the scheduler configuration', v_role
      USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF p_night_start IS NULL OR p_night_end IS NULL OR p_exempt_accounts IS NULL
     OR p_daily_limit IS NULL OR p_daily_limit < 0
     OR p_lease_s IS NULL OR p_lease_s <= 0
     OR p_worker_stale_after_s IS NULL OR p_worker_stale_after_s <= 0
     OR p_night_tz IS NULL OR p_daily_limit_tz IS NULL
     OR NOT EXISTS (SELECT 1 FROM pg_catalog.pg_timezone_names AS z WHERE z.name = p_night_tz)
     OR NOT EXISTS (SELECT 1 FROM pg_catalog.pg_timezone_names AS z WHERE z.name = p_daily_limit_tz)
  THEN
    RAISE EXCEPTION 'invalid scheduler configuration' USING ERRCODE = 'invalid_parameter_value';
  END IF;
  UPDATE engine.scheduler_config
  SET night_start = p_night_start, night_end = p_night_end, night_tz = p_night_tz,
      daily_limit = p_daily_limit, daily_limit_tz = p_daily_limit_tz,
      exempt_accounts = p_exempt_accounts, lease_s = p_lease_s,
      worker_stale_after_s = p_worker_stale_after_s, updated_at = now()
  WHERE id = 1;
END;
$$;

REVOKE EXECUTE ON FUNCTION
  engine.set_scheduler_config(time, time, text, int, text, uuid[], int, int)
  FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION
  engine.set_scheduler_config(time, time, text, int, text, uuid[], int, int)
  TO necro_scheduler;
