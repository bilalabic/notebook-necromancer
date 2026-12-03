-- Resolver core tables. Row level security is on with no policies here; web-panel adds the
-- read policies. target_id carries no foreign key: targets are created by a later migration.

CREATE TABLE public.papers (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  doi text UNIQUE,
  arxiv_id text UNIQUE,
  openalex_id text UNIQUE,
  notebook_url text UNIQUE,
  submission_id text UNIQUE,
  title text NOT NULL,
  publication_date date,
  publication_date_precision text
    CHECK (publication_date_precision IN ('year', 'month', 'day')),
  publication_date_source text
    CHECK (publication_date_source IN ('journal', 'preprint', 'notebook_commit', 'notebook_version')),
  first_arxiv_version_date date,
  confidential boolean NOT NULL DEFAULT false,
  code_link_status text,
  paper_text_status text CHECK (paper_text_status IN ('stored', 'unavailable')),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT papers_has_identifier CHECK (
    doi IS NOT NULL OR arxiv_id IS NOT NULL OR openalex_id IS NOT NULL
    OR notebook_url IS NOT NULL OR submission_id IS NOT NULL
  )
);

CREATE TABLE public.artifacts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  paper_id uuid NOT NULL REFERENCES public.papers (id) ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN ('code', 'data', 'supplementary', 'notebook')),
  source text NOT NULL
    CHECK (source IN ('github', 'zenodo', 'kaggle', 'colab', 'code', 'other')),
  url text NOT NULL,
  normalized_url text NOT NULL,
  repo_path text,
  ref text,
  discovery_step text NOT NULL,
  revision_source text
    CHECK (revision_source IN ('publication_date', 'earliest_commit', 'current')),
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT artifacts_paper_kind_url_key UNIQUE (paper_id, kind, normalized_url)
);

CREATE TABLE public.target_papers (
  target_id uuid NOT NULL,
  paper_id uuid NOT NULL REFERENCES public.papers (id),
  first_seen_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (target_id, paper_id)
);

CREATE TABLE public.target_resolutions (
  target_id uuid PRIMARY KEY,
  result text NOT NULL,
  match_rule text,
  matched_author_ids text[] NOT NULL DEFAULT '{}',
  paper_count int NOT NULL DEFAULT 0,
  last_added_paper_ids uuid[] NOT NULL DEFAULT '{}',
  unavailable_service text,
  awaiting_approval boolean NOT NULL DEFAULT false,
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE public.authorships (
  paper_id uuid NOT NULL REFERENCES public.papers (id) ON DELETE CASCADE,
  position int NOT NULL,
  author_name text NOT NULL,
  openalex_author_id text,
  orcid text CHECK (orcid ~ '^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$'),
  PRIMARY KEY (paper_id, position)
);

CREATE INDEX authorships_orcid_idx ON public.authorships (orcid);
CREATE INDEX artifacts_paper_id_idx ON public.artifacts (paper_id);
CREATE INDEX target_papers_paper_id_idx ON public.target_papers (paper_id);

ALTER TABLE public.papers ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.artifacts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.target_papers ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.target_resolutions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.authorships ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON public.papers, public.artifacts, public.target_papers, public.target_resolutions,
  public.authorships FROM PUBLIC, anon;

GRANT SELECT, INSERT, UPDATE ON public.papers, public.artifacts, public.target_papers,
  public.target_resolutions, public.authorships TO necro_resolver;
GRANT SELECT ON public.papers TO necro_verifier;
GRANT SELECT ON public.papers, public.artifacts TO necro_code_pulse;
GRANT INSERT ON public.artifacts TO necro_code_pulse;
GRANT SELECT ON public.papers, public.artifacts, public.target_papers, public.target_resolutions
  TO necro_link_pulse, necro_reporter, necro_scheduler;
GRANT SELECT ON public.authorships TO necro_reporter;
GRANT SELECT ON public.papers, public.artifacts, public.target_papers, public.target_resolutions,
  public.authorships TO authenticated;
