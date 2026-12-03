# Design Document: resolver

## Overview

The resolver turns a target input (paper, person, institution, sub-unit, notebook, journal submission) into `papers` rows with metadata, authorships, artifacts (code, data, supplementary, notebook) and a stored paper text. It also provides the source adapters (git, Software Heritage, Kaggle, Colab) that code-pulse calls. It is deterministic code: no model call, no import of `necromancer_worker.model` or `openai` (R16.7).

It is built on worker-foundation's `core` package (DC4) and runs before necromancer-mcp exists. External sources are reached through Protocols named after the necromancer-mcp tools, implemented in tests by in-memory fakes, and filled with the necromancer-mcp library later by dependency injection (DC3). Stages are plain functions that scheduler-events wires into the queue later (DC8).

## Architecture

Package `necromancer_worker.resolver` in `services/worker/src/`:

| Module | Purpose | Requirements |
| --- | --- | --- |
| `models.py` | Enums and frozen dataclasses shared by the package | all |
| `config.py` | `ResolverSettings` (defaults below), read through `core.settings` | R4.6, R5.6, R6.2, R16 |
| `deps.py` | `Sources` and `ResolverDeps` dataclasses (dependency injection) | all |
| `inputs.py` | Classify and normalize target inputs | R1 |
| `sources.py` | Protocols for every external source and result types | R16 |
| `fakes.py` | In-memory fakes of every Protocol in `sources.py` and `store.py` | tests |
| `store.py` | `ResolverStore` Protocol, identity merge, `InMemoryResolverStore` | R3, R6, R7, R17 |
| `pg_store.py` | `PostgresResolverStore` on `core.db` (role `necro_resolver`) | R3, R10 |
| `clients/crossref.py`, `clients/ror.py`, `clients/datacite.py`, `clients/github.py` | Worker-side HTTP clients on `core.http` | R2.2, R4.3, R5, R8.3, R9.1, R16 |
| `metadata.py` | Paper metadata merge, dates, authorships | R2 |
| `code_links.py` | GitHub URL extraction and the code link discovery order | R8 |
| `data_links.py` | Data and supplementary links | R9 |
| `paper_text.py` | Download and store arXiv source or open PDF in the dedicated paper-text store; extract PDF text with `pypdf` | R8.7, R10 |
| `paper.py` | `resolve_paper`: metadata, upsert, text, code links, data links | R2, R3, R8, R9, R10 |
| `person.py` | ORCID and GitHub person targets | R4 |
| `institution.py` | ROR institution targets and `institution_search` | R5 |
| `subunit.py` | Affiliation scan, approval, monitoring | R6 |
| `refresh.py` | Re-list a target's works and add new papers | R7 |
| `notebook.py` | Notebook targets | R12 |
| `submission.py` | Journal submission papers and confidential text deletion | R11 |
| `adapters/git.py` | git CLI: head, commit for a date, snapshot, file at path | R15 |
| `adapters/swh.py` | Software Heritage snapshot download | R15.4 |
| `adapters/kaggle.py` | Kaggle CLI notebook and data pulls | R13 |
| `adapters/colab.py` | Drive-hosted Colab download | R14 |
| `targets.py` | `TargetReader` Protocol, `resolve_target` dispatcher | R6.4, R17 |
| `stage.py` | `run_resolving`, `run_resolve_target`, `run_institution_search` | R16.6, R17 |
| `__main__.py` | CLI for manual runs | DC8 |

```mermaid
flowchart LR
  stage[stage.py] --> targets[targets.py]
  targets --> paper[paper.py] & person[person.py] & inst[institution.py] & sub[subunit.py] & nb[notebook.py] & subm[submission.py]
  person & inst & sub --> refresh[refresh.py] --> paper
  paper --> meta[metadata.py] & code[code_links.py] & data[data_links.py] & text[paper_text.py]
  meta & code & data & text & person & inst --> sources[sources.py Protocols]
  sources -.fakes / necromancer-mcp / clients.-> ext[(external)]
  paper & targets --> store[store.py / pg_store.py] --> db[(Postgres)]
  text & subm --> blob[core.blobstore]
  codepulse[code-pulse] --> adapters[adapters/*]
```

Imports allowed: `necromancer_worker.core.*` and modules inside `resolver`. Nothing else in the worker (DC2, DC11).

## Components and interfaces

### Models (`models.py`)

```python
class ResolutionResult(StrEnum):
    RESOLVED = "resolved"; PAPER_NOT_FOUND = "paper_not_found"
    AUTHOR_NOT_MATCHED = "author_not_matched"; INSTITUTION_NOT_FOUND = "institution_not_found"
    UNSUPPORTED_INPUT = "unsupported_input"; AWAITING_APPROVAL = "awaiting_approval"
    CODE_LINK_NOT_FOUND = "code_link_not_found"; NOT_ACCESSIBLE = "not_accessible"
    SOURCE_UNAVAILABLE = "source_unavailable"

class ArtifactKind(StrEnum): CODE, DATA, SUPPLEMENTARY, NOTEBOOK
class ArtifactSource(StrEnum): GITHUB, ZENODO, KAGGLE, COLAB, CODE, OTHER
class DiscoveryStep(StrEnum):
    ARXIV_TEXT, DATACITE, CROSSREF, CODE_AVAILABILITY_SECTION, DATA_AVAILABILITY_SECTION,
    OPENALEX, SUBMISSION, NOTEBOOK_INPUT, KAGGLE_METADATA
class DatePrecision(StrEnum): YEAR, MONTH, DAY
class PublicationDateSource(StrEnum): JOURNAL, PREPRINT, NOTEBOOK_COMMIT, NOTEBOOK_VERSION
# revision_source: the value set belongs to code-pulse (publication_date | earliest_commit | current);
# the resolver writes only "current" for history-less notebooks and leaves it empty otherwise.
REVISION_SOURCE_CURRENT: Final = "current"
class MatchRule(StrEnum): ORCID, GITHUB_ORCID, GITHUB_CODE_OWNER

@dataclass(frozen=True)
class PaperIdentity:
    doi: str | None; arxiv_id: str | None; openalex_id: str | None
    notebook_url: str | None; submission_id: str | None

@dataclass(frozen=True)
class PaperRecord:
    identity: PaperIdentity; title: str
    publication_date: date | None; publication_date_precision: DatePrecision | None
    publication_date_source: PublicationDateSource | None
    first_arxiv_version_date: date | None; confidential: bool

@dataclass(frozen=True)
class ArtifactRecord:
    kind: ArtifactKind; source: ArtifactSource; url: str; normalized_url: str
    discovery_step: DiscoveryStep; repo_path: str | None = None; ref: str | None = None
    revision_source: str | None = None   # only REVISION_SOURCE_CURRENT or None (R12.6)

@dataclass(frozen=True)
class AuthorshipRecord:
    position: int; author_name: str; openalex_author_id: str | None; orcid: str | None
```

### Inputs (`inputs.py`)

```python
@dataclass(frozen=True)
class PaperInput: doi: str | None; arxiv_id: str | None
@dataclass(frozen=True)
class PersonInput: orcid: str | None; github_login: str | None
@dataclass(frozen=True)
class InstitutionInput: ror_id: str
@dataclass(frozen=True)
class NotebookInput:
    source: ArtifactSource  # KAGGLE, COLAB or GITHUB
    url: str; repo_url: str | None; ref: str | None; path: str | None

TargetInput = PaperInput | PersonInput | InstitutionInput | NotebookInput

class InputError(Exception):  # code: "invalid_orcid" | "unsupported_input"
    code: str

def normalize_doi(raw: str) -> str | None: ...
def normalize_arxiv_id(raw: str) -> str | None: ...
def normalize_orcid(raw: str) -> str | None: ...        # None if not ORCID-shaped
def orcid_checksum_ok(orcid: str) -> bool: ...          # ISO 7064 11,2
def normalize_ror_id(raw: str) -> str | None: ...
def normalize_github_login(raw: str) -> str | None: ...
def classify_notebook_url(raw: str) -> NotebookInput | None: ...
def classify_input(raw: str) -> TargetInput: ...        # raises InputError
```

All normalizers are pure and idempotent (`f(f(x)) == f(x)`), which the Hypothesis tests assert. `classify_notebook_url` maps `github.com/.../blob/...`, `raw.githubusercontent.com/...`, `nbviewer.org/github/...` and `colab.research.google.com/github/...` to source `GITHUB` with the same `(repo_url, ref, path)` (R1.7, R1.9); only Colab URLs that do not point to GitHub give source `COLAB` (R1.10).

### Sources (`sources.py`)

```python
@dataclass(frozen=True)
class SourceUnavailable:  # named so it never shadows core.http.Unavailable
    service: str; reason: str          # timeout | connection_error | rate_limited | http_5xx | ...

@dataclass(frozen=True)
class NotFound: service: str

type Lookup[T] = T | NotFound | SourceUnavailable

class OpenAlexSource(Protocol):
    def work(self, *, doi: str | None = None, arxiv_id: str | None = None,
             openalex_id: str | None = None) -> Lookup[OpenAlexWork]: ...
    def author_by_orcid(self, orcid: str) -> Lookup[OpenAlexAuthor]: ...
    def institution_by_ror(self, ror_id: str) -> Lookup[OpenAlexInstitution]: ...
    def works_of_author(self, author_id: str) -> Lookup[list[OpenAlexWork]]: ...       # all pages
    def works_of_institution(self, institution_id: str) -> Lookup[list[OpenAlexWork]]: ...
    def works_referencing_url(self, url: str) -> Lookup[list[OpenAlexWork]]: ...

class ArxivSource(Protocol):
    def metadata(self, arxiv_id: str) -> Lookup[ArxivRecord]: ...    # versions with dates
    def download_source(self, arxiv_id: str, dest: Path) -> Lookup[Path]: ...

class ZenodoSource(Protocol):
    def record(self, record_id_or_doi: str) -> Lookup[ZenodoRecord]: ...

class SoftwareHeritageSource(Protocol):
    def snapshot_at(self, origin_url: str, before: datetime | None) -> Lookup[SwhSnapshot]: ...
    def download_directory(self, swhid: str, dest: Path) -> Lookup[Path]: ...

class CrossrefSource(Protocol):
    def work(self, doi: str) -> Lookup[CrossrefWork]: ...
class DataCiteSource(Protocol):
    def relations(self, doi: str) -> Lookup[list[DataCiteRelation]]: ...
class RorSource(Protocol):
    def organization(self, ror_id: str) -> Lookup[RorOrganization]: ...   # with children
    def search(self, name: str, limit: int) -> Lookup[list[RorOrganization]]: ...
class GitHubSource(Protocol):
    def profile_orcid(self, login: str) -> Lookup[str | None]: ...
    def public_repos(self, login: str) -> Lookup[list[str]]: ...           # non-fork, normalized
class Downloader(Protocol):
    def get_bytes(self, url: str, max_bytes: int) -> Lookup[bytes]: ...    # PDFs, Drive files
```

`OpenAlexWork` and the other source records are frozen dataclasses holding only the fields the resolver reads. The first four Protocols (`OpenAlexSource`, `ArxivSource`, `ZenodoSource`, `SoftwareHeritageSource`) take their implementation from the necromancer-mcp library later. The Crossref, DataCite, ROR, GitHub and `Downloader` implementations live in `clients/` on `core.http`.

### Store (`store.py`)

```python
class ResolverStore(Protocol):
    def upsert_paper(self, paper: PaperRecord) -> UUID: ...                # R3.1, R3.3
    def add_artifacts(self, paper_id: UUID, items: Sequence[ArtifactRecord]) -> int: ...  # R9.5
    def replace_authorships(self, paper_id: UUID, items: Sequence[AuthorshipRecord]) -> None: ...
    def link_target(self, target_id: UUID, paper_ids: Sequence[UUID]) -> list[UUID]: ...  # new links
    def target_paper_ids(self, target_id: UUID) -> set[UUID]: ...
    def save_resolution(self, target_id: UUID, resolution: TargetResolution) -> None: ...
    def save_subunit_matches(self, target_id: UUID, matches: Sequence[SubunitMatch]) -> None: ...
    def save_institution_candidates(self, job_id: UUID,
                                    items: Sequence[InstitutionCandidate]) -> None: ...
    def save_paper_text(self, paper_id: UUID, text: StoredText) -> None: ...
    def paper_text(self, paper_id: UUID) -> StoredText | None: ...
    def delete_paper_text(self, paper_id: UUID) -> StoredText | None: ...
    def set_paper_status(self, paper_id: UUID, *, code_link: ResolutionResult | None = None,
                         paper_text: str | None = None) -> None: ...

def merge_identity(existing: PaperRecord, new: PaperRecord) -> PaperRecord: ...  # pure
```

`merge_identity` adds missing identifiers and never overwrites a stored identifier (R3.3); `InMemoryResolverStore` and `PostgresResolverStore` both use it. Postgres upserts match on any of DOI, arXiv ID, OpenAlex ID, notebook URL or submission ID inside one transaction (`SELECT ... FOR UPDATE`, then `INSERT` or `UPDATE`).

### Resolution functions

```python
def resolve_paper_metadata(ident: PaperInput, s: Sources) -> PaperMetadata | ResolutionResult | SourceUnavailable: ...
def choose_publication_date(journal: PartialDate | None, preprint: date | None
                            ) -> tuple[date | None, DatePrecision | None, PublicationDateSource | None]: ...
def extract_github_urls(text: str) -> list[str]: ...           # normalized, order kept, no dups
def find_code_links(meta: PaperMetadata, text: str | None, s: Sources
                    ) -> list[ArtifactRecord] | ResolutionResult | SourceUnavailable: ...
def find_data_links(meta: PaperMetadata, text: str | None, s: Sources) -> list[ArtifactRecord]: ...
def store_paper_text(paper_id: UUID, meta: PaperMetadata, s: Sources,
                     paper_text_store: BlobStore, store: ResolverStore) -> str: ...  # "stored" | "unavailable"
def read_paper_text(paper_id: UUID, store: ResolverStore, paper_text_store: BlobStore) -> str | None: ...  # LaTeX or pypdf text (R8.7)
def resolve_paper(ident: PaperInput, deps: ResolverDeps) -> PaperOutcome: ...
def resolve_person(target_id: UUID, person: PersonInput, deps: ResolverDeps) -> TargetOutcome: ...
def match_github_code_owner(login: str, s: Sources, threshold: float) -> str | ResolutionResult | SourceUnavailable: ...
def resolve_institution(target_id: UUID, ror_id: str, deps: ResolverDeps) -> TargetOutcome: ...
def run_institution_search(job_id: UUID, query: InstitutionQuery, deps: ResolverDeps) -> str: ...
def scan_subunit(target_id: UUID, parent_ror_id: str, name: str, deps: ResolverDeps) -> TargetOutcome: ...
def affiliation_matches(name: str, affiliation: str) -> bool: ...  # NFKC, casefold, whitespace
def resolve_approved_subunit(target_id: UUID, approval: SubunitApproval, deps: ResolverDeps) -> TargetOutcome: ...
def refresh_target(target: TargetRef, deps: ResolverDeps) -> TargetOutcome: ...
def resolve_notebook(target_id: UUID | None, nb: NotebookInput, deps: ResolverDeps) -> PaperOutcome: ...
def resolve_submission(payload: SubmissionPayload, deps: ResolverDeps) -> PaperOutcome: ...
def delete_confidential_text(paper_id: UUID, deps: ResolverDeps) -> bool: ...  # R11.5
def resolve_target(target: TargetRef, deps: ResolverDeps) -> TargetOutcome: ...  # R17
```

`ResolverDeps` (in `deps.py`) is a frozen dataclass holding `Sources` (one field per Protocol), `ResolverStore`, `TargetReader`, `paper_text_store` (the dedicated paper-text `BlobStore`, see Data model), `ResolverSettings` and `core.clock.Clock`. `resolve_paper` runs: metadata, `upsert_paper`, `replace_authorships`, paper text, code links (using the stored text for step 1 and step 4; for a PDF the text is extracted with `pypdf`, R8.7), data links (using the text for the data availability section). The text step runs before link discovery because R8 and R9.3 read it.

`TargetReader` (in `targets.py`) is the resolver's read view of web-panel's tables:

```python
class TargetReader(Protocol):
    def target(self, target_id: UUID) -> TargetRef | None: ...
    def subunit_approval(self, target_id: UUID) -> SubunitApproval | None: ...
```

The resolver ships the Protocol and an in-memory implementation. The Postgres implementation over `public.targets` and `public.subunit_approvals` is written in scheduler-events' wiring, after web-panel's migrations exist (Decision 4).

### Adapters (used by code-pulse)

```python
class GitAdapter:
    def __init__(self, runner: GitRunner, settings: ResolverSettings) -> None: ...
    def default_branch_head(self, repo_url: str) -> CommitRef | NotFound | SourceUnavailable: ...      # R15.1
    def commit_last_before(self, repo_url: str, before: datetime) -> CommitRef | NotFound | SourceUnavailable: ...  # R15.2
    def commit_for_publication(self, repo_url: str, day: date
                               ) -> CommitChoice | NotFound | SourceUnavailable: ...                     # R15.9, R15.10
    def snapshot(self, repo_url: str, commit: str, dest: Path) -> CommitRef | NotFound | SourceUnavailable: ...  # R15.3
    def notebook_at(self, repo_url: str, ref: str, path: str, dest: Path
                    ) -> NotebookFile | NotFound | SourceUnavailable: ...                                # R15.8

def select_commit(history: Sequence[CommitRef], day: date) -> CommitChoice | None: ...  # pure

class GitRunner(Protocol):
    def run(self, args: Sequence[str], cwd: Path | None, env: Mapping[str, str]) -> GitOutput: ...

class SwhAdapter:      # R15.4 over SoftwareHeritageSource
    def snapshot(self, origin_url: str, before: datetime | None, dest: Path) -> SwhCheckout | NotFound | SourceUnavailable: ...

class KaggleAdapter:   # R13
    def __init__(self, cli: KaggleCli, credentials: KaggleCredentials | None) -> None: ...
    def notebook(self, ref: str, dest: Path) -> KaggleNotebook | KaggleError: ...
    def data_source(self, ref: str, dest: Path) -> Path | KaggleError: ...

class ColabAdapter:    # R14, Drive-hosted only; a Colab-GitHub URL returns ColabError("not_supported")
    def notebook(self, url: str, dest: Path) -> Path | ColabError: ...
```

Colab-GitHub URLs are classified as source `github` (R1.9) and always fetched by `GitAdapter.notebook_at` at the commit code-pulse selects (R14.6).

`KaggleCredentials` wraps the single `Secret` `KAGGLE_API_TOKEN`; the adapter passes it to the CLI only as the environment variable of the same name, which the Kaggle CLI pinned by worker-foundation reads (R13.7).

`CommitChoice` carries the commit and a reason `on_or_before_publication` or `no_commit_before_publication`. `select_commit` treats "on or before" as commit time (UTC) before the start of the next day. `GitRunner`'s default implementation calls the `git` executable through `subprocess.run` with an argument list, a timeout and `GIT_TERMINAL_PROMPT=0`. Snapshots use `git clone --filter=blob:none --no-checkout` and then `git checkout <commit>`. Nothing in the module pushes, forks or opens a pull request (R15.6).

### Stage functions (`stage.py`)

```python
def make_stage_functions(deps: ResolverDeps) -> ResolverStages: ...

@dataclass(frozen=True)
class ResolverStages:
    run_resolving: Callable[[StageContext], StageResult]
    run_resolve_target: Callable[[StageContext], StageResult]
    run_institution_search: Callable[[StageContext], StageResult]
```

Each function reads its input from worker-foundation's `StageContext`: `run_resolving` uses the run's paper ID (and, for a confidential submission run, `payload` holding the `SubmissionPayload` fields; such a run has no paper ID yet, so its `StageResult` carries the created or matched paper's ID in `details["paper_id"]`, and attached code files become one `code` artifact with source `other` and URL `necro-intake://<intake_id>/code/`); `run_resolve_target` uses `StageContext.target_id`; `run_institution_search` uses the job ID and `payload` (`{"ror_id": ...}` or `{"name": ...}`). A missing `target_id` or a malformed `payload` returns `failed` with error class `code` and reason `invalid_job_input`. Each returns `StageResult`:

| Resolver result | `StageResult.outcome` | `error_class` | `reason_code` |
| --- | --- | --- | --- |
| `resolved`, `awaiting_approval`, `code_link_not_found`, `paper_not_found`, `author_not_matched`, `institution_not_found`, `unsupported_input` | `done` | none | the resolution result |
| `source_unavailable` | `failed` | `network_external` | `source_unavailable` (details: service) |
| `kaggle_credentials_missing` | `failed` | `infrastructure` | `kaggle_credentials_missing` |
| missing or malformed job input | `failed` | `code` | `invalid_job_input` |

The scheduler decides what these mean for the run (scheduler-events R7, R8, R12).

### CLI (`__main__.py`)

The CLI builds a `StageContext` with worker-foundation's `run_cli` helper and its common options (`--paper-id`, `--target-id`, `--payload-json`), then calls the same stage functions (DC8):

```text
python -m necromancer_worker.resolver classify "<input>"
python -m necromancer_worker.resolver resolve-target --target-id UUID [--dry-run]
python -m necromancer_worker.resolver institution-search --payload-json '{"name": "..."}'
python -m necromancer_worker.resolver resolving --paper-id UUID [--payload-json '{...submission...}']
```

With `--dry-run` the CLI uses `InMemoryResolverStore` and prints the result as JSON. Otherwise it uses `PostgresResolverStore`. The four external-source implementations come from `mcp_sources.resolver_sources` once necromancer-mcp is merged; until then the CLI uses a `NotConfigured` source that returns `SourceUnavailable("not_configured")`. The `clients/` implementations are built from settings read through `core.settings`.

## Data model

All tables live in `supabase/migrations/`, owned by resolver. The migration timestamps sort after worker-foundation's role migration.

`20261203200000_resolver_core.sql` (schema `public`, RLS enabled; read policies for the panel are added by web-panel):

| Table | Columns |
| --- | --- |
| `papers` | `id uuid pk default gen_random_uuid()`, `doi text unique`, `arxiv_id text unique`, `openalex_id text unique`, `notebook_url text unique`, `submission_id text unique`, `title text not null`, `publication_date date`, `publication_date_precision text check in ('year','month','day')`, `publication_date_source text check in ('journal','preprint','notebook_commit','notebook_version')`, `first_arxiv_version_date date`, `confidential boolean not null default false`, `code_link_status text`, `paper_text_status text check in ('stored','unavailable')`, `created_at timestamptz not null default now()`, `updated_at timestamptz not null default now()`, check: at least one identifier not null |
| `artifacts` | `id uuid pk`, `paper_id uuid not null references papers on delete cascade`, `kind text check in ('code','data','supplementary','notebook')`, `source text check in ('github','zenodo','kaggle','colab','code','other')`, `url text not null`, `normalized_url text not null`, `repo_path text`, `ref text`, `discovery_step text not null`, `revision_source text check in ('publication_date','earliest_commit','current')` (value set owned by code-pulse; the resolver writes only `current`), `created_at timestamptz`, unique `(paper_id, kind, normalized_url)` |
| `target_papers` | `target_id uuid not null`, `paper_id uuid not null references papers`, `first_seen_at timestamptz not null default now()`, pk `(target_id, paper_id)` |
| `target_resolutions` | `target_id uuid pk`, `result text not null`, `match_rule text`, `matched_author_ids text[] not null default '{}'`, `paper_count int not null default 0`, `last_added_paper_ids uuid[] not null default '{}'`, `unavailable_service text`, `awaiting_approval boolean not null default false`, `updated_at timestamptz not null` |
| `authorships` | `paper_id uuid references papers on delete cascade`, `position int`, `author_name text not null`, `openalex_author_id text`, `orcid text check (orcid ~ '^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$')`, pk `(paper_id, position)`, index on `orcid` |

`20261203200100_resolver_private.sql`:

| Table | Schema | Columns |
| --- | --- | --- |
| `paper_texts` | `engine` | `paper_id uuid pk references public.papers on delete cascade`, `kind text check in ('arxiv_source','pdf','submission_manuscript')`, `blob_namespace text not null`, `blob_key text not null`, `sha256 text not null`, `stored_at timestamptz not null` |
| `subunit_author_matches` | `public` | `target_id uuid`, `openalex_author_id text`, `author_name text`, `matching_works int`, `evidence text[]`, pk `(target_id, openalex_author_id)` |
| `institution_candidates` | `public` | `job_id uuid`, `rank int`, `ror_id text`, `name text`, `country text`, `parent_ror_id text`, pk `(job_id, ror_id)` |

Grants (both migrations):

| Role | Privileges |
| --- | --- |
| `necro_resolver` | select, insert, update on all resolver tables; delete on `engine.paper_texts` |
| `necro_verifier` | select on `papers`, `engine.paper_texts` |
| `necro_code_pulse` | select on `papers`, `artifacts`; insert on `artifacts` (data URLs found in code, source `code`) |
| `necro_link_pulse`, `necro_reporter`, `necro_scheduler` | select on `papers`, `artifacts`, `target_papers`, `target_resolutions`; reporter also `authorships` |
| `authenticated` | select on the `public` tables (filtered by web-panel's RLS policies; R2.9) |
| `necro_repairer` | none on any resolver table; explicitly no privilege on `engine.paper_texts` (R10.4) |

`target_id` and `job_id` carry no foreign key: `targets` (web-panel) and `jobs` (scheduler-events) are created by later migrations. Those specs may add the keys.

Blob storage: paper texts go to a dedicated blob store named `paper_texts` from worker-foundation's multi-store support: its own root (filesystem) or bucket (S3-compatible) and its own credentials (worker-foundation's `NECRO_BLOB_PAPER_TEXTS_*` settings, built only when `NECRO_BLOB_STORES` lists `paper_texts`). Keys are `<paper_id>/<sha256>`; `blob_namespace` records the store name. The store is built only into `ResolverDeps.paper_text_store` and the verifier's dependencies; the repairer's dependency factory never receives it and its own store configuration points to a different root or bucket with different credentials (R10.5).

## Error handling

- External calls go through `core.http` (timeout, per-host rate limit, backoff with jitter on network errors, 429 and 5xx only, `core.http.Unavailable` instead of exceptions); the worker clients convert `core.http.Unavailable` into the resolver's `SourceUnavailable(service, reason)`, and Protocol sources return `SourceUnavailable` directly. A 4xx other than 429 is a definite answer and is not retried (R16.3, R16.4).
- `SourceUnavailable` becomes resolution result `source_unavailable` with the service name, never a not-found result (R2.6, R5.5, R7.4, R8.6, R16.6). A refresh during an outage changes nothing (R7.4).
- `NotFound` from every source becomes `paper_not_found`, `author_not_matched` or `institution_not_found`.
- Kaggle: a missing `KAGGLE_API_TOKEN` gives `kaggle_credentials_missing` after one call with no retry (R13.5). A CLI "403/404" output gives `not_accessible`. Subprocess timeouts give `SourceUnavailable("kaggle", "timeout")`.
- Malformed external payloads (missing fields, bad dates, unparsable PDFs) are logged at warning level and the field is treated as absent. They do not fail the stage.
- Secrets: the GitHub token (`GITHUB_TOKEN`) and the Kaggle token (`KAGGLE_API_TOKEN`) are `core.settings.Secret` values. They are passed only in an explicit `env` mapping to the git or Kaggle subprocess (GitHub token via `http.extraHeader` for `github.com` only; Kaggle as `KAGGLE_API_TOKEN`, which the pinned Kaggle CLI reads), never in argument lists, logs or stage details (R13.4, R13.7, R15.7).

## Testing strategy

- Unit tests per module in `services/worker/tests/test_resolver_<module>.py`; every docstring is `Covers resolver R<n>.`
- Property-based (Hypothesis): input normalization and notebook URL equivalence (R1); GitHub URL extraction idempotence (R8.4); identity merge and upsert counts (R3); `select_commit` (R15.9); `choose_publication_date` (R2.8); affiliation matching (R6.1).
- Fakes: `resolver/fakes.py` provides in-memory implementations of every `sources.py` Protocol, `ResolverStore`, `TargetReader`, `GitRunner` replacement for unit tests and `KaggleCli`. HTTP clients are tested with `httpx.MockTransport` through `core.http`. All recorded payloads are synthetic.
- Git integration tests create a temporary local repository with the `git` executable inside the test and use `file://` URLs. No network access.
- Postgres tests are marked `db` (run when `NECRO_TEST_DATABASE_URL` is set): migrations via `core.migrate`, unique constraints, role grants (repairer denied on `engine.paper_texts`, panel role can read `authorships`), `PostgresResolverStore` parity with the in-memory store.
- Boundary tests: the import graph of `necromancer_worker.resolver` contains no `openai`, `necromancer_worker.model`, `repair`, `verifier`, `code_pulse` or `link_pulse`. Captured logs from adapter tests contain no secret value.

## Decisions

1. **git CLI instead of the GitHub API for commits and snapshots.** Alternatives: GitHub REST commits API, a Python git library. Reason: works for any git host and for `file://` test repositories, needs no token and no new dependency. Blobless clones keep history queries cheap.
2. **Kaggle through the `kaggle` executable.** Alternative: call Kaggle's REST API directly. Reason: product.md fixes the Kaggle CLI. The adapter calls the executable named in settings (default `kaggle`, pinned by worker-foundation) through a `KaggleCli` Protocol, with the credential in the `KAGGLE_API_TOKEN` environment variable that this CLI reads.
3. **Resolution result `source_unavailable` instead of `could_not_check`.** O6 reserves `could_not_check` for link states. The stage maps `source_unavailable` to error class `network_external`.
4. **Reading web-panel's tables through `TargetReader`.** Alternative: query `public.targets` and `public.subunit_approvals` directly. Reason: those tables do not exist when the resolver plan runs (DC11). The Postgres reader is written in scheduler-events' wiring tasks; the resolver CLI works from an input string meanwhile.
5. **Paper text in `engine.paper_texts` and a separate blob namespace.** Alternative: a column on `papers`. Reason: `papers` is readable by the panel and other roles; the text carries target numbers and must be reachable only by the resolver and the verifier (R10.4, R10.5).
6. **No foreign keys to `targets` or `jobs`.** Reason: cross-spec migration order. Owners of those tables may add them later.
7. **`github_code_owner` threshold.** More than half of the login's repositories that have any OpenAlex work (setting `github_code_owner_share`, default 0.5, proposal), computed only from responses fetched in the job (R4.6).
8. **`pypdf` for PDF-only papers.** Alternative: skip step 4 for PDFs. Reason: many journal papers have no arXiv source; `pypdf` is pinned by worker-foundation and pure Python. Unparsable PDFs skip the step (R8.7).
9. **`SourceUnavailable` name.** The resolver's outage result is a separate type from `core.http.Unavailable`, so a module importing both never shadows one with the other; clients convert at the boundary.

Settings with defaults (`ResolverSettings`): `http_timeout_s` 30, rate limits Crossref 10/s, ROR 5/s, DataCite 10/s, GitHub 1/s, `cache_ttl_s` 86400, `subunit_evidence_count` 3, `institution_candidate_limit` 20, `github_code_owner_share` 0.5, `git_timeout_s` 300, `kaggle_executable` "kaggle", `max_download_bytes` 104857600.

## Requirement coverage

| Requirement | Components | Tests |
| --- | --- | --- |
| R1 | `inputs.py` | `test_resolver_inputs.py`, `test_resolver_inputs_notebooks.py` (Hypothesis) |
| R2 | `metadata.py`, `clients/crossref.py`, store authorships, migration grants | `test_resolver_metadata.py`, `test_resolver_client_crossref.py`, `test_resolver_migrations.py` |
| R3 | `store.py`, `pg_store.py`, `resolver_core.sql` | `test_resolver_store.py` (Hypothesis), `test_resolver_pg_store.py`, `test_resolver_migrations.py` |
| R4 | `person.py`, `clients/github.py` | `test_resolver_person.py`, `test_resolver_person_github.py`, `test_resolver_client_github.py` |
| R5 | `institution.py`, `clients/ror.py` | `test_resolver_institution.py`, `test_resolver_institution_search.py`, `test_resolver_client_ror.py` |
| R6 | `subunit.py`, `targets.py` | `test_resolver_subunit.py`, `test_resolver_subunit_approval.py` |
| R7 | `refresh.py` | `test_resolver_refresh.py` |
| R8 | `code_links.py`, `clients/datacite.py` | `test_resolver_code_links.py`, `test_resolver_github_urls.py` (Hypothesis), `test_resolver_client_datacite.py` |
| R9 | `data_links.py` | `test_resolver_data_links.py` |
| R10 | `paper_text.py`, `resolver_private.sql` | `test_resolver_paper_text.py`, `test_resolver_migrations.py` |
| R11 | `submission.py` | `test_resolver_submission.py`, `test_resolver_submission_cleanup.py` |
| R12 | `notebook.py` | `test_resolver_notebook.py` |
| R13 | `adapters/kaggle.py` | `test_resolver_adapter_kaggle.py` |
| R14 | `adapters/colab.py` | `test_resolver_adapter_colab.py` |
| R15 | `adapters/git.py`, `adapters/swh.py` | `test_resolver_adapter_git.py` (Hypothesis + local repo), `test_resolver_adapter_git_notebook.py`, `test_resolver_adapter_swh.py` |
| R16 | `sources.py`, `clients/*`, `config.py`, `stage.py` | client tests, `test_resolver_stage.py`, `test_resolver_boundaries.py` |
| R17 | `targets.py`, `stage.py` | `test_resolver_resolve_target.py`, `test_resolver_stage.py` |
