-- Web panel RLS policies, engine-role grants and Realtime publication (owner: web-panel spec).
-- Covers web-panel R4, R7, R8.8, R13.2, R16.3.
-- Panel tables and base privileges come from 20261205030000_web-panel_tables.sql.
-- Resolver, scheduler-events and reports tables keep their owners' grants and RLS; this migration
-- adds only authenticated SELECT policies to them and the cross-spec engine grants on panel tables.

-- ---------------------------------------------------------------------------------------------
-- helper functions (authenticated only)
-- ---------------------------------------------------------------------------------------------

CREATE FUNCTION public.is_operator() RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
  SELECT COALESCE(
    (SELECT u.is_operator FROM public.users AS u WHERE u.id = auth.uid()),
    false
  );
$$;

CREATE FUNCTION public.is_space_editor(p_space_id uuid) RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
  SELECT p_space_id IS NOT NULL
    AND auth.uid() IS NOT NULL
    AND EXISTS (
      SELECT 1
      FROM public.journal_space_editors AS e
      WHERE e.space_id = p_space_id
        AND e.user_id = auth.uid()
    );
$$;

CREATE FUNCTION public.can_access_target(p_target_id uuid) RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
  SELECT p_target_id IS NOT NULL
    AND auth.uid() IS NOT NULL
    AND EXISTS (
      SELECT 1
      FROM public.targets AS t
      WHERE t.id = p_target_id
        AND (
          t.owner_id = auth.uid()
          OR (
            t.journal_space_id IS NOT NULL
            AND EXISTS (
              SELECT 1
              FROM public.journal_space_editors AS e
              WHERE e.space_id = t.journal_space_id
                AND e.user_id = auth.uid()
            )
          )
        )
    );
$$;

-- Checks ownership of a channel destination without exposing public.channel_destinations to
-- authenticated (R8.8, R4.11).
CREATE FUNCTION public.owns_channel_destination(p_destination_id uuid) RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
  SELECT p_destination_id IS NOT NULL
    AND auth.uid() IS NOT NULL
    AND EXISTS (
      SELECT 1
      FROM public.channel_destinations AS d
      WHERE d.id = p_destination_id
        AND d.owner_id = auth.uid()
    );
$$;

CREATE FUNCTION public.can_see_paper(p uuid) RETURNS boolean
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
  v_uid uuid := auth.uid();
  v_public boolean;
BEGIN
  IF p IS NULL OR v_uid IS NULL THEN
    RETURN false;
  END IF;

  IF EXISTS (
    SELECT 1
    FROM public.target_papers AS tp
    JOIN public.targets AS t ON t.id = tp.target_id
    WHERE tp.paper_id = p
      AND (
        t.owner_id = v_uid
        OR (
          t.journal_space_id IS NOT NULL
          AND EXISTS (
            SELECT 1
            FROM public.journal_space_editors AS e
            WHERE e.space_id = t.journal_space_id
              AND e.user_id = v_uid
          )
        )
      )
  ) THEN
    RETURN true;
  END IF;

  IF EXISTS (
    SELECT 1
    FROM public.papers AS pa
    JOIN public.targets AS t ON t.submission_id = pa.submission_id
    WHERE pa.id = p
      AND pa.submission_id IS NOT NULL
      AND (
        t.owner_id = v_uid
        OR (
          t.journal_space_id IS NOT NULL
          AND EXISTS (
            SELECT 1
            FROM public.journal_space_editors AS e
            WHERE e.space_id = t.journal_space_id
              AND e.user_id = v_uid
          )
        )
      )
  ) THEN
    RETURN true;
  END IF;

  -- Delegate to public.is_public_paper(uuid) once 20261205030200_web-panel_public_api.sql
  -- defines it; until then, treat non-confidential papers as public.
  IF to_regprocedure('public.is_public_paper(uuid)') IS NOT NULL THEN
    EXECUTE 'SELECT public.is_public_paper($1)' INTO v_public USING p;
    RETURN COALESCE(v_public, false);
  END IF;

  RETURN EXISTS (
    SELECT 1
    FROM public.papers AS pa
    WHERE pa.id = p
      AND NOT pa.confidential
  );
END;
$$;

REVOKE EXECUTE ON FUNCTION
  public.is_operator(),
  public.is_space_editor(uuid),
  public.can_access_target(uuid),
  public.owns_channel_destination(uuid),
  public.can_see_paper(uuid)
FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION
  public.is_operator(),
  public.is_space_editor(uuid),
  public.can_access_target(uuid),
  public.owns_channel_destination(uuid),
  public.can_see_paper(uuid)
TO authenticated;

-- ---------------------------------------------------------------------------------------------
-- panel table RLS policies (authenticated only; channel_destinations gets no policy, R8.8)
-- ---------------------------------------------------------------------------------------------

CREATE POLICY users_select_authenticated ON public.users
  FOR SELECT TO authenticated
  USING (id = auth.uid());

CREATE POLICY journal_spaces_select_authenticated ON public.journal_spaces
  FOR SELECT TO authenticated
  USING (public.is_space_editor(id));

CREATE POLICY journal_space_editors_select_authenticated ON public.journal_space_editors
  FOR SELECT TO authenticated
  USING (public.is_space_editor(space_id));

CREATE POLICY targets_select_authenticated ON public.targets
  FOR SELECT TO authenticated
  USING (
    owner_id = auth.uid()
    OR (journal_space_id IS NOT NULL AND public.is_space_editor(journal_space_id))
  );

CREATE POLICY targets_insert_authenticated ON public.targets
  FOR INSERT TO authenticated
  WITH CHECK (
    owner_id = auth.uid()
    AND journal_space_id IS NULL
    AND submission_id IS NULL
    AND (destination_id IS NULL OR public.owns_channel_destination(destination_id))
  );

CREATE POLICY targets_update_authenticated ON public.targets
  FOR UPDATE TO authenticated
  USING (owner_id = auth.uid() AND journal_space_id IS NULL)
  WITH CHECK (owner_id = auth.uid() AND journal_space_id IS NULL);

CREATE POLICY targets_delete_authenticated ON public.targets
  FOR DELETE TO authenticated
  USING (owner_id = auth.uid() AND journal_space_id IS NULL);

CREATE POLICY subunit_approvals_select_authenticated ON public.subunit_approvals
  FOR SELECT TO authenticated
  USING (
    EXISTS (
      SELECT 1
      FROM public.targets AS t
      WHERE t.id = target_id
        AND t.owner_id = auth.uid()
    )
  );

CREATE POLICY subunit_approvals_insert_authenticated ON public.subunit_approvals
  FOR INSERT TO authenticated
  WITH CHECK (
    decided_by = auth.uid()
    AND EXISTS (
      SELECT 1
      FROM public.targets AS t
      WHERE t.id = target_id
        AND t.owner_id = auth.uid()
    )
  );

-- ---------------------------------------------------------------------------------------------
-- resolver table SELECT policies (authenticated only; R4.4, R7)
-- ---------------------------------------------------------------------------------------------

CREATE POLICY papers_select_authenticated ON public.papers
  FOR SELECT TO authenticated
  USING (public.can_see_paper(id));

CREATE POLICY artifacts_select_authenticated ON public.artifacts
  FOR SELECT TO authenticated
  USING (public.can_see_paper(paper_id));

CREATE POLICY authorships_select_authenticated ON public.authorships
  FOR SELECT TO authenticated
  USING (public.can_see_paper(paper_id));

CREATE POLICY target_papers_select_authenticated ON public.target_papers
  FOR SELECT TO authenticated
  USING (public.can_access_target(target_id));

CREATE POLICY target_resolutions_select_authenticated ON public.target_resolutions
  FOR SELECT TO authenticated
  USING (public.can_access_target(target_id));

CREATE POLICY institution_candidates_select_authenticated ON public.institution_candidates
  FOR SELECT TO authenticated
  USING (
    EXISTS (
      SELECT 1
      FROM public.jobs AS j
      WHERE j.id = job_id
        AND j.requesting_account = auth.uid()
    )
  );

CREATE POLICY subunit_author_matches_select_authenticated ON public.subunit_author_matches
  FOR SELECT TO authenticated
  USING (
    EXISTS (
      SELECT 1
      FROM public.targets AS t
      WHERE t.id = target_id
        AND t.owner_id = auth.uid()
    )
  );

-- ---------------------------------------------------------------------------------------------
-- scheduler-events table SELECT policies (authenticated only; R4.4, R4.8, R16.3)
-- worker_heartbeats gets no policy; the panel reads engine_status() instead.
-- ---------------------------------------------------------------------------------------------

CREATE POLICY runs_select_authenticated ON public.runs
  FOR SELECT TO authenticated
  USING (
    (paper_id IS NOT NULL AND public.can_see_paper(paper_id))
    OR (journal_space_id IS NOT NULL AND public.is_space_editor(journal_space_id))
    OR (target_id IS NOT NULL AND public.can_access_target(target_id))
  );

CREATE POLICY run_stages_select_authenticated ON public.run_stages
  FOR SELECT TO authenticated
  USING (
    EXISTS (
      SELECT 1
      FROM public.runs AS r
      WHERE r.id = run_id
    )
  );

CREATE POLICY jobs_select_authenticated ON public.jobs
  FOR SELECT TO authenticated
  USING (
    requesting_account = auth.uid()
    OR (journal_space_id IS NOT NULL AND public.is_space_editor(journal_space_id))
    OR (target_id IS NOT NULL AND public.can_access_target(target_id))
    OR (
      target_id IS NULL
      AND requesting_account IS NULL
      AND paper_id IS NOT NULL
      AND EXISTS (
        SELECT 1
        FROM public.target_papers AS tp
        WHERE tp.paper_id = jobs.paper_id
          AND public.can_access_target(tp.target_id)
      )
    )
  );

-- ---------------------------------------------------------------------------------------------
-- reports table SELECT policies (authenticated only; R4.4, R16.3)
-- verifier_private.claims and verifier_private.claim_results get no grant or policy (R4.5).
-- ---------------------------------------------------------------------------------------------

CREATE POLICY reports_select_authenticated ON public.reports
  FOR SELECT TO authenticated
  USING (public.can_see_paper(paper_id));

CREATE POLICY badges_select_authenticated ON public.badges
  FOR SELECT TO authenticated
  USING (public.can_see_paper(paper_id));

CREATE POLICY findings_select_authenticated ON public.findings
  FOR SELECT TO authenticated
  USING (
    EXISTS (
      SELECT 1
      FROM public.runs AS r
      WHERE r.id = run_id
        AND r.paper_id IS NOT NULL
        AND public.can_see_paper(r.paper_id)
    )
    OR EXISTS (
      SELECT 1
      FROM public.reports AS rep
      WHERE rep.run_id = findings.run_id
        AND public.can_see_paper(rep.paper_id)
    )
  );

CREATE POLICY resurrection_specs_select_authenticated ON public.resurrection_specs
  FOR SELECT TO authenticated
  USING (
    EXISTS (
      SELECT 1
      FROM public.runs AS r
      WHERE r.id = run_id
        AND r.paper_id IS NOT NULL
        AND public.can_see_paper(r.paper_id)
    )
    OR EXISTS (
      SELECT 1
      FROM public.reports AS rep
      WHERE rep.run_id = resurrection_specs.run_id
        AND public.can_see_paper(rep.paper_id)
    )
  );

-- ---------------------------------------------------------------------------------------------
-- cross-spec engine-role grants and matching RLS policies (X9, X10, R8.8)
-- ---------------------------------------------------------------------------------------------

GRANT SELECT (id, channel, destination_id, journal_space_id)
  ON public.targets TO necro_reporter;
GRANT SELECT (id, name, channel, destination_id)
  ON public.journal_spaces TO necro_reporter;
GRANT SELECT ON public.channel_destinations TO necro_reporter;

CREATE POLICY engine_necro_reporter_select ON public.targets
  FOR SELECT TO necro_reporter
  USING (true);

CREATE POLICY engine_necro_reporter_select ON public.journal_spaces
  FOR SELECT TO necro_reporter
  USING (true);

CREATE POLICY engine_necro_reporter_select ON public.channel_destinations
  FOR SELECT TO necro_reporter
  USING (true);

GRANT SELECT, INSERT ON public.targets TO necro_scheduler;
GRANT SELECT ON public.journal_spaces, public.journal_space_editors TO necro_scheduler;

CREATE POLICY engine_necro_scheduler_select ON public.targets
  FOR SELECT TO necro_scheduler
  USING (journal_space_id IS NOT NULL);

CREATE POLICY engine_necro_scheduler_insert ON public.targets
  FOR INSERT TO necro_scheduler
  WITH CHECK (journal_space_id IS NOT NULL AND submission_id IS NOT NULL);

CREATE POLICY engine_necro_scheduler_select ON public.journal_spaces
  FOR SELECT TO necro_scheduler
  USING (true);

CREATE POLICY engine_necro_scheduler_select ON public.journal_space_editors
  FOR SELECT TO necro_scheduler
  USING (true);

GRANT SELECT ON public.targets, public.subunit_approvals TO necro_resolver;

CREATE POLICY engine_necro_resolver_select ON public.targets
  FOR SELECT TO necro_resolver
  USING (true);

CREATE POLICY engine_necro_resolver_select ON public.subunit_approvals
  FOR SELECT TO necro_resolver
  USING (true);

-- ---------------------------------------------------------------------------------------------
-- realtime publication (R13.2)
-- ---------------------------------------------------------------------------------------------

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_publication WHERE pubname = 'supabase_realtime')
     AND NOT EXISTS (
       SELECT 1
       FROM pg_catalog.pg_publication_tables
       WHERE pubname = 'supabase_realtime'
         AND schemaname = 'public'
         AND tablename = 'run_stages'
     ) THEN
    ALTER PUBLICATION supabase_realtime ADD TABLE public.run_stages;
  END IF;
END
$$;
