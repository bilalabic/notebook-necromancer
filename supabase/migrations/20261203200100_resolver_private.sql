-- Resolver private tables. engine.paper_texts is readable only by the resolver and the verifier;
-- necro_repairer gets no privilege on it. Row level security is on for the two public tables
-- with no policies here; web-panel adds the read policies.

CREATE TABLE engine.paper_texts (
  paper_id uuid PRIMARY KEY REFERENCES public.papers (id) ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN ('arxiv_source', 'pdf', 'submission_manuscript')),
  blob_namespace text NOT NULL,
  blob_key text NOT NULL,
  sha256 text NOT NULL,
  stored_at timestamptz NOT NULL
);

CREATE TABLE public.subunit_author_matches (
  target_id uuid NOT NULL,
  openalex_author_id text NOT NULL,
  author_name text,
  matching_works int,
  evidence text[],
  PRIMARY KEY (target_id, openalex_author_id)
);

CREATE TABLE public.institution_candidates (
  job_id uuid NOT NULL,
  rank int,
  ror_id text NOT NULL,
  name text,
  country text,
  parent_ror_id text,
  PRIMARY KEY (job_id, ror_id)
);

ALTER TABLE public.subunit_author_matches ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.institution_candidates ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON engine.paper_texts FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON public.subunit_author_matches, public.institution_candidates FROM PUBLIC, anon;

GRANT SELECT, INSERT, UPDATE, DELETE ON engine.paper_texts TO necro_resolver;
GRANT SELECT ON engine.paper_texts TO necro_verifier;

GRANT SELECT, INSERT, UPDATE ON public.subunit_author_matches, public.institution_candidates
  TO necro_resolver;
GRANT SELECT ON public.subunit_author_matches, public.institution_candidates TO authenticated;
