-- Web panel removal_requests table, transition guard trigger and request_removal function
-- (owner: web-panel spec).
-- Covers web-panel R4.10, R10.4, R10.5, R10.6, R10.7, R10.9, R10.10.
-- Only service_role may execute public.request_removal so only the server's verified session user
-- ID and verified users.orcid decide accepted_author. Operators review pending requests through
-- authenticated RLS + column-limited UPDATE + the status transition trigger.

-- ---------------------------------------------------------------------------------------------
-- table and indexes
-- ---------------------------------------------------------------------------------------------

CREATE TABLE public.removal_requests (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  paper_id uuid NOT NULL,
  requester_user_id uuid REFERENCES public.users (id) ON DELETE SET NULL,
  contact_email text,
  ip_hash text NOT NULL CHECK (btrim(ip_hash) <> ''),
  status text NOT NULL CHECK (
    status IN ('pending', 'accepted_author', 'accepted_operator', 'rejected')
  ),
  created_at timestamptz NOT NULL DEFAULT now(),
  decided_at timestamptz,
  decided_by uuid REFERENCES public.users (id) ON DELETE SET NULL,
  CONSTRAINT removal_requests_requester_or_contact CHECK (
    requester_user_id IS NOT NULL
    OR (contact_email IS NOT NULL AND btrim(contact_email) <> '')
  )
);

CREATE INDEX removal_requests_paper_status_idx
  ON public.removal_requests (paper_id, status);

CREATE INDEX removal_requests_unsigned_ip_created_idx
  ON public.removal_requests (ip_hash, created_at)
  WHERE requester_user_id IS NULL;

CREATE INDEX removal_requests_pending_created_idx
  ON public.removal_requests (created_at)
  WHERE status = 'pending';

-- ---------------------------------------------------------------------------------------------
-- status transition guard trigger (R10.6, R10.7)
-- ---------------------------------------------------------------------------------------------

-- Allows only pending -> accepted_operator or pending -> rejected on UPDATE.
CREATE FUNCTION public.guard_removal_status_transition() RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
  IF OLD.status <> 'pending' THEN
    RAISE EXCEPTION 'removal_requests cannot change after status %', OLD.status
      USING ERRCODE = 'check_violation';
  END IF;

  IF NEW.status NOT IN ('accepted_operator', 'rejected') THEN
    RAISE EXCEPTION 'removal_requests may transition only from pending to accepted_operator or rejected'
      USING ERRCODE = 'check_violation';
  END IF;

  RETURN NEW;
END;
$$;

CREATE TRIGGER removal_requests_guard_status_transition
  BEFORE UPDATE ON public.removal_requests
  FOR EACH ROW
  EXECUTE FUNCTION public.guard_removal_status_transition();

-- ---------------------------------------------------------------------------------------------
-- service_role-only request_removal function (R10.4, R10.5, R10.9, R10.10)
-- ---------------------------------------------------------------------------------------------

CREATE FUNCTION public.request_removal(
  p uuid,
  requester uuid,
  contact text,
  ip_hash text
) RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
  v_contact text := nullif(btrim(contact), '');
  v_ip_hash text := nullif(btrim(ip_hash), '');
  v_day_start timestamptz := date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC';
  v_today_count int := 0;
  v_daily_limit constant int := 5;
BEGIN
  IF v_ip_hash IS NULL THEN
    RAISE EXCEPTION 'ip_hash is required'
      USING ERRCODE = 'check_violation';
  END IF;

  IF p IS NULL OR NOT public.is_public_paper(p) THEN
    RETURN 'not_found';
  END IF;

  -- Verified author check: users.orcid is written only by the service role (R10.4, R10.10).
  IF requester IS NOT NULL AND EXISTS (
    SELECT 1
    FROM public.users AS u
    JOIN public.authorships AS a
      ON a.paper_id = p
     AND a.orcid IS NOT NULL
     AND a.orcid = u.orcid
    WHERE u.id = requester
      AND u.orcid IS NOT NULL
  ) THEN
    INSERT INTO public.removal_requests (
      paper_id,
      requester_user_id,
      contact_email,
      ip_hash,
      status,
      decided_at,
      decided_by
    )
    VALUES (
      p,
      requester,
      v_contact,
      v_ip_hash,
      'accepted_author',
      now(),
      requester
    );
    RETURN 'accepted_author';
  END IF;

  -- Every non-author request requires a contact e-mail address (R10.5).
  IF v_contact IS NULL THEN
    RAISE EXCEPTION 'contact_email is required for non-author removal requests'
      USING ERRCODE = 'check_violation';
  END IF;

  -- Enforce daily rate limit for unsigned requests per IP hash atomically (R10.9).
  IF requester IS NULL THEN
    PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(v_ip_hash, 0));

    SELECT count(*)::int
    INTO v_today_count
    FROM public.removal_requests AS rr
    WHERE rr.requester_user_id IS NULL
      AND rr.ip_hash = v_ip_hash
      AND rr.created_at >= v_day_start;

    IF v_today_count >= v_daily_limit THEN
      RETURN 'rate_limited';
    END IF;
  END IF;

  INSERT INTO public.removal_requests (
    paper_id,
    requester_user_id,
    contact_email,
    ip_hash,
    status
  )
  VALUES (
    p,
    requester,
    v_contact,
    v_ip_hash,
    'pending'
  );
  RETURN 'pending';
END;
$$;

-- ---------------------------------------------------------------------------------------------
-- row level security, policies and explicit revokes/grants (R4.10, R10.6, R10.7, R10.10, X10)
-- ---------------------------------------------------------------------------------------------

ALTER TABLE public.removal_requests ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.removal_requests FROM PUBLIC, anon, authenticated;

GRANT SELECT ON public.removal_requests TO authenticated;
GRANT UPDATE (status, decided_at, decided_by) ON public.removal_requests TO authenticated;
GRANT ALL ON public.removal_requests TO service_role;

CREATE POLICY removal_requests_select_authenticated ON public.removal_requests
  FOR SELECT TO authenticated
  USING (public.is_operator() OR requester_user_id = auth.uid());

CREATE POLICY removal_requests_update_operator ON public.removal_requests
  FOR UPDATE TO authenticated
  USING (public.is_operator() AND status = 'pending')
  WITH CHECK (
    public.is_operator()
    AND status IN ('accepted_operator', 'rejected')
    AND (decided_by IS NULL OR decided_by = auth.uid())
  );

REVOKE EXECUTE ON FUNCTION
  public.guard_removal_status_transition()
FROM PUBLIC, anon, authenticated, service_role;

REVOKE EXECUTE ON FUNCTION
  public.request_removal(uuid, uuid, text, text)
FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION
  public.request_removal(uuid, uuid, text, text)
TO service_role;
