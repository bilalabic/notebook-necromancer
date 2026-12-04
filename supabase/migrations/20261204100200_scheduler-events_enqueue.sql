-- scheduler-events enqueue function (owner: scheduler-events spec).
-- public.enqueue_job is the one enqueue interface (R3.1). It is LANGUAGE plpgsql because its body
-- reads web-panel's public.targets, which a later migration creates; plpgsql resolves tables only
-- when the function runs, so this migration applies before that table exists. The function is
-- SECURITY DEFINER with a fixed search_path and runs as the migration owner, so reads and writes
-- of the queue tables need no policy and no grant for the caller. The rules agree with
-- scheduler.levels (validate_request, normalize_kind_and_level, dedupe_key, derive_confidential)
-- and scheduler.claimability.earliest_run_at.

CREATE FUNCTION public.enqueue_job(
  p_kind text,
  p_target_id uuid DEFAULT NULL,
  p_paper_id uuid DEFAULT NULL,
  p_level int DEFAULT NULL,
  p_source text DEFAULT 'panel',
  p_confidential boolean DEFAULT false,
  p_payload jsonb DEFAULT '{}',
  p_requesting_account uuid DEFAULT NULL,
  p_parent_job_id uuid DEFAULT NULL
) RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
DECLARE
  v_now timestamptz := now();
  v_claims text := nullif(current_setting('request.jwt.claims', true), '');
  v_sub text;
  v_jwt boolean;
  v_user uuid;
  v_kind text := p_kind;
  v_source text := p_source;
  v_payload jsonb := COALESCE(p_payload, '{}'::jsonb);
  v_level int;
  v_target_found boolean := false;
  v_owner uuid;
  v_space uuid;
  v_paper_confidential boolean;
  v_confidential boolean;
  v_account uuid;
  v_key text;
  v_events uuid[] := '{}';
  v_cfg engine.scheduler_config%ROWTYPE;
  v_held boolean := false;
  v_runs_today bigint;
  v_at timestamptz;
  v_earliest timestamptz;
  v_in_night boolean;
  v_local time;
  v_existing public.jobs;
  v_id uuid;
  v_phase text;
  v_parent uuid;
BEGIN
  -- Step 1: the caller. A subject in the JWT claims makes a signed-in (jwt) caller; without one
  -- the caller must be the engine's own role (R3.9).
  v_sub := nullif((v_claims::jsonb) ->> 'sub', '');
  v_jwt := v_sub IS NOT NULL;
  IF v_jwt THEN
    BEGIN
      v_user := v_sub::uuid;
    EXCEPTION WHEN invalid_text_representation THEN
      RETURN jsonb_build_object('error', 'forbidden');
    END;
  ELSIF engine.caller_role() <> 'necro_scheduler' THEN
    RETURN jsonb_build_object('error', 'forbidden');
  END IF;

  IF v_kind IS NULL OR v_kind NOT IN (
    'resolve_target', 'institution_search', 'claim_mapping', 'check_failed_notice', 'notify',
    'render_pdf', 'recipe_learning', 'confidential_cleanup', 'notify_digest', 'target_check',
    'link_pulse', 'ecosystem_scan', 'code_pulse', 'full_replication'
  ) THEN
    RETURN jsonb_build_object('error', 'validation', 'field', 'kind');
  END IF;
  IF v_source IS NULL OR v_source NOT IN (
    'panel', 'schedule', 'event', 'catch_up', 'crew', 'submission'
  ) THEN
    RETURN jsonb_build_object('error', 'validation', 'field', 'source');
  END IF;
  -- Run-derived kinds go through engine.enqueue_follow_up, for every caller.
  IF v_kind IN (
    'claim_mapping', 'recipe_learning', 'confidential_cleanup', 'render_pdf',
    'check_failed_notice', 'notify'
  ) THEN
    RETURN jsonb_build_object('error', 'validation', 'field', 'kind');
  END IF;
  IF v_jwt THEN
    IF v_kind NOT IN (
      'resolve_target', 'institution_search', 'link_pulse', 'code_pulse', 'full_replication'
    ) THEN
      RETURN jsonb_build_object('error', 'validation', 'field', 'kind');
    END IF;
    IF v_source NOT IN ('panel', 'crew') THEN
      RETURN jsonb_build_object('error', 'validation', 'field', 'source');
    END IF;
  END IF;

  -- Step 2: payload, level, and a target or paper (or a name query), else no row (R3.5).
  IF jsonb_typeof(v_payload) IS DISTINCT FROM 'object' THEN
    RETURN jsonb_build_object('error', 'validation', 'field', 'payload');
  END IF;
  IF v_kind = 'institution_search' THEN
    IF v_jwt AND EXISTS (
      SELECT 1 FROM jsonb_object_keys(v_payload) AS k WHERE k NOT IN ('name', 'ror_id')
    ) THEN
      RETURN jsonb_build_object('error', 'validation', 'field', 'payload');
    END IF;
    IF jsonb_typeof(v_payload -> 'name') IS DISTINCT FROM 'string'
       OR (v_payload ->> 'name') ~ '^\s*$' THEN
      RETURN jsonb_build_object('error', 'validation', 'field', 'name');
    END IF;
    IF (v_payload -> 'ror_id') IS NOT NULL
       AND jsonb_typeof(v_payload -> 'ror_id') NOT IN ('string', 'null') THEN
      RETURN jsonb_build_object('error', 'validation', 'field', 'payload');
    END IF;
  ELSIF v_jwt AND v_payload <> '{}'::jsonb THEN
    RETURN jsonb_build_object('error', 'validation', 'field', 'payload');
  ELSIF v_kind = 'target_check'
        AND COALESCE(v_payload ->> 'run_type', '') NOT IN ('link_pulse', 'code_pulse') THEN
    RETURN jsonb_build_object('error', 'validation', 'field', 'payload');
  END IF;

  IF p_level IS NOT NULL AND p_level NOT BETWEEN 0 AND 3 THEN
    RETURN jsonb_build_object('error', 'validation', 'field', 'requested_level');
  END IF;

  -- Step 4 (before the lookups, as scheduler.levels does): kind and level rules (R18, R2.5).
  v_level := COALESCE(p_level, 1);
  IF v_kind = 'full_replication' THEN
    IF v_source NOT IN ('panel', 'crew') THEN
      RETURN jsonb_build_object('error', 'validation', 'field', 'source');
    END IF;
    v_level := 3;
  ELSIF v_kind = 'code_pulse' THEN
    IF v_source IN ('schedule', 'event', 'catch_up') THEN
      v_level := 1;
    ELSIF v_source IN ('panel', 'crew') THEN
      IF v_level = 3 THEN
        v_kind := 'full_replication';
      END IF;
    ELSE
      v_level := LEAST(COALESCE(p_level, 2), 2);
    END IF;
  END IF;

  IF v_kind IN ('institution_search', 'ecosystem_scan') THEN
    NULL;
  ELSIF v_kind IN ('resolve_target', 'target_check', 'notify_digest') THEN
    IF p_target_id IS NULL THEN
      RETURN jsonb_build_object('error', 'validation', 'field', 'target_id');
    END IF;
  ELSIF p_target_id IS NULL AND p_paper_id IS NULL THEN
    RETURN jsonb_build_object('error', 'validation', 'field', 'target_id');
  END IF;

  -- A parent job (the job that enqueues this one, R3.6) is set by the engine only: a signed-in
  -- caller's value is dropped, and an engine caller must name a job that exists.
  IF NOT v_jwt THEN
    v_parent := p_parent_job_id;
    IF v_parent IS NOT NULL
       AND NOT EXISTS (SELECT 1 FROM public.jobs AS pj WHERE pj.id = v_parent) THEN
      RETURN jsonb_build_object('error', 'validation', 'field', 'parent_job_id');
    END IF;
  END IF;

  -- Step 3: ownership. A signed-in caller must own the target, and a paper must be linked to a
  -- target the caller owns; a missing row answers like a foreign one (R3.2).
  IF p_target_id IS NOT NULL THEN
    SELECT t.owner_id, t.journal_space_id INTO v_owner, v_space
    FROM public.targets AS t WHERE t.id = p_target_id;
    v_target_found := FOUND;
  END IF;
  IF v_jwt THEN
    IF p_target_id IS NOT NULL AND (NOT v_target_found OR v_owner IS DISTINCT FROM v_user) THEN
      RETURN jsonb_build_object('error', 'forbidden');
    END IF;
    IF p_paper_id IS NOT NULL AND NOT EXISTS (
      SELECT 1
      FROM public.target_papers AS tp
      JOIN public.targets AS t ON t.id = tp.target_id
      WHERE tp.paper_id = p_paper_id AND t.owner_id = v_user
    ) THEN
      RETURN jsonb_build_object('error', 'forbidden');
    END IF;
    v_account := v_user;
  ELSE
    v_account := COALESCE(p_requesting_account, v_owner);
  END IF;

  -- Step 5: confidential is the OR of the request, the paper and a submission target (R22.1).
  IF p_paper_id IS NOT NULL THEN
    SELECT p.confidential INTO v_paper_confidential FROM public.papers AS p WHERE p.id = p_paper_id;
  END IF;
  v_confidential := COALESCE(p_confidential, false)
    OR COALESCE(v_paper_confidential, false)
    OR v_space IS NOT NULL;

  -- Step 6: confidential work needs ready private-key workers (R16.9).
  IF v_confidential AND NOT engine.private_key_ready(v_now) THEN
    RETURN jsonb_build_object('job_id', NULL, 'status', 'refused', 'reason', 'private_key_missing');
  END IF;

  -- Step 7: deduplicate on (kind, dedupe_key) among open jobs (R3.3).
  v_key := CASE
    WHEN v_kind IN ('institution_search', 'ecosystem_scan') THEN NULL
    WHEN v_kind IN ('link_pulse', 'code_pulse', 'full_replication') THEN
      CASE WHEN p_paper_id IS NOT NULL THEN 'paper:' || p_paper_id::text
           ELSE 'target:' || p_target_id::text END
    WHEN v_kind = 'target_check' THEN 'target:' || p_target_id::text || ':' || (v_payload ->> 'run_type')
    ELSE 'target:' || p_target_id::text
  END;
  IF v_source = 'event' THEN
    v_events := ARRAY(
      SELECT DISTINCT e::uuid
      FROM (
        SELECT jsonb_array_elements_text(
          CASE WHEN jsonb_typeof(v_payload -> 'event_ids') = 'array'
               THEN v_payload -> 'event_ids' ELSE '[]'::jsonb END) AS e
        UNION
        SELECT v_payload ->> 'event_id' WHERE jsonb_typeof(v_payload -> 'event_id') = 'string'
      ) AS s
      WHERE e ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    );
  END IF;

  IF v_key IS NOT NULL THEN
    UPDATE public.jobs AS j
    SET event_ids = j.event_ids
          || ARRAY(SELECT x FROM unnest(v_events) AS x WHERE NOT (x = ANY (j.event_ids))),
        updated_at = CASE WHEN cardinality(v_events) > 0 THEN v_now ELSE j.updated_at END
    WHERE j.kind = v_kind AND j.dedupe_key = v_key
      AND j.status IN ('queued', 'claimed', 'deferred')
    RETURNING j.* INTO v_existing;
    IF FOUND THEN
      RETURN jsonb_build_object(
        'job_id', v_existing.id, 'status', v_existing.status, 'reason', NULL,
        'earliest_run_at', NULL);
    END IF;
  END IF;

  -- Step 8: insert; an account at its daily limit still gets a job, held until its next day (and
  -- the next night window for night-only kinds), never an error (R17.4).
  SELECT * INTO v_cfg FROM engine.scheduler_config WHERE id = 1;
  IF v_kind IN ('link_pulse', 'code_pulse', 'full_replication')
     AND v_account IS NOT NULL
     AND NOT (v_account = ANY (v_cfg.exempt_accounts)) THEN
    SELECT count(*) INTO v_runs_today
    FROM public.jobs AS c
    WHERE c.kind IN ('link_pulse', 'code_pulse', 'full_replication')
      AND c.requesting_account = v_account
      AND c.first_claimed_at IS NOT NULL
      AND (c.first_claimed_at AT TIME ZONE v_cfg.daily_limit_tz)::date
          = (v_now AT TIME ZONE v_cfg.daily_limit_tz)::date;
    v_held := v_runs_today >= v_cfg.daily_limit;
  END IF;
  IF v_held THEN
    v_at := (((v_now AT TIME ZONE v_cfg.daily_limit_tz)::date + 1)::timestamp
             AT TIME ZONE v_cfg.daily_limit_tz);
    IF v_kind = 'full_replication'
       OR (v_kind = 'code_pulse' AND v_source IN ('schedule', 'event', 'catch_up')) THEN
      v_local := (v_at AT TIME ZONE v_cfg.night_tz)::time;
      v_in_night := CASE
        WHEN v_cfg.night_start = v_cfg.night_end THEN false
        WHEN v_cfg.night_start < v_cfg.night_end
          THEN v_local >= v_cfg.night_start AND v_local < v_cfg.night_end
        ELSE v_local >= v_cfg.night_start OR v_local < v_cfg.night_end
      END;
      IF NOT v_in_night THEN
        SELECT min(s.start_at) INTO v_at
        FROM (
          SELECT (((v_at AT TIME ZONE v_cfg.night_tz)::date + d) + v_cfg.night_start)
                 AT TIME ZONE v_cfg.night_tz AS start_at
          FROM generate_series(-1, 2) AS d
        ) AS s
        WHERE s.start_at > v_at;
      END IF;
    END IF;
    v_earliest := v_at;
  END IF;

  v_phase := CASE
    WHEN v_kind IN ('link_pulse', 'code_pulse', 'full_replication') THEN 'queued'
    WHEN v_kind = 'notify_digest' THEN 'verifier'
    ELSE 'general'
  END;

  INSERT INTO public.jobs (
    kind, phase, status, target_id, paper_id, parent_job_id, journal_space_id, request_source,
    requested_level, confidential, requesting_account, priority, dedupe_key, available_at, reason,
    earliest_run_at, event_ids, payload
  ) VALUES (
    v_kind, v_phase, 'queued', p_target_id, p_paper_id, v_parent, v_space, v_source, v_level,
    v_confidential, v_account, engine.job_priority(v_kind), v_key,
    COALESCE(v_earliest, v_now),
    CASE WHEN v_held THEN 'daily_limit' END,
    v_earliest, v_events, v_payload
  )
  ON CONFLICT DO NOTHING
  RETURNING id INTO v_id;

  IF v_id IS NULL THEN
    -- A concurrent enqueue inserted the same open job first: return that one.
    SELECT j.* INTO v_existing FROM public.jobs AS j
    WHERE j.kind = v_kind AND j.dedupe_key = v_key
      AND j.status IN ('queued', 'claimed', 'deferred');
    RETURN jsonb_build_object(
      'job_id', v_existing.id, 'status', v_existing.status, 'reason', NULL,
      'earliest_run_at', NULL);
  END IF;
  RETURN jsonb_build_object(
    'job_id', v_id, 'status', 'queued',
    'reason', CASE WHEN v_held THEN 'daily_limit' END,
    'earliest_run_at', v_earliest);
END;
$$;

REVOKE EXECUTE ON FUNCTION
  public.enqueue_job(text, uuid, uuid, int, text, boolean, jsonb, uuid, uuid)
  FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION
  public.enqueue_job(text, uuid, uuid, int, text, boolean, jsonb, uuid, uuid)
  TO authenticated, necro_scheduler;

-- ---------------------------------------------------------------------------------------------
-- schedule catalog read
-- ---------------------------------------------------------------------------------------------

-- The schedule tick reads web-panel's public.targets, on which necro_scheduler has neither a
-- grant nor a row level security policy. The rows reach it through this definer function instead
-- of a wider table access: every target that is not a journal submission target (R22.4), with
-- the active flag, both frequencies and whether the resolver awaits a sub-unit approval (R9.3).
-- It is LANGUAGE plpgsql for the same reason as enqueue_job: public.targets is created by a later
-- migration.
CREATE FUNCTION engine.catalog_targets() RETURNS TABLE (
  target_id uuid,
  active boolean,
  link_frequency text,
  code_frequency text,
  awaiting_approval boolean
)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, engine, public, pg_temp
AS $$
BEGIN
  RETURN QUERY
  SELECT t.id, t.active, t.link_frequency, t.code_frequency,
         COALESCE(r.awaiting_approval, false)
  FROM public.targets AS t
  LEFT JOIN public.target_resolutions AS r ON r.target_id = t.id
  WHERE t.journal_space_id IS NULL;
END;
$$;

REVOKE EXECUTE ON FUNCTION engine.catalog_targets() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION engine.catalog_targets() TO necro_scheduler;
