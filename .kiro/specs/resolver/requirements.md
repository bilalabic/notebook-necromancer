# Requirements Document: resolver

## Introduction

The resolver turns what a user wants to monitor (a paper, a person, an institution, a sub-unit or a single Kaggle, Colab or GitHub `.ipynb` notebook) into a list of papers, and each paper into its metadata, its authorships, its code, data and supplementary links and its stored text. It implements the `resolving` run stage, the target-level paper list refresh, and the `resolve_target` and `institution_search` jobs the panel enqueues (the panel never calls the resolver synchronously). It also provides the source adapters (git/GitHub, Software Heritage snapshot, Kaggle, Colab) that code-pulse calls to fetch a code snapshot or a notebook's data. It lives in `services/worker` (resolver stage, Kaggle and Colab adapters).

Not covered here: checking whether links are alive and recovering dead ones (link-pulse); choosing the revision to run, fetching it at run time, the static scan and data pre-download (code-pulse); handling `drive.mount` and other platform-bound lines (repair-loop recipes); the add-target screens, the sub-unit approval screen and `targets` itself (web-panel); queueing, schedules and stage records (scheduler-events); the Wayback, Software Heritage, Zenodo, arXiv and OpenAlex clients (necromancer-mcp; the resolver uses them). The Crossref, ROR, DataCite, GitHub and Kaggle clients live in `services/worker` under this spec. Repos that need GPUs and R, Stata or Julia notebooks are out of scope.

Tables: owns `papers`, `artifacts`, `target_papers` (which targets reach which paper), `paper_texts` (location of the stored paper text), `subunit_author_matches` (matched author list awaiting or holding approval), `authorships` (paper, author name, ORCID iD when OpenAlex has it; read by web-panel for sub-unit approval and for removal requests, O1) and `institution_candidates` (ROR search results read by the panel). Reads `targets` and `subunit_approvals` (web-panel) and `jobs` / `runs` (scheduler-events). Writes its stage result through scheduler-events' run state machine. Tests cite these requirements as `Covers resolver R<n>`; a single criterion is cited as `R<n>.<m>`.

## Glossary

- **Target input:** the string a user pastes or enters when adding a target.
- **Normalized identifier:** the canonical form of a DOI (lowercase, no `https://doi.org/` or `doi:` prefix), an arXiv ID (no version suffix, no `arXiv:` prefix), an ORCID iD (`0000-0000-0000-000X` form), a ROR ID (9-character form) or a GitHub login (lowercase).
- **Code link discovery order:** (1) GitHub URLs in the arXiv text, (2) DataCite relations (including Zenodo–GitHub releases), (3) Crossref records, (4) the paper's own "code availability" section.
- **Resolution result:** the outcome the resolver records for a target or paper: `resolved`, `paper_not_found`, `author_not_matched`, `institution_not_found`, `unsupported_input`, `awaiting_approval`, `code_link_not_found`, `not_accessible`, `source_unavailable` (an external source was down after retries; `could_not_check` is reserved for link states, O6).

## Requirements

### R1: Recognize and normalize target inputs

**User Story:** As a researcher, I want to paste a DOI, an arXiv link, an ORCID iD, a GitHub profile, a ROR ID or a notebook URL, so that I can start monitoring without saying what kind of input it is.

#### Acceptance Criteria

1. WHEN the input is a DOI, with or without a `doi:` prefix or a `doi.org` URL, THEN the system SHALL classify it as a paper input and return its normalized DOI.
2. WHEN the input is an arXiv ID (new or old style, with or without a version suffix) or an `arxiv.org/abs/` or `arxiv.org/pdf/` URL THEN the system SHALL classify it as a paper input and return its normalized arXiv ID.
3. WHEN the input is an ORCID iD or an `orcid.org` URL whose checksum digit is valid THEN the system SHALL classify it as a person input and return the normalized ORCID iD.
4. IF an ORCID iD fails the ISO 7064 11,2 checksum THEN the system SHALL return the validation error `invalid_orcid` and create nothing.
5. WHEN the input is a `github.com/<login>` profile URL THEN the system SHALL classify it as a person input and return the normalized GitHub login.
6. WHEN the input is a ROR ID or a `ror.org` URL THEN the system SHALL classify it as an institution input and return the normalized ROR ID.
7. WHEN the input is a `kaggle.com/code/<owner>/<slug>` URL, a `colab.research.google.com` notebook URL that does not point to GitHub (a Drive-hosted notebook), or a `github.com/<owner>/<repo>/blob/<ref>/<path>.ipynb` or `raw.githubusercontent.com/<owner>/<repo>/<ref>/<path>.ipynb` URL THEN the system SHALL classify it as a notebook input with source `kaggle`, `colab` or `github`; a `colab.research.google.com/github/...` URL is source `github` per criterion 9; for `github` the system SHALL return the normalized repo URL, the ref and the path separately.
8. IF the input matches none of the forms above THEN the system SHALL return the validation error `unsupported_input` and create nothing.
9. WHEN the input is an `nbviewer.org/github/<owner>/<repo>/blob/<ref>/<path>.ipynb` URL or a `colab.research.google.com/github/<owner>/<repo>/blob/<ref>/<path>.ipynb` URL THEN the system SHALL classify it as a notebook input with source `github` and return the same normalized repo URL, ref and path as the equivalent `github.com` blob URL.
10. WHEN the input is a Colab URL that does not point to GitHub (a Drive-hosted notebook) THEN the system SHALL classify it as a notebook input with source `colab`.

**Test:** property-based (Hypothesis) - generated identifiers (including GitHub `.ipynb` blob, raw, nbviewer and Colab-GitHub URLs) in every accepted spelling normalize to one canonical form, the four GitHub notebook spellings of one file give identical (repo, ref, path), Drive-hosted Colab URLs give source `colab`, normalization is idempotent, and invalid ORCID checksums are always rejected.

### R2: Fetch paper metadata from OpenAlex and Crossref

**User Story:** As a researcher, I want each paper's DOI, arXiv ID, title and publication date filled in automatically, so that the engine can rebuild the environment as of the publication date.

#### Acceptance Criteria

1. WHEN a paper input is resolved THEN the system SHALL look the paper up in OpenAlex by DOI or arXiv ID and store DOI, arXiv ID, title, publication date and OpenAlex work ID in `papers`.
2. IF OpenAlex has no publication date or no title for a paper with a DOI THEN the system SHALL take the missing field from the Crossref record for that DOI.
3. WHEN a paper has an arXiv ID THEN the system SHALL also store the date of its first arXiv version.
4. WHEN a source gives only a year or a year and month as the publication date THEN the system SHALL store the date together with its precision (`year`, `month` or `day`).
5. IF neither OpenAlex nor Crossref (nor arXiv, for an arXiv ID) knows the identifier THEN the system SHALL record the resolution result `paper_not_found` and create no `papers` row.
6. IF OpenAlex or Crossref is unavailable after retries THEN the system SHALL record the resolution result `source_unavailable` naming the unavailable service, and SHALL NOT record `paper_not_found`.
7. WHEN a paper's OpenAlex record is read THEN the system SHALL store one `authorships` row per author of the paper with the paper ID, the author name, the author position, the OpenAlex author ID and the ORCID iD when OpenAlex has one, and SHALL keep one row per paper and author on repeated resolution.
8. WHEN a paper's dates are stored THEN the system SHALL set `publication_date` to the journal publication date (OpenAlex, Crossref fallback) when one is known, else to the first arXiv version date, and SHALL store `publication_date_source` as `journal` or `preprint` accordingly.
9. THE system SHALL store ORCID iDs in `authorships` in normalized form (R1.3) and grant web-panel's database role read access to `authorships`, so that a removal request (web-panel, O1) can be matched against the paper's authors by exact ORCID iD.

**Test:** integration - with recorded OpenAlex, Crossref and arXiv responses, the stored `papers` row has the expected fields and precision and the `authorships` rows match the recorded authors (ORCID normalized, empty where OpenAlex has none); a paper with a journal date gets source `journal`, an arXiv-only paper gets its first-version date with source `preprint`; a faked outage yields `source_unavailable`, never `paper_not_found`; migration/RLS test - the panel role can select `authorships`.

### R3: One paper row per paper

**User Story:** As a lab team member, I want a paper that is reached both through my ORCID and through my institution to appear once, so that it is checked once and its history is not split.

#### Acceptance Criteria

1. WHEN a resolved paper shares its normalized DOI, normalized arXiv ID or OpenAlex work ID with an existing `papers` row THEN the system SHALL reuse that row and create no new one.
2. WHEN a target reaches a paper THEN the system SHALL record the pair in `target_papers`, once per pair.
3. WHEN a resolved paper adds an identifier the existing row lacks (for example a DOI to an arXiv-only row) THEN the system SHALL add the identifier to the existing row.
4. THE system SHALL enforce uniqueness of the normalized DOI, the normalized arXiv ID and the OpenAlex work ID in `papers` with database constraints.
5. WHEN the resolving stage runs again for the same paper (a resumed or repeated run) THEN the system SHALL leave the number of `papers`, `artifacts` and `target_papers` rows unchanged if the source responses are unchanged.

**Test:** property-based (Hypothesis) - any sequence of resolutions over overlapping targets and identifiers yields exactly one `papers` row per distinct paper and one `target_papers` row per pair; migration test for the unique constraints.

### R4: Person targets

**User Story:** As a researcher, I want to add my ORCID iD or GitHub profile once, so that all of my papers are monitored without adding them one by one.

#### Acceptance Criteria

1. WHEN a person target has an ORCID iD THEN the system SHALL find the OpenAlex author record carrying that ORCID iD and store its OpenAlex author ID on the target's resolution record.
2. WHEN a person target is matched to an OpenAlex author THEN the system SHALL list every work of that author from OpenAlex, reading all result pages, and resolve each work as a paper per R2 and R3.
3. WHEN a person target has a GitHub login THEN the system SHALL read the GitHub profile; IF the profile publicly lists an ORCID iD THEN the system SHALL resolve the target by that ORCID iD per criterion 1, ELSE IF exactly one OpenAlex author has works whose `code` artifacts are repositories owned by that login (searched set per criterion 6) THEN the system SHALL match that author, and in both cases SHALL record which rule (`github_orcid` or `github_code_owner`) produced the match.
4. IF no OpenAlex author, or more than one, matches a person target THEN the system SHALL record the resolution result `author_not_matched` and add no papers to the target.
5. WHEN a signed-in user has a linked ORCID iD and the panel creates a person target from it THEN the system SHALL resolve that target exactly as in criterion 1.
6. WHEN the `github_code_owner` rule runs THEN the system SHALL build the searched set only from external responses fetched in this job, never from stored `artifacts`: the login's public non-fork repositories listed by the GitHub API, and for each repository the OpenAlex works whose metadata or referenced URLs contain its normalized URL; the candidate authors are the OpenAlex author IDs on those works, and the rule SHALL match only when exactly one candidate author appears on works of more than half of the repositories that have any work (default, proposal), else `author_not_matched`.

**Test:** integration - with recorded OpenAlex and GitHub responses, an ORCID target yields the author's full multi-page work list; a GitHub profile listing an ORCID iD matches by `github_orcid`; a profile without one matches by `github_code_owner` only when exactly one author qualifies, and the same recorded responses give the same result whether the database is empty or pre-filled with unrelated artifacts; zero or two candidate authors yield `author_not_matched` and no papers.

### R5: Institution targets and their sub-units

**User Story:** As a university repository librarian, I want to add my university by its ROR ID and pick only one faculty or department, so that I monitor exactly the part of the institution I am responsible for.

#### Acceptance Criteria

1. WHEN an institution target has a ROR ID THEN the system SHALL find the OpenAlex institution with that ROR ID and list every work affiliated with it from OpenAlex, reading all result pages.
2. IF no OpenAlex institution carries the ROR ID THEN the system SHALL record the resolution result `institution_not_found` and add no papers.
3. WHEN an `institution_search` job carries a ROR ID THEN the system SHALL write the ROR record's child organizations (faculties, departments, labs) with their ROR IDs, names and parent ROR ID to `institution_candidates`, linked to the job ID.
4. WHEN a sub-unit target has its own ROR ID THEN the system SHALL resolve it as an institution target per criterion 1 using the sub-unit's ROR ID.
5. WHEN a ROR ID lookup fails because ROR is unavailable after retries THEN the system SHALL record `source_unavailable` naming ROR.
6. WHEN an `institution_search` job carries a name query THEN the system SHALL query the ROR name search and write each returned organization (ROR ID, name, country, parent ROR ID if any) to `institution_candidates`, linked to the job ID, up to a configurable count (default 20, proposal).
7. WHEN an `institution_search` job finishes THEN the system SHALL set the job's result to `found` (at least one candidate), `no_match` (ROR returned none) or `source_unavailable` (ROR unavailable after retries).

**Test:** integration - with recorded ROR and OpenAlex responses, a ROR ID yields its works; an `institution_search` job by ROR ID writes the child list and one by name writes the ranked candidates to `institution_candidates` with result `found`; an empty ROR answer gives `no_match` and an outage `source_unavailable`; a child ROR ID yields only the child's works.

### R6: Sub-units without their own ROR record

**User Story:** As a lab team member, I want to monitor a department that has no ROR record of its own, so that the department's papers are covered even though registries do not list it.

#### Acceptance Criteria

1. WHEN a sub-unit target has a name but no ROR ID THEN the system SHALL scan the raw affiliation strings of the parent institution's works for the sub-unit name, using case-insensitive matching after Unicode normalization and whitespace collapsing.
2. WHEN the scan finishes THEN the system SHALL store in `subunit_author_matches` each matching author's OpenAlex author ID, name, number of matching works and up to 3 (default, proposal) matching affiliation strings as evidence.
3. WHEN the matched author list is stored THEN the system SHALL set the target's resolution result to `awaiting_approval` and add no papers to the target (scheduler-events enqueues no checks for it).
4. WHEN a `resolve_target` job runs for a sub-unit target that has an approval in web-panel's `subunit_approvals` table THEN the system SHALL read the approved author IDs from it, monitor the union of those authors' works as for a person target per R4.2, set the target's resolution result to `resolved` and clear `awaiting_approval`.
5. WHEN an approved sub-unit target is refreshed THEN the system SHALL use the approved author list and SHALL NOT add authors to it without a new approval.

**Test:** integration - with synthetic affiliation strings in recorded OpenAlex responses, the matched list and evidence are stored, no papers are added before approval, and after a `subunit_approvals` row and a `resolve_target` job exactly the approved authors' works are added and the result is `resolved`.

### R7: Refresh the paper list on each check

**User Story:** As a lab team member, I want papers published after I added my lab to be picked up automatically, so that new work is monitored too.

#### Acceptance Criteria

1. WHEN a person, institution or approved sub-unit target is checked THEN the system SHALL list its works again and add every paper not yet linked to the target.
2. WHEN a refresh no longer returns a paper that is linked to the target THEN the system SHALL keep the `papers` row, its `target_papers` link and its history.
3. WHEN a refresh adds papers THEN the system SHALL record the number of added papers and their IDs on the target's resolution record.
4. IF the bibliographic source is unavailable during a refresh THEN the system SHALL keep the target's existing paper list unchanged and record `source_unavailable` naming the service.

**Test:** integration - a second recorded OpenAlex response with one extra and one missing work adds one paper and removes none; a faked outage leaves the list unchanged.

### R8: Find the code link of a paper

**User Story:** As a researcher replicating a paper, I want the engine to find the paper's code even when the paper does not link it from its landing page, so that a paper that "has code" is actually checked.

#### Acceptance Criteria

1. WHEN code links are searched for a paper THEN the system SHALL try the sources in the code link discovery order and stop at the first source that yields at least one code URL.
2. WHEN a source yields code URLs THEN the system SHALL store each as an `artifacts` row of kind `code` with its source (`github` or `zenodo`) and the discovery step that found it (`arxiv_text`, `datacite`, `crossref`, `code_availability_section`).
3. WHEN a DataCite relation points to a Zenodo software record created from a GitHub release THEN the system SHALL store both the Zenodo record and the GitHub repository it names as code artifacts.
4. WHEN a GitHub URL is stored THEN the system SHALL normalize it to `https://github.com/<owner>/<repo>` (lowercased owner and repo, no `.git` suffix) and keep any path inside the repo as a separate field.
5. IF no source yields a code URL THEN the system SHALL record the resolution result `code_link_not_found` for the paper.
6. IF a source in the order is unavailable after retries and no later source yields a code URL THEN the system SHALL record `source_unavailable` naming the unavailable source instead of `code_link_not_found`.
7. WHEN the stored paper text is a PDF (no arXiv source) THEN the system SHALL extract its text with `pypdf` and use it for discovery step 4 (code availability section) and for R9.3; IF the PDF cannot be parsed THEN the system SHALL skip those steps and continue.

**Test:** property-based (Hypothesis) - GitHub URL extraction and normalization from generated text is idempotent and never yields a non-repo URL; integration - recorded responses for each step exercise the order and the not-found and outage results; a synthetic PDF with a code availability section yields its GitHub URL at step 4, and a corrupt PDF skips step 4 without failing.

### R9: Find data and supplementary links

**User Story:** As a university repository librarian, I want every data and supplementary link of a paper listed, so that the link pulse can check them all.

#### Acceptance Criteria

1. WHEN a paper is resolved THEN the system SHALL store as `artifacts` of kind `data` every dataset relation in its DataCite and Crossref metadata.
2. WHEN a paper is resolved THEN the system SHALL store as `artifacts` of kind `supplementary` every supplementary-material link in its Crossref and OpenAlex metadata.
3. WHEN the stored paper text has a "data availability" section THEN the system SHALL store each URL and DOI in it as an `artifacts` row of kind `data` with discovery step `data_availability_section`.
4. WHEN an artifact URL points to Zenodo, Kaggle or Colab THEN the system SHALL set its source to `zenodo`, `kaggle` or `colab`; otherwise it SHALL set the source to `github` for GitHub URLs and `other` for all other hosts.
5. THE system SHALL store at most one `artifacts` row per paper, kind and normalized URL.

**Test:** integration - recorded DataCite, Crossref and OpenAlex responses and a synthetic paper text produce the expected artifact rows with no duplicates.

### R10: Store the paper text for the verifier only

**User Story:** As a journal editor, I want the claims checked against the paper's own text while the repairer stays blind to it, so that a "replicated" label cannot come from the repairer copying numbers.

#### Acceptance Criteria

1. WHEN a paper has an arXiv ID THEN the system SHALL download the arXiv source and store it in object storage, recording its location, kind `arxiv_source` and checksum in `paper_texts`.
2. IF the arXiv source is not available but an open-access PDF location is known from OpenAlex THEN the system SHALL download and store that PDF with kind `pdf`.
3. IF no arXiv source and no open-access PDF exists THEN the system SHALL record the paper text status `unavailable` for the paper.
4. THE system SHALL grant read access on `paper_texts` to the verifier's and the resolver's database roles only, and the repairer's role SHALL have no privileges on it.
5. THE system SHALL store paper texts in a dedicated blob store (its own root or bucket and its own credentials) that is injected only into the resolver's and the verifier's dependencies, so that the repairer's storage configuration cannot read it.

**Test:** migration/RLS test - the repairer role gets a permission error on `paper_texts`; unit - the repairer's blob store configuration resolves to a different root or bucket and credentials than the paper-text store, and a read of a stored paper-text key through the repairer's store fails; integration - recorded arXiv and OpenAlex responses produce the expected kind or `unavailable`.

### R11: Journal submissions

**User Story:** As a journal editor, I want a new submission resolved from the submission itself, so that an unpublished manuscript without a DOI can still be checked.

#### Acceptance Criteria

1. WHEN the resolving stage runs for a `confidential` job created by submission intake THEN the system SHALL create the `papers` row from the submission payload (submission ID, title, submission date) without querying OpenAlex or Crossref.
2. WHEN a submission paper is created THEN the system SHALL use the submission date as its publication date with precision `day`.
3. WHEN the submission payload carries code or data links or attached code files THEN the system SHALL store each as an `artifacts` row with discovery step `submission`.
4. WHEN the submission payload carries the manuscript file THEN the system SHALL store it as the paper text per R10.4 and R10.5 with kind `submission_manuscript`.
5. WHEN the `confidential_cleanup` job (scheduler-events R20.6, enqueued once the report JSON is stored and PDF rendering and `recipe_learning` are terminal) runs for a confidential run THEN the system SHALL delete the stored manuscript and its `paper_texts` location, and SHALL NOT delete them earlier (code deletion is owned by code-pulse).
6. THE system SHALL mark every `papers` row created from a submission as `confidential`.

**Test:** integration - a synthetic submission payload yields a confidential paper with the expected artifacts and no external lookup; the manuscript still exists before the run's `confidential_cleanup` job runs and is gone after it.

### R12: Notebook targets (Kaggle, Colab and GitHub `.ipynb`)

**User Story:** As an ML engineer, I want to paste a Kaggle, Colab or GitHub notebook link, so that a notebook that is not tied to a paper record can be monitored too.

#### Acceptance Criteria

1. WHEN a notebook input is resolved THEN the system SHALL create one `papers` row for it with DOI and arXiv ID empty, the notebook title from its metadata and the notebook URL as its identifier.
2. WHEN a notebook input is resolved THEN the system SHALL use the date of the fetched notebook version as the publication date.
3. WHEN a notebook input is resolved THEN the system SHALL store the notebook as an `artifacts` row of kind `notebook` with source `kaggle`, `colab` or `github`.
4. WHEN a Kaggle notebook lists data sources in its metadata THEN the system SHALL store each data source as an `artifacts` row of kind `data` with source `kaggle`.
5. WHEN a GitHub `.ipynb` notebook input is resolved THEN the system SHALL store an `artifacts` row of kind `notebook` with source `github`, the normalized repo URL and the notebook path, plus an `artifacts` row of kind `code` for the repo, and SHALL use the commit date of the newest commit touching that path (R15.8) as the publication date.
6. WHEN a Kaggle notebook or a Drive-hosted Colab notebook is resolved THEN the system SHALL record `revision_source = current` on its `notebook` artifact, since these hosts keep no fetchable history; for a GitHub notebook it SHALL leave `revision_source` empty (code-pulse owns the value set `publication_date` | `earliest_commit` | `current` and records the selected git revision in its own `engine.code_runs`, never on `artifacts`).
7. WHEN a notebook-only paper's dates are stored THEN the system SHALL set `publication_date_source` to `notebook_commit` for a GitHub notebook (the date of the newest commit touching the path) and to `notebook_version` for a Kaggle or Drive-hosted Colab notebook (the date of the fetched version).

**Test:** integration - recorded Kaggle CLI output, a recorded Colab download and a local bare git repository produce the expected paper and artifact rows, publication dates, `revision_source = current` for Kaggle and Drive Colab and empty for GitHub, and `publication_date_source` `notebook_commit` (GitHub) or `notebook_version` (Kaggle, Drive Colab).

### R13: Kaggle adapter

**User Story:** As an ML engineer, I want Kaggle notebooks and their data pulled the way Kaggle provides them, so that they can be run outside Kaggle.

#### Acceptance Criteria

1. WHEN code-pulse asks for a Kaggle notebook THEN the adapter SHALL pull it with the Kaggle CLI together with its kernel metadata and return the `.ipynb` file and the metadata's list of data sources.
2. WHEN code-pulse asks for a Kaggle data source THEN the adapter SHALL download it with the Kaggle CLI into the directory code-pulse names.
3. THE adapter SHALL read Kaggle credentials only from environment variables listed in `.env.example`.
4. THE adapter SHALL NOT write Kaggle credentials to any log, stage record, report or file, and SHALL NOT pass them to the sandbox.
5. IF Kaggle credentials are missing THEN the adapter SHALL return `kaggle_credentials_missing` without retrying.
6. IF the notebook or data source does not exist or is not accessible to the credentials THEN the adapter SHALL return `not_accessible` naming the item.
7. THE adapter SHALL read the Kaggle credential only from the environment variable `KAGGLE_API_TOKEN` and pass it to the Kaggle CLI only through the subprocess environment.

**Test:** unit - with a faked Kaggle CLI, the adapter returns the expected files, a captured log, the CLI argument list and the stage record contain no credential value, the token reaches the CLI only as `KAGGLE_API_TOKEN` in its environment, and a missing `KAGGLE_API_TOKEN` returns `kaggle_credentials_missing` after exactly one call.

### R14: Colab adapter

**User Story:** As a researcher, I want a Colab notebook downloaded as a plain notebook file, so that it can run in the sandbox.

#### Acceptance Criteria

1. WHEN code-pulse asks for a Colab notebook stored on Google Drive THEN the adapter SHALL download it as an `.ipynb` file.
2. IF the Colab adapter is asked for a URL that points to GitHub (`colab.research.google.com/github/...`) THEN it SHALL return `not_supported` without any request; such notebooks are source `github` (R1.9) and are always served by the git/GitHub adapter.
3. IF the downloaded file is not a valid nbformat 4 notebook THEN the adapter SHALL return `invalid_notebook`.
4. IF the notebook is private or deleted THEN the adapter SHALL return `not_accessible`.
5. THE adapter SHALL return the notebook content unchanged, leaving `drive.mount` and other platform-bound lines to repair-loop recipes.
6. WHEN a Colab URL points to GitHub THEN the system SHALL fetch it through the git/GitHub adapter (R15.8) at the commit code-pulse selects, never through the Colab adapter.

**Test:** unit - recorded Drive responses yield byte-identical notebooks; an HTML login page yields `invalid_notebook` or `not_accessible`; a Colab-GitHub URL given to the Colab adapter returns `not_supported` with no request, and the resolver routes it to the git adapter.

### R15: git/GitHub and Software Heritage snapshot adapters

**User Story:** As an operator, I want one place that fetches a code snapshot from GitHub or from Software Heritage, so that code-pulse can run code even after a repository vanished.

#### Acceptance Criteria

1. WHEN code-pulse asks for a repository's default branch head THEN the git/GitHub adapter SHALL return the commit ID of that head.
2. WHEN code-pulse asks for the last commit before a given date THEN the git/GitHub adapter SHALL return the ID of the newest commit on the default branch with a commit date before that date, or `not_found` if none exists.
3. WHEN code-pulse asks for a snapshot at a commit ID THEN the git/GitHub adapter SHALL write the repository files at that commit into the directory code-pulse names and return the commit ID.
4. WHEN code-pulse asks for a Software Heritage snapshot of an origin URL THEN the Software Heritage adapter SHALL download the directory of the requested snapshot through necromancer-mcp and return its SWHID.
5. IF the repository or origin does not exist THEN the adapter SHALL return `not_found`; IF the service is unavailable after retries THEN it SHALL return `unavailable`.
6. THE adapters SHALL only read: they SHALL NOT push, open pull requests, create forks or write to any repository.
7. WHERE a GitHub token is configured the adapter SHALL send it only to the GitHub API, and SHALL NOT log it or pass it to the sandbox.
8. WHEN code-pulse or the resolver asks for a notebook at a repo, ref and path THEN the git/GitHub adapter SHALL return the file at that path from the snapshot of criterion 3 and the ID and date of the newest commit on the ref touching that path, or `not_found` if the path does not exist at the ref.
9. WHEN code-pulse asks for the commit for a publication date THEN the git/GitHub adapter SHALL return the newest commit on the default branch with a commit date on or before the end of that date (UTC), with reason `on_or_before_publication`; IF no such commit exists THEN it SHALL return the earliest commit on the default branch with reason `no_commit_before_publication`.
10. WHEN the repository has no commits THEN the adapter of criterion 9 SHALL return `not_found`.

**Test:** integration - a local bare git repository and recorded GitHub and Software Heritage responses yield the expected commit IDs, files, per-path commit dates and SWHID; a missing path yields `not_found`; a commit on the publication day itself is selected; a repo whose first commit is after the date yields its earliest commit with reason `no_commit_before_publication`; an empty repo yields `not_found`; property-based (Hypothesis) - for generated commit histories and dates the selected commit is the newest one on or before the date, else the earliest; unit - the adapter module exposes no write operation and logs contain no token.

### R16: External call rules for resolver clients

**User Story:** As an operator, I want every registry call bounded and polite, so that one slow or down service neither stalls the queue nor turns into a false "not found".

#### Acceptance Criteria

1. THE system SHALL apply a configurable timeout (default 30 s, proposal) to every Crossref, ROR, DataCite, GitHub, Kaggle and Colab call.
2. THE system SHALL apply a configurable per-service rate limit to those calls (defaults, proposal: Crossref 10/s, ROR 5/s, DataCite 10/s, GitHub 1/s).
3. WHEN a call fails with a network error, a timeout, HTTP 429 or HTTP 5xx THEN the system SHALL retry it with exponential backoff (default, proposal: 1 s base, factor 2, at most 5 attempts).
4. IF a call fails with HTTP 4xx other than 429 THEN the system SHALL NOT retry it.
5. THE system SHALL cache Crossref, ROR and DataCite responses for a configurable time (default 24 h, proposal) and SHALL NOT cache failed calls.
6. WHEN retries are exhausted THEN the system SHALL record the result as `source_unavailable` with the service name, never as a not-found result.
7. THE system SHALL treat text from arXiv sources, PDFs and repositories as data only: URL extraction SHALL be the only processing applied to it and no LLM SHALL be called by the resolver.

**Test:** unit - with a faked clock and stubbed responses, retry counts, waits, cache hits and the `source_unavailable` mapping match the configuration; an import test shows the resolver does not import the model adapter.

### R17: Resolve newly added targets as jobs

**User Story:** As a researcher, I want a target I just added to get its paper list in the background, so that the panel stays responsive and the result shows up when it is ready.

#### Acceptance Criteria

1. WHEN a `resolve_target` job runs THEN the system SHALL resolve the target by its kind (paper per R2, person per R4, institution or sub-unit per R5 and R6, notebook per R12), write the reached papers to `target_papers`, and store the resolution result and the number of papers on the target's resolution record.
2. WHEN a `resolve_target` job ends with result `resolved` THEN the system SHALL record the job as done so that scheduler-events can enqueue the target's first checks.
3. WHEN a `resolve_target` job ends with `awaiting_approval`, `paper_not_found`, `author_not_matched`, `institution_not_found` or `unsupported_input` THEN the system SHALL store that result on the target's resolution record and add no papers.
4. IF a `resolve_target` job ends with `source_unavailable` THEN the system SHALL report the failure to scheduler-events as error class `network_external` so the job is retried with backoff.
5. WHEN the same `resolve_target` job runs again for an unchanged target and unchanged source responses THEN the system SHALL leave `papers`, `target_papers`, `authorships` and `artifacts` row counts unchanged.

**Test:** integration - with recorded responses, `resolve_target` jobs for each target kind write the expected resolution result and paper links; an outage is reported as `network_external`; a second run changes no row counts.

## Open questions

1. Cost: should an institution target cap how many works it monitors (large universities list tens of thousands)? - Default applied: no cap in the resolver (R5.1 reads all pages); pulse cost is bounded by scheduler-events' daily run limit (R17) and priorities.
2. Wording: a notebook-only target has no publication; its reference date is the notebook's newest commit (GitHub) or the fetched version's date (Kaggle, Drive Colab), shown with the source label. - Default applied: `publication_date_source` `notebook_commit` or `notebook_version` (R12.7), never `preprint` or `journal`.
