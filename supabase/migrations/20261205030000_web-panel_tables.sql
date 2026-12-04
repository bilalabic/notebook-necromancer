-- Web panel tables, triggers and base privileges (owner: web-panel spec).
-- Covers web-panel R3.3, R4.1, R4.6, R4.7, R4.9, R4.10, R7.7, R7.8, R8.1, R8.8, R10.10, R16.5.
-- RLS policies, cross-spec grants and Realtime publication membership are added by the next
-- migration (20261205030100_web-panel_rls.sql).

-- ---------------------------------------------------------------------------------------------
-- tables
-- ---------------------------------------------------------------------------------------------

CREATE TABLE public.users (
  id uuid PRIMARY KEY REFERENCES auth.users (id) ON DELETE CASCADE,
  sign_in_method text NOT NULL,
  orcid text UNIQUE CHECK (orcid ~ '^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$'),
  is_operator boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE public.channel_destinations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  owner_id uuid NOT NULL REFERENCES public.users (id),
  channel text NOT NULL CHECK (channel IN ('slack', 'telegram', 'discord')),
  value text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE public.journal_spaces (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL,
  intake_owner_id uuid REFERENCES public.users (id),
  channel text CHECK (channel IN ('slack', 'telegram', 'discord')),
  destination_id uuid REFERENCES public.channel_destinations (id),
  destination_last4 text,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE public.journal_space_editors (
  space_id uuid NOT NULL REFERENCES public.journal_spaces (id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES public.users (id) ON DELETE CASCADE,
  added_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (space_id, user_id)
);

-- No due-time columns on targets (R4.7): schedules live in scheduler-events' engine.target_schedules.
CREATE TABLE public.targets (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  owner_id uuid NOT NULL REFERENCES public.users (id),
  type text NOT NULL CHECK (type IN ('paper', 'person', 'institution', 'sub_unit')),
  identifier text NOT NULL,
  notebook_url text,
  ror_id text,
  subunit_selection jsonb,
  link_frequency text NOT NULL DEFAULT 'weekly',
  code_frequency text NOT NULL DEFAULT 'monthly',
  channel text CHECK (channel IN ('slack', 'telegram', 'discord')),
  destination_id uuid REFERENCES public.channel_destinations (id),
  destination_last4 text,
  journal_space_id uuid REFERENCES public.journal_spaces (id),
  submission_id text,
  confidential boolean GENERATED ALWAYS AS (journal_space_id IS NOT NULL) STORED,
  active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT targets_owner_type_identifier_key UNIQUE (owner_id, type, identifier),
  CONSTRAINT targets_journal_space_submission_key UNIQUE (journal_space_id, submission_id),
  CONSTRAINT targets_submission_requires_space CHECK (
    (submission_id IS NULL) = (journal_space_id IS NULL)
  )
);

CREATE TABLE public.subunit_approvals (
  target_id uuid PRIMARY KEY REFERENCES public.targets (id) ON DELETE CASCADE,
  decision text NOT NULL CHECK (decision IN ('approved', 'rejected')),
  decided_by uuid NOT NULL REFERENCES public.users (id),
  decided_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX channel_destinations_owner_id_idx ON public.channel_destinations (owner_id);
CREATE INDEX journal_space_editors_user_id_idx ON public.journal_space_editors (user_id);

-- ---------------------------------------------------------------------------------------------
-- functions and triggers
-- ---------------------------------------------------------------------------------------------

-- Mirror every new Supabase Auth user into public.users with its sign-in provider (R2.2).
CREATE FUNCTION public.handle_new_auth_user() RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
  v_method text := COALESCE(nullif(NEW.raw_app_meta_data ->> 'provider', ''), 'email');
BEGIN
  INSERT INTO public.users (id, sign_in_method)
  VALUES (NEW.id, v_method)
  ON CONFLICT (id) DO NOTHING;
  RETURN NEW;
END;
$$;

-- Second layer behind the missing UPDATE grant on public.users (R4.9): refuse any insert with
-- is_operator = true or any change to is_operator unless the caller is postgres or service_role.
-- Inside a SECURITY DEFINER function current_user is the owner, so the caller is read from the
-- `role` setting (set by SET ROLE, as PostgREST and tests do) and falls back to session_user.
CREATE FUNCTION public.guard_is_operator() RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
  v_role text := nullif(nullif(current_setting('role', true), 'none'), '');
  v_caller text := COALESCE(v_role, session_user::text);
BEGIN
  IF (TG_OP = 'INSERT' AND NEW.is_operator)
     OR (TG_OP = 'UPDATE' AND NEW.is_operator IS DISTINCT FROM OLD.is_operator) THEN
    IF v_caller NOT IN ('postgres', 'service_role', 'supabase_admin') THEN
      RAISE EXCEPTION 'only postgres or service_role may change is_operator'
        USING ERRCODE = 'insufficient_privilege';
    END IF;
  END IF;
  RETURN NEW;
END;
$$;

-- Rejecting a sub-unit author list deactivates its target (R7.7).
CREATE FUNCTION public.apply_subunit_decision() RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
  IF NEW.decision = 'rejected' THEN
    UPDATE public.targets
    SET active = false
    WHERE id = NEW.target_id;
  END IF;
  RETURN NEW;
END;
$$;

REVOKE EXECUTE ON FUNCTION
  public.handle_new_auth_user(),
  public.guard_is_operator(),
  public.apply_subunit_decision()
FROM PUBLIC, anon, authenticated;

CREATE TRIGGER on_auth_user_created
  AFTER INSERT ON auth.users
  FOR EACH ROW
  EXECUTE FUNCTION public.handle_new_auth_user();

CREATE TRIGGER users_guard_is_operator
  BEFORE INSERT OR UPDATE ON public.users
  FOR EACH ROW
  EXECUTE FUNCTION public.guard_is_operator();

CREATE TRIGGER subunit_approvals_apply_decision
  AFTER INSERT ON public.subunit_approvals
  FOR EACH ROW
  EXECUTE FUNCTION public.apply_subunit_decision();

-- ---------------------------------------------------------------------------------------------
-- row level security and base privileges
-- ---------------------------------------------------------------------------------------------

ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.channel_destinations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.journal_spaces ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.journal_space_editors ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.targets ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.subunit_approvals ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON
  public.users,
  public.channel_destinations,
  public.journal_spaces,
  public.journal_space_editors,
  public.targets,
  public.subunit_approvals
FROM PUBLIC, anon, authenticated;

GRANT SELECT ON
  public.users,
  public.journal_spaces,
  public.journal_space_editors,
  public.targets,
  public.subunit_approvals
TO authenticated;

GRANT INSERT (
  owner_id,
  type,
  identifier,
  notebook_url,
  ror_id,
  subunit_selection,
  link_frequency,
  code_frequency
) ON public.targets TO authenticated;

GRANT UPDATE (
  link_frequency,
  code_frequency
) ON public.targets TO authenticated;

GRANT DELETE ON public.targets TO authenticated;

GRANT INSERT (
  target_id,
  decision,
  decided_by
) ON public.subunit_approvals TO authenticated;
