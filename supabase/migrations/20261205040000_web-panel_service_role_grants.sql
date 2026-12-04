-- Least-privilege service_role grants for web-panel server routes on hosted Supabase.
-- Local Supabase CLI grants service_role broad default privileges on public tables, whereas
-- hosted Supabase requires explicit table/column grants when migrations create tables.
-- Keeps engine and verifier_private completely revoked and leaves anon and authenticated unchanged.

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'service_role') THEN
    -- Public report PDF route fallback (apps/web/app/reports/[reportId]/pdf/route.ts).
    GRANT SELECT (id, run_id, paper_id, confidential, pdf_state, pdf_key)
      ON public.reports TO service_role;

    -- Server-side ORCID linking/sign-in and verified-author removal check
    -- (apps/web/lib/orcid.ts, apps/web/lib/removal.ts).
    GRANT SELECT (id, orcid), UPDATE (orcid, sign_in_method)
      ON public.users TO service_role;

    -- Verified-author removal check (apps/web/lib/removal.ts).
    GRANT SELECT (paper_id, orcid)
      ON public.authorships TO service_role;

    -- Server-side notification destination creation and cleanup
    -- (apps/web/app/targets/new/actions.ts, apps/web/app/targets/[id]/actions.ts,
    -- apps/web/app/spaces/[spaceId]/actions.ts).
    GRANT SELECT, INSERT, DELETE
      ON public.channel_destinations TO service_role;

    -- Target notification channel linking and clearing
    -- (apps/web/app/targets/new/actions.ts, apps/web/app/targets/[id]/actions.ts).
    GRANT SELECT (id, owner_id), UPDATE (channel, destination_id, destination_last4)
      ON public.targets TO service_role;

    -- Journal space notification channel linking
    -- (apps/web/app/spaces/[spaceId]/actions.ts).
    GRANT SELECT (id), UPDATE (channel, destination_id, destination_last4)
      ON public.journal_spaces TO service_role;
  END IF;
END
$$;
