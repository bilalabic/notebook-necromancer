-- Engine roles through row level security.
-- The resolver migrations enable RLS on these public tables and add no policy. The necro_* roles
-- own none of them and have no BYPASSRLS, so their grants read zero rows and refuse every write.
-- Each policy below is TO one engine role and covers exactly the commands that role is granted
-- on that table; column-level grants still limit the columns. anon, authenticated and PUBLIC get
-- no policy here (web-panel adds the read policies for authenticated).

-- public.papers
CREATE POLICY engine_necro_resolver_select ON public.papers FOR SELECT TO necro_resolver USING (true);
CREATE POLICY engine_necro_resolver_insert ON public.papers FOR INSERT TO necro_resolver WITH CHECK (true);
CREATE POLICY engine_necro_resolver_update ON public.papers FOR UPDATE TO necro_resolver USING (true) WITH CHECK (true);
CREATE POLICY engine_necro_verifier_select ON public.papers FOR SELECT TO necro_verifier USING (true);
CREATE POLICY engine_necro_code_pulse_select ON public.papers FOR SELECT TO necro_code_pulse USING (true);
CREATE POLICY engine_necro_link_pulse_select ON public.papers FOR SELECT TO necro_link_pulse USING (true);
CREATE POLICY engine_necro_reporter_select ON public.papers FOR SELECT TO necro_reporter USING (true);
CREATE POLICY engine_necro_scheduler_select ON public.papers FOR SELECT TO necro_scheduler USING (true);

-- public.artifacts
CREATE POLICY engine_necro_resolver_select ON public.artifacts FOR SELECT TO necro_resolver USING (true);
CREATE POLICY engine_necro_resolver_insert ON public.artifacts FOR INSERT TO necro_resolver WITH CHECK (true);
CREATE POLICY engine_necro_resolver_update ON public.artifacts FOR UPDATE TO necro_resolver USING (true) WITH CHECK (true);
CREATE POLICY engine_necro_code_pulse_select ON public.artifacts FOR SELECT TO necro_code_pulse USING (true);
CREATE POLICY engine_necro_code_pulse_insert ON public.artifacts FOR INSERT TO necro_code_pulse WITH CHECK (true);
CREATE POLICY engine_necro_link_pulse_select ON public.artifacts FOR SELECT TO necro_link_pulse USING (true);
CREATE POLICY engine_necro_reporter_select ON public.artifacts FOR SELECT TO necro_reporter USING (true);
CREATE POLICY engine_necro_scheduler_select ON public.artifacts FOR SELECT TO necro_scheduler USING (true);

-- public.target_papers
CREATE POLICY engine_necro_resolver_select ON public.target_papers FOR SELECT TO necro_resolver USING (true);
CREATE POLICY engine_necro_resolver_insert ON public.target_papers FOR INSERT TO necro_resolver WITH CHECK (true);
CREATE POLICY engine_necro_resolver_update ON public.target_papers FOR UPDATE TO necro_resolver USING (true) WITH CHECK (true);
CREATE POLICY engine_necro_link_pulse_select ON public.target_papers FOR SELECT TO necro_link_pulse USING (true);
CREATE POLICY engine_necro_reporter_select ON public.target_papers FOR SELECT TO necro_reporter USING (true);
CREATE POLICY engine_necro_scheduler_select ON public.target_papers FOR SELECT TO necro_scheduler USING (true);

-- public.target_resolutions
CREATE POLICY engine_necro_resolver_select ON public.target_resolutions FOR SELECT TO necro_resolver USING (true);
CREATE POLICY engine_necro_resolver_insert ON public.target_resolutions FOR INSERT TO necro_resolver WITH CHECK (true);
CREATE POLICY engine_necro_resolver_update ON public.target_resolutions FOR UPDATE TO necro_resolver USING (true) WITH CHECK (true);
CREATE POLICY engine_necro_link_pulse_select ON public.target_resolutions FOR SELECT TO necro_link_pulse USING (true);
CREATE POLICY engine_necro_reporter_select ON public.target_resolutions FOR SELECT TO necro_reporter USING (true);
CREATE POLICY engine_necro_scheduler_select ON public.target_resolutions FOR SELECT TO necro_scheduler USING (true);

-- public.authorships
CREATE POLICY engine_necro_resolver_select ON public.authorships FOR SELECT TO necro_resolver USING (true);
CREATE POLICY engine_necro_resolver_insert ON public.authorships FOR INSERT TO necro_resolver WITH CHECK (true);
CREATE POLICY engine_necro_resolver_update ON public.authorships FOR UPDATE TO necro_resolver USING (true) WITH CHECK (true);
CREATE POLICY engine_necro_reporter_select ON public.authorships FOR SELECT TO necro_reporter USING (true);

-- public.subunit_author_matches
CREATE POLICY engine_necro_resolver_select ON public.subunit_author_matches FOR SELECT TO necro_resolver USING (true);
CREATE POLICY engine_necro_resolver_insert ON public.subunit_author_matches FOR INSERT TO necro_resolver WITH CHECK (true);
CREATE POLICY engine_necro_resolver_update ON public.subunit_author_matches FOR UPDATE TO necro_resolver USING (true) WITH CHECK (true);

-- public.institution_candidates
CREATE POLICY engine_necro_resolver_select ON public.institution_candidates FOR SELECT TO necro_resolver USING (true);
CREATE POLICY engine_necro_resolver_insert ON public.institution_candidates FOR INSERT TO necro_resolver WITH CHECK (true);
CREATE POLICY engine_necro_resolver_update ON public.institution_candidates FOR UPDATE TO necro_resolver USING (true) WITH CHECK (true);
