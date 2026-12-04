-- Web panel public API functions for anonymous and signed-in reads (owner: web-panel spec).
-- Covers web-panel R1.6, R1.8, R10.1, R10.2, R10.11, R14.3, R14.5, R15, R17.3.
-- All six functions are SECURITY DEFINER with a fixed search_path so anon reads only public,
-- non-confidential, non-removed papers and aggregate status without any base-table privilege.

-- ---------------------------------------------------------------------------------------------
-- 1. public.is_public_paper(p uuid)
-- ---------------------------------------------------------------------------------------------

CREATE FUNCTION public.is_public_paper(p uuid) RETURNS boolean
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
  v_removed boolean := false;
BEGIN
  IF p IS NULL THEN
    RETURN false;
  END IF;

  IF NOT EXISTS (
    SELECT 1
    FROM public.papers AS pa
    WHERE pa.id = p
      AND NOT pa.confidential
  ) THEN
    RETURN false;
  END IF;

  -- public.removal_requests is added by 20261205030300_web-panel_removals.sql; check it once present.
  IF to_regclass('public.removal_requests') IS NOT NULL THEN
    EXECUTE $q$
      SELECT EXISTS (
        SELECT 1
        FROM public.removal_requests AS rr
        WHERE rr.paper_id = $1
          AND rr.status IN ('accepted_author', 'accepted_operator')
      )
    $q$ INTO v_removed USING p;
    IF COALESCE(v_removed, false) THEN
      RETURN false;
    END IF;
  END IF;

  RETURN true;
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- 2. public.public_board()
-- ---------------------------------------------------------------------------------------------

CREATE FUNCTION public.public_board() RETURNS TABLE (
  paper_id uuid,
  title text,
  doi text,
  arxiv_id text,
  public_label text,
  reason_code text,
  checked_at timestamptz,
  last_check_failed_at timestamptz,
  badge_text text,
  pulse_points jsonb,
  publication_date date,
  achieved_level int,
  running boolean,
  repository_name text,
  notebook_count int,
  notebook_url text
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
  SELECT
    pa.id AS paper_id,
    pa.title,
    pa.doi,
    pa.arxiv_id,
    COALESCE(ps.public_label, 'Not checked yet') AS public_label,
    ps.reason_code,
    COALESCE(b.checked_at, ps.checked_at) AS checked_at,
    ps.last_check_failed_at,
    COALESCE(b.badge_text, 'Necromancer: Not checked yet') AS badge_text,
    COALESCE(pulse.points, '[]'::jsonb) AS pulse_points,
    pa.publication_date,
    ps.achieved_level,
    EXISTS (
      SELECT 1
      FROM public.runs AS u
      WHERE u.paper_id = pa.id
        AND u.closed_reason IS NULL
        AND NOT u.confidential
    ) AS running,
    COALESCE(repo.repo_name, '') AS repository_name,
    COALESCE(nb.cnt, 0)::int AS notebook_count,
    pa.notebook_url
  FROM public.papers AS pa
  LEFT JOIN public.paper_status AS ps ON ps.paper_id = pa.id
  LEFT JOIN public.badges AS b ON b.paper_id = pa.id
  LEFT JOIN LATERAL (
    SELECT COALESCE(
      jsonb_agg(pt.item ORDER BY pt.event_at ASC, pt.sort_id ASC),
      '[]'::jsonb
    ) AS points
    FROM (
      SELECT event_at, sort_id, item
      FROM (
        SELECT
          r.checked_at AS event_at,
          r.id::text AS sort_id,
          jsonb_build_object(
            'id', r.id,
            'date', to_char(r.checked_at AT TIME ZONE 'UTC', 'YYYY-MM-DD'),
            'checked_at', r.checked_at,
            'public_label', r.public_label,
            'overall_status', r.overall_status,
            'achieved_level', r.achieved_level
          ) AS item
        FROM public.reports AS r
        WHERE r.paper_id = pa.id
          AND r.run_type IN ('code_pulse', 'full_replication')
          AND NOT r.confidential
        UNION ALL
        SELECT
          COALESCE(u.failed_at, u.closed_at, u.created_at) AS event_at,
          u.id::text AS sort_id,
          jsonb_build_object(
            'id', u.id,
            'date', to_char(COALESCE(u.failed_at, u.closed_at, u.created_at) AT TIME ZONE 'UTC', 'YYYY-MM-DD'),
            'failed_at', COALESCE(u.failed_at, u.closed_at, u.created_at),
            'closed_reason', 'check_failed',
            'outcome', 'lift'
          ) AS item
        FROM public.runs AS u
        WHERE u.paper_id = pa.id
          AND u.closed_reason = 'check_failed'
          AND NOT u.confidential
      ) AS all_events
      ORDER BY event_at DESC, sort_id DESC
      LIMIT 12
    ) AS pt
  ) AS pulse ON true
  LEFT JOIN LATERAL (
    SELECT
      CASE
        WHEN a.normalized_url ~* '^https?://(?:www\.)?github\.com/[^/]+/[^/]+' THEN
          regexp_replace(
            a.normalized_url,
            '^https?://(?:www\.)?github\.com/([^/]+/[^/]+).*$',
            '\1',
            'i'
          )
        ELSE
          regexp_replace(a.normalized_url, '^https?://([^/]+).*$', '\1', 'i')
      END AS repo_name
    FROM public.artifacts AS a
    WHERE a.paper_id = pa.id
      AND (a.kind = 'code' OR a.source = 'github')
    ORDER BY CASE WHEN a.kind = 'code' THEN 0 ELSE 1 END, a.created_at ASC, a.id ASC
    LIMIT 1
  ) AS repo ON true
  LEFT JOIN LATERAL (
    SELECT count(*) AS cnt
    FROM public.artifacts AS a
    WHERE a.paper_id = pa.id
      AND a.kind = 'notebook'
  ) AS nb ON true
  WHERE public.is_public_paper(pa.id)
  ORDER BY COALESCE(b.checked_at, ps.checked_at, pa.created_at) DESC, pa.id ASC;
$$;

-- ---------------------------------------------------------------------------------------------
-- 3. public.public_paper(p uuid)
-- ---------------------------------------------------------------------------------------------

CREATE FUNCTION public.public_paper(p uuid) RETURNS jsonb
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
  v_paper record;
  v_status record;
  v_badge jsonb;
  v_artifacts jsonb;
  v_latest_report jsonb;
  v_checks jsonb;
  v_running jsonb;
BEGIN
  IF NOT public.is_public_paper(p) THEN
    RETURN NULL;
  END IF;

  SELECT
    pa.id,
    pa.title,
    pa.doi,
    pa.arxiv_id,
    pa.openalex_id,
    pa.notebook_url,
    pa.publication_date,
    pa.publication_date_precision,
    pa.publication_date_source,
    pa.first_arxiv_version_date,
    pa.code_link_status
  INTO v_paper
  FROM public.papers AS pa
  WHERE pa.id = p;

  IF NOT FOUND THEN
    RETURN NULL;
  END IF;

  SELECT
    ps.paper_id,
    ps.paper_state,
    COALESCE(ps.public_label, 'Not checked yet') AS public_label,
    ps.reason_code,
    ps.achieved_level,
    ps.checked_at,
    ps.latest_report_id,
    ps.last_check_failed_at
  INTO v_status
  FROM public.paper_status AS ps
  WHERE ps.paper_id = p;

  SELECT COALESCE(
    (
      SELECT jsonb_build_object(
        'badge_text', b.badge_text,
        'level_label', b.level_label,
        'checked_at', b.checked_at,
        'issuer', b.issuer,
        'criteria_path', b.criteria_path
      )
      FROM public.badges AS b
      WHERE b.paper_id = p
    ),
    jsonb_build_object(
      'badge_text', 'Necromancer: Not checked yet',
      'checked_at', NULL
    )
  ) INTO v_badge;

  SELECT COALESCE(
    jsonb_agg(
      jsonb_build_object(
        'id', a.id,
        'kind', a.kind,
        'source', a.source,
        'url', a.url,
        'normalized_url', a.normalized_url,
        'repo_path', a.repo_path,
        'ref', a.ref
      )
      ORDER BY a.created_at ASC, a.id ASC
    ),
    '[]'::jsonb
  ) INTO v_artifacts
  FROM public.artifacts AS a
  WHERE a.paper_id = p;

  SELECT jsonb_build_object(
    'id', r.id,
    'run_id', r.run_id,
    'run_type', r.run_type,
    'schema_version', r.schema_version,
    'overall_status', r.overall_status,
    'reason_code', r.reason_code,
    'public_label', r.public_label,
    'achieved_level', r.achieved_level,
    'checked_at', r.checked_at,
    'pdf_state', r.pdf_state,
    'report', r.report,
    'findings', COALESCE(
      (
        SELECT jsonb_agg(
          jsonb_build_object(
            'id', f.id,
            'stage', f.stage,
            'what_broke', f.what_broke,
            'why', f.why,
            'evidence', f.evidence,
            'before_snippet', f.before_snippet,
            'after_snippet', f.after_snippet,
            'fix_status', f.fix_status,
            'class', f.class,
            'priority', f.priority,
            'cell_id', f.cell_id,
            'notebook_path', f.notebook_path,
            'url', f.url,
            'finding_key', f.finding_key
          )
          ORDER BY f.created_at ASC, f.id ASC
        )
        FROM public.findings AS f
        WHERE f.run_id = r.run_id
      ),
      '[]'::jsonb
    ),
    'stages', COALESCE(
      (
        SELECT jsonb_agg(
          jsonb_build_object(
            'stage', s.stage,
            'outcome', s.outcome,
            'duration_s', s.duration_s,
            'cost_usd', s.cost_usd
          )
          ORDER BY s.started_at ASC NULLS LAST, s.ended_at ASC NULLS LAST, s.id ASC
        )
        FROM public.run_stages AS s
        WHERE s.run_id = r.run_id
      ),
      '[]'::jsonb
    ),
    'resurrection_spec_id', (
      SELECT rs.run_id::text
      FROM public.resurrection_specs AS rs
      WHERE rs.run_id = r.run_id
    )
  ) INTO v_latest_report
  FROM public.reports AS r
  WHERE r.paper_id = p
    AND NOT r.confidential
  ORDER BY
    CASE WHEN r.run_type IN ('code_pulse', 'full_replication') THEN 0 ELSE 1 END,
    r.checked_at DESC,
    r.created_at DESC,
    r.id DESC
  LIMIT 1;

  SELECT COALESCE(
    jsonb_agg(ev.item ORDER BY ev.event_at ASC, ev.sort_id ASC),
    '[]'::jsonb
  ) INTO v_checks
  FROM (
    SELECT
      r.checked_at AS event_at,
      r.id::text AS sort_id,
      jsonb_build_object(
        'id', r.id,
        'date', to_char(r.checked_at AT TIME ZONE 'UTC', 'YYYY-MM-DD'),
        'checked_at', r.checked_at,
        'public_label', r.public_label,
        'overall_status', r.overall_status,
        'achieved_level', r.achieved_level
      ) AS item
    FROM public.reports AS r
    WHERE r.paper_id = p
      AND r.run_type IN ('code_pulse', 'full_replication')
      AND NOT r.confidential
    UNION ALL
    SELECT
      COALESCE(u.failed_at, u.closed_at, u.created_at) AS event_at,
      u.id::text AS sort_id,
      jsonb_build_object(
        'id', u.id,
        'date', to_char(COALESCE(u.failed_at, u.closed_at, u.created_at) AT TIME ZONE 'UTC', 'YYYY-MM-DD'),
        'failed_at', COALESCE(u.failed_at, u.closed_at, u.created_at),
        'closed_reason', 'check_failed',
        'outcome', 'lift'
      ) AS item
    FROM public.runs AS u
    WHERE u.paper_id = p
      AND u.closed_reason = 'check_failed'
      AND NOT u.confidential
  ) AS ev;

  SELECT jsonb_build_object(
    'started_at', u.created_at,
    'stage', u.stage
  ) INTO v_running
  FROM public.runs AS u
  WHERE u.paper_id = p
    AND u.closed_reason IS NULL
    AND NOT u.confidential
  ORDER BY u.created_at DESC, u.id DESC
  LIMIT 1;

  RETURN jsonb_build_object(
    'paper', jsonb_build_object(
      'id', v_paper.id,
      'title', v_paper.title,
      'doi', v_paper.doi,
      'arxiv_id', v_paper.arxiv_id,
      'openalex_id', v_paper.openalex_id,
      'notebook_url', v_paper.notebook_url,
      'publication_date', v_paper.publication_date,
      'publication_date_precision', v_paper.publication_date_precision,
      'publication_date_source', v_paper.publication_date_source,
      'first_arxiv_version_date', v_paper.first_arxiv_version_date,
      'code_link_status', v_paper.code_link_status
    ),
    'status', jsonb_build_object(
      'paper_id', v_paper.id,
      'paper_state', COALESCE(v_status.paper_state, 'not_checked'),
      'public_label', COALESCE(v_status.public_label, 'Not checked yet'),
      'reason_code', v_status.reason_code,
      'achieved_level', v_status.achieved_level,
      'checked_at', v_status.checked_at,
      'latest_report_id', v_status.latest_report_id,
      'last_check_failed_at', v_status.last_check_failed_at
    ),
    'badge', v_badge,
    'artifacts', v_artifacts,
    'latest_report', v_latest_report,
    'checks', v_checks,
    'running', v_running
  );
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- 4. public.public_badge(p uuid)
-- ---------------------------------------------------------------------------------------------

CREATE FUNCTION public.public_badge(p uuid) RETURNS jsonb
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
  v_badge record;
BEGIN
  IF NOT public.is_public_paper(p) THEN
    RETURN NULL;
  END IF;

  SELECT b.badge_text, b.checked_at
  INTO v_badge
  FROM public.badges AS b
  WHERE b.paper_id = p;

  IF FOUND THEN
    RETURN jsonb_build_object(
      'badge_text', v_badge.badge_text,
      'checked_at', v_badge.checked_at
    );
  END IF;

  RETURN jsonb_build_object(
    'badge_text', 'Necromancer: Not checked yet',
    'checked_at', NULL
  );
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- 5. public.engine_status()
-- ---------------------------------------------------------------------------------------------

CREATE FUNCTION public.engine_status() RETURNS jsonb
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
  SELECT jsonb_build_object(
    'paused',
    NOT EXISTS (
      SELECT 1
      FROM public.worker_status AS ws
      WHERE ws.state = 'running'
        AND ws.stale = false
    )
  );
$$;

-- ---------------------------------------------------------------------------------------------
-- 6. public.public_counters()
-- ---------------------------------------------------------------------------------------------

-- Counts strictly over public papers (`is_public_paper` is true), never constants (R1.8, R10.11):
-- - public_papers: count of public papers;
-- - notebooks_rerun_week: their notebook artifacts with a completed code run (`runs.closed_reason
--   = 'reported'`, `runs.closed_at` in the last 7 days);
-- - tested_fixes: findings with `fix_status = 'works_in_sandbox'` in each paper's latest code report.
CREATE FUNCTION public.public_counters() RETURNS jsonb
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
  v_public_papers int := 0;
  v_notebooks_rerun_week int := 0;
  v_tested_fixes int := 0;
BEGIN
  SELECT count(*)::int
  INTO v_public_papers
  FROM public.papers AS pa
  WHERE public.is_public_paper(pa.id);

  SELECT count(*)::int
  INTO v_notebooks_rerun_week
  FROM public.artifacts AS a
  WHERE a.kind = 'notebook'
    AND public.is_public_paper(a.paper_id)
    AND EXISTS (
      SELECT 1
      FROM public.runs AS u
      WHERE u.paper_id = a.paper_id
        AND NOT u.confidential
        AND u.run_type IN ('code_pulse', 'full_replication')
        AND u.closed_reason = 'reported'
        AND u.closed_at >= now() - interval '7 days'
    );

  SELECT count(*)::int
  INTO v_tested_fixes
  FROM public.papers AS pa
  CROSS JOIN LATERAL (
    SELECT r.run_id
    FROM public.reports AS r
    WHERE r.paper_id = pa.id
      AND NOT r.confidential
      AND r.run_type IN ('code_pulse', 'full_replication')
    ORDER BY r.checked_at DESC, r.created_at DESC, r.id DESC
    LIMIT 1
  ) AS latest
  JOIN public.findings AS f
    ON f.run_id = latest.run_id
   AND f.fix_status = 'works_in_sandbox'
  WHERE public.is_public_paper(pa.id);

  RETURN jsonb_build_object(
    'public_papers', v_public_papers,
    'notebooks_rerun_week', v_notebooks_rerun_week,
    'tested_fixes', v_tested_fixes
  );
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- explicit revokes and grants (six public functions only; X10)
-- ---------------------------------------------------------------------------------------------

REVOKE EXECUTE ON FUNCTION
  public.is_public_paper(uuid),
  public.public_board(),
  public.public_paper(uuid),
  public.public_badge(uuid),
  public.engine_status(),
  public.public_counters()
FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION
  public.is_public_paper(uuid),
  public.public_board(),
  public.public_paper(uuid),
  public.public_badge(uuid),
  public.engine_status(),
  public.public_counters()
TO anon, authenticated;
