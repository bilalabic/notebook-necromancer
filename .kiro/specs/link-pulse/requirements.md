# Requirements Document: link-pulse

## Introduction

The link pulse checks every code, data, supplementary and notebook link of a paper, classifies each as `alive`, `dead`, `recovered` or `could_not_check`, and for dead links searches the archives for the original: the Wayback Machine, Zenodo and figshare for data and supplementary links (plus Software Heritage for data files that lived in a code host), Software Heritage for vanished code repositories. It implements the `link_check` run stage of `link_pulse` and `code_pulse` runs and exposes the same check-and-recover logic as a worker library function that code-pulse reuses for data URLs it finds in code. It is pure deterministic code: no LLM is called anywhere in the link pulse. It lives in `services/worker` (link pulse stage).

Not covered here: finding the links (resolver); the weekly default schedule and queueing (scheduler-events); report layout, the diff between reports and notifications (reports); the finding card schema (reports; link-pulse writes cards in it); the Wayback, Zenodo and Software Heritage clients (necromancer-mcp; the figshare client lives in `services/worker` under this spec); downloading data for a run (code-pulse); deciding the run's final outcome (scheduler-events). Per D1 and D26, an artifact counts as lost only when its link is `dead` and every applicable source answered `not_found`, or it has no archive source (R6.6); `dead` with recovery `could_not_check` is a `network_external` condition, never `data_missing`.

Tables: owns `link_checks` (one row per link per check; deleted for confidential runs after the report, R13). Reads `artifacts` and `papers` (resolver) and `runs` (scheduler-events). Writes `findings` cards. Tests cite these requirements as `Covers link-pulse R<n>`; a single criterion is cited as `R<n>.<m>`.

## Glossary

- **Check:** one evaluation of one artifact URL inside one run.
- **Recovery search:** the archive lookups made for a link whose original address is `dead`.
- **Recovery status:** `found`, `not_found` or `could_not_check` per searched source; overall `found`, `not_found`, `could_not_check` or `no_archive_source` (R6.5); recorded on every `dead` or `recovered` link.
- **Applicable recovery sources:** the archives searched for a link, fixed per link kind and source (R6.7).
- **Reference state:** the state of an artifact's most recent earlier check that is not `could_not_check` (R8.2).
- **Reason:** a short machine code stored with every state, e.g. `http_404`, `http_410`, `dns_nxdomain`, `timeout`, `http_429`, `http_5xx`, `redirect_limit`, `tls_error`, `connection_error`.

## Requirements

### R1: Check every link of a paper

**User Story:** As a university repository librarian, I want every data, code and supplementary link of a paper checked on each pulse, so that no rotting link goes unnoticed.

#### Acceptance Criteria

1. WHEN the `link_check` stage runs for a paper THEN the system SHALL check every `artifacts` row of the paper with kind `code`, `data`, `supplementary` or `notebook`.
2. WHEN an artifact is checked THEN the system SHALL write exactly one `link_checks` row for that artifact and run, holding the URL, the state, the reason, the HTTP status of every hop, the final URL, the check time and the duration.
3. WHEN two artifacts of the same paper share a normalized URL THEN the system SHALL send the requests for that URL once per run and write the same result to both rows.
4. WHEN the stage finishes THEN the system SHALL record on the stage record the number of links in each state.
5. WHEN a resumed `link_check` stage runs THEN the system SHALL check only the artifacts that have no `link_checks` row for that run.
6. THE system SHALL NOT set the run's final outcome; it SHALL only write link states and findings.

**Test:** integration - with stubbed HTTP responses for a synthetic paper with 5 artifacts, 5 `link_checks` rows are written with the stage counts; a resumed stage writes only the missing rows.

### R2: Classify HTTP results

**User Story:** As a journal editor, I want "link dead" and "could not be checked" kept apart, so that a temporary outage is never reported as lost data.

#### Acceptance Criteria

1. WHEN a request ends in HTTP 2xx after at most a configurable number of redirects (default 10, proposal) THEN the system SHALL set the state `alive`.
2. WHEN a request ends in HTTP 404 or 410, or the host name does not exist (DNS NXDOMAIN), THEN the system SHALL set the state `dead` with the matching reason.
3. WHEN a request times out, ends in HTTP 429 or 5xx, hits a TLS or connection error, or exceeds the redirect limit THEN the system SHALL set the state `could_not_check` with the matching reason.
4. WHEN a request ends in HTTP 401 or 403 THEN the system SHALL set the state `could_not_check` with reason `access_denied`.
5. WHEN a HEAD request returns HTTP 405 or 501 THEN the system SHALL repeat the check with a GET request and classify the GET result.
6. WHEN a link is a GitHub repository URL THEN the system SHALL classify it from the GitHub API repository lookup: found (including archived repositories) is `alive`, HTTP 404 is `dead`.
7. WHEN a link is a DOI THEN the system SHALL classify the DOI resolution at `doi.org` by criteria 1-4, with an unregistered DOI (HTTP 404) as `dead`.
8. THE system SHALL NOT set the state `dead` for any reason other than those in criteria 2, 6 and 7.

**Test:** property-based (Hypothesis) - for generated response chains (status codes, redirects, errors), the classifier returns `dead` only for the listed reasons and `could_not_check` for every transient failure.

### R3: Retry inside a check

**User Story:** As an operator, I want transient network failures retried before a link is labeled, so that one dropped packet does not show up in a report.

#### Acceptance Criteria

1. WHEN a request fails with a timeout, a connection error, HTTP 429 or HTTP 5xx THEN the system SHALL retry it with exponential backoff (default, proposal: 2 s base, factor 2, at most 3 attempts).
2. WHEN an HTTP 429 response carries a `Retry-After` header of at most a configurable limit (default 60 s, proposal) THEN the system SHALL wait that long before the next attempt.
3. IF all attempts fail THEN the system SHALL set the state from the last attempt's result per R2.3.
4. THE system SHALL NOT retry a request that ended in HTTP 2xx, 401, 403, 404 or 410 or in DNS NXDOMAIN.

**Test:** unit - with a faked clock and a stubbed sequence of 503, 503, 200 the link is `alive` after 3 attempts; with 404 exactly one request is sent.

### R4: Recover dead data and supplementary links

**User Story:** As a researcher, I want a dead dataset link replaced by an archived copy of the same file when one exists, so that the paper can still be run without anyone inventing data.

#### Acceptance Criteria

1. WHEN a `data` or `supplementary` link is `dead` THEN the system SHALL search, in this order, the Wayback Machine, Zenodo, figshare and, only for a URL that points into a code host (`github.com`, `raw.githubusercontent.com`, `gitlab.com`, `bitbucket.org`), Software Heritage, and stop at the first source that yields a match.
2. WHEN the Wayback Machine has a snapshot of the exact original URL that was archived with HTTP 2xx THEN the system SHALL count it as a match and choose the snapshot closest to the paper's publication date.
3. WHEN a Zenodo or figshare record lists the original URL among its related identifiers, OR lists the paper's DOI or arXiv ID among its related identifiers AND contains a file whose name or checksum equals the original artifact's file name or known checksum, THEN the system SHALL count the record as a match; otherwise the record SHALL NOT be a match, so that a different dataset of the same paper is never accepted.
4. THE system SHALL NOT count a record as a match on title, keyword or content similarity alone.
5. WHEN a match is found THEN the system SHALL set the state `recovered` and store the new address, the source (`wayback`, `zenodo`, `figshare` or `software_heritage`), the snapshot time, record ID or SWHID and the matching evidence on the `link_checks` row.
6. WHEN a data link is `recovered` THEN the system SHALL keep the original URL on the artifact and record the new address only in `link_checks`.
7. WHEN a Zenodo or figshare record is a candidate (it carries the paper's DOI or arXiv ID) but fails criterion 3 THEN the system SHALL store the record ID and its file list as rejected-candidate evidence on the `link_checks` row and set that source's recovery status to `not_found`.
8. WHEN a dead data URL points into a code host THEN the system SHALL look up the repository origin in Software Heritage and count it as a match only when the file at the URL's path exists in an archived snapshot of that origin, storing the content SWHID as the new address.

**Test:** integration - recorded Wayback, Zenodo, figshare and Software Heritage responses yield `recovered` with the expected source and evidence; a Zenodo record that carries the paper's DOI but has no matching file name or checksum is stored as a rejected candidate and gives `not_found`; a record with a similar title but no matching identifier is not a candidate; a dead `raw.githubusercontent.com` data URL whose path exists in a Software Heritage snapshot is `recovered` with source `software_heritage`.

### R5: Recover vanished code repositories and notebooks

**User Story:** As a researcher, I want a deleted GitHub repository or notebook found in Software Heritage, so that the code can still be fetched and run.

#### Acceptance Criteria

1. WHEN a `code` link is `dead` THEN the system SHALL look the original URL up as an origin in Software Heritage.
2. WHEN Software Heritage has the origin with at least one visit THEN the system SHALL set the state `recovered` with source `software_heritage` and store the origin URL, the latest snapshot SWHID and that visit's date.
3. WHEN a `code` link is `recovered` from Software Heritage THEN the system SHALL make the stored origin URL and SWHID readable by code-pulse from the `link_checks` row.
4. WHEN a `notebook` link with source `github` (or a Colab notebook pointing to a GitHub file) is `dead` THEN the system SHALL look up the repository origin in Software Heritage and set `recovered` with source `software_heritage` only when the notebook's path exists in an archived snapshot, storing the content SWHID and the snapshot SWHID.
5. WHEN a `notebook` link with source `kaggle`, or a Drive-hosted Colab notebook, is `dead` THEN the system SHALL search no archive and set the overall recovery status `no_archive_source`.
6. WHEN a `code` link that is not on a code host is `dead` THEN the system SHALL look up an exact-URL Wayback snapshot archived with HTTP 2xx and count it as a match per R4.2.

**Test:** integration - a recorded Software Heritage origin and visit response yields `recovered` with the expected SWHID; a recorded "origin not found" yields `dead` with recovery status `not_found`; a dead GitHub notebook whose path exists in a snapshot is `recovered`, one whose path is absent is `dead` with `not_found`; a dead Kaggle notebook is `dead` with `no_archive_source` and no archive request is sent.

### R6: Recovery failures stay honest

**User Story:** As a journal editor, I want to know whether a dead link has no archived copy or whether the archive could not be asked, so that I do not treat an archive outage as permanent loss.

#### Acceptance Criteria

1. IF every recovery source for a dead link answers with no match THEN the system SHALL keep the state `dead` and set the recovery status `not_found`.
2. IF at least one recovery source was unavailable after retries and no source yielded a match THEN the system SHALL keep the state `dead`, set the recovery status `could_not_check` and store the names of the unavailable sources.
3. WHEN a link's state is `alive` or `could_not_check` THEN the system SHALL NOT run a recovery search for it.
4. THE system SHALL store `dead` and `could_not_check` as distinct values in every `link_checks` row and stage count.
5. WHEN a recovery search ends THEN the system SHALL store on the `link_checks` row one recovery status per searched source (`found`, `not_found` or `could_not_check`) and one overall recovery status: `found` if any source is `found`, `not_found` only if the applicable source set (criterion 7) is non-empty and every source in it is `not_found`, `no_archive_source` if the applicable set is empty, otherwise `could_not_check`.
6. THE check-and-recover function (R10) SHALL return `lost = true` only for a link whose state is `dead` and whose overall recovery status is `not_found` (a non-empty applicable set, all `not_found`) or `no_archive_source`, and `lost = false` for every other result, so that code-pulse and repair-loop key on that one value; `lost` SHALL never be true because an applicable set was searched only in part.
7. THE system SHALL use these applicable recovery sources per link kind: `data` and `supplementary` -> Wayback, Zenodo, figshare, plus Software Heritage when the URL points into a code host (R4.1); `code` on a code host -> Software Heritage; `code` elsewhere -> Wayback; `notebook` with source `github`, or a Colab notebook that points to a GitHub file -> Software Heritage; `notebook` with source `kaggle`, or a Drive-hosted Colab notebook -> none, recorded as `no_archive_source`.

**Test:** property-based (Hypothesis) - for generated link kinds, sources and per-source outcomes, the applicable set follows criterion 7, the overall status and `lost` follow criteria 5 and 6, `lost` is never true when any applicable source is `could_not_check` or unsearched, and an empty applicable set always gives `no_archive_source`; unit - with a stubbed Wayback outage and Zenodo and figshare no-match, the row is `dead` with overall recovery status `could_not_check` and per-source statuses `wayback: could_not_check, zenodo: not_found, figshare: not_found`.

### R7: Findings for link problems

**User Story:** As a lab team member, I want every dead or recovered link to appear as a finding card with its evidence, so that the report tells me what to fix and where the copy is.

#### Acceptance Criteria

1. WHEN a link is `dead` or `recovered` THEN the system SHALL write one `findings` card of class `plumbing` in the reports card schema, with the original URL, the reason, the HTTP evidence and, if recovered, the new address and its source.
2. WHEN a link is `could_not_check` THEN the system SHALL write a card stating "could not be checked" with the reason and the service or host that failed, and SHALL NOT state the link is dead.
3. WHEN a `dead` link has recovery status `could_not_check` THEN the card SHALL state that the archive search could not be completed and name the unavailable sources.

**Test:** unit - for each state and recovery status, the written card validates against the reports card schema and carries the stated fields.

### R8: Per-check history and changes

**User Story:** As a lab team member, I want each pulse to tell me what changed since the last one, so that a notification can say "2 links died since last week".

#### Acceptance Criteria

1. THE system SHALL keep every `link_checks` row of earlier runs; a new check SHALL add rows and SHALL NOT update or delete earlier runs' rows, except the confidential deletion of R13 and the same-run forced check of R10.5.
2. WHEN a link is checked THEN the system SHALL store on the new row the reference state: the state of the same artifact's most recent earlier check whose state is not `could_not_check`, or `none` if there is no such check.
3. WHEN the reference state is `alive` and the new state is `dead` or `recovered`, or the reference state is `recovered` and the new state is `dead`, THEN the system SHALL mark the row's transition `died`.
4. WHEN the reference state is `dead` and the new state is `recovered` or `alive` THEN the system SHALL mark the row's transition `came_back`.
5. WHEN the new state is `could_not_check` THEN the system SHALL mark the transition `not_checked`, and SHALL NOT count the link as died.
6. WHEN none of criteria 3-5 applies THEN the system SHALL mark the transition `first_check` if the reference state is `none` and `unchanged` otherwise.

**Test:** property-based (Hypothesis) - for generated sequences of per-check states including runs of `could_not_check`, the stored reference states and transitions match a reference function that skips `could_not_check` checks when choosing the previous state (so `alive`, `could_not_check`, `dead` gives `died`), and no earlier row changes.

### R9: Idempotent link checks

**User Story:** As a maintainer, I want the same external responses always to give the same link states, so that changes in a report reflect changes in the world and not in the checker.

#### Acceptance Criteria

1. WHEN the same artifacts are checked twice against the same recorded external responses THEN the system SHALL produce the same state, reason, recovery status, new address and source for every link.
2. WHEN a check is repeated within the same run THEN the system SHALL leave exactly one `link_checks` row per artifact and run.
3. THE classification and recovery logic SHALL depend only on the external responses, the artifact, the paper's identifiers and publication date, and the configuration.

**Test:** property-based (Hypothesis) - for generated artifacts and response sets, two independent checks give identical results and repeated checks in one run keep one row per artifact.

### R10: Check-and-recover library function for code-pulse

**User Story:** As a maintainer, I want code-pulse to check data URLs found in code with the same logic, so that a data link is judged the same way wherever it was found.

#### Acceptance Criteria

1. THE system SHALL expose one library function that takes an artifact and returns its state, reason, per-source and overall recovery status, `lost` flag (R6.6), new address and source.
2. WHEN code-pulse calls the function for an artifact with source `code` THEN the system SHALL write the result to `link_checks` exactly as in R1.2, R4, R5 and R8.
3. WHEN the function is called for a URL already checked in the same run without the `force_fresh` option THEN the system SHALL return the stored result without new requests.
4. THE `link_check` stage SHALL use the same function for every artifact it checks.
5. WHEN the function is called with `force_fresh = true` (used when a stage is retried after `dead` + recovery `could_not_check`) THEN the system SHALL send new requests to the original address and the recovery sources even within the same run, and SHALL replace that run's `link_checks` row for the artifact with the new result.

**Test:** integration - calling the function from a test harness for a `code` artifact writes the same row and result the stage writes for an equal artifact; a second same-run call returns the stored result with no request; a `force_fresh` call after a stubbed archive outage sends new requests, and with the archive now answering `not_found` the run's single row becomes `dead` + `not_found`.

### R11: Deterministic, LLM-free code

**User Story:** As a maintainer, I want the link pulse free of model calls, so that it is cheap, repeatable and cannot hallucinate a link state.

#### Acceptance Criteria

1. THE link pulse modules SHALL NOT import the model adapter or any provider SDK.
2. THE link pulse SHALL NOT use page text to decide a state; only status codes, network errors, archive metadata and identifiers SHALL be inputs.

**Test:** unit - an import-graph test over the link pulse package finds no import of the model adapter or of `openai`.

### R12: External call rules for link checks

**User Story:** As an operator, I want link checks to be bounded and polite to the hosts they touch, so that the pulse neither stalls nor gets the engine blocked.

#### Acceptance Criteria

1. THE system SHALL apply a configurable timeout to every link request (default 20 s, proposal).
2. THE system SHALL limit requests to one host to a configurable rate (default 1 request per second per host, proposal).
3. THE system SHALL send only HEAD and GET requests, without cookies or credentials, with a User-Agent naming Notebook Necromancer and a contact address from configuration.
4. WHEN a GET request is used for a check THEN the system SHALL read at most a configurable number of body bytes (default 64 KiB, proposal) and close the connection.
5. THE figshare client SHALL apply a timeout (default 30 s, proposal), a rate limit (default 1 request per second, proposal), exponential backoff for network errors only and caching of record lookups (default 24 h, proposal).
6. THE system SHALL NOT cache link states between runs; every check SHALL send live requests to the original address.

**Test:** unit - with a faked clock and stub server, request timing per host, headers sent, bytes read and figshare cache hits match the configuration.

### R13: Confidential link records

**User Story:** As a journal editor, I want a confidential submission's link records removed once the report exists, so that only the report remains.

#### Acceptance Criteria

1. WHEN the `confidential_cleanup` job (scheduler-events R20.6, enqueued once the report JSON is stored and PDF rendering and `recipe_learning` are terminal) runs for a confidential run THEN the system SHALL delete every `link_checks` row of that run.
2. WHILE no `confidential_cleanup` job has run for the run the system SHALL keep the run's `link_checks` rows.
3. WHEN a run is not confidential THEN the system SHALL keep its `link_checks` rows.

**Test:** integration - a synthetic confidential run keeps its `link_checks` rows until its `confidential_cleanup` job runs, then has none; a public run's rows remain.

## Open questions

1. Whether HTTP 401 and 403 should be `could_not_check` (R2.4). - Recommendation: yes; many data hosts block bots or require sign-in, and calling those links dead would break the "dead vs could not check" rule.
2. "Soft 404s" (a dead data URL that redirects to a host's home page with HTTP 200) are `alive` under R2. - Recommendation: accept for the hackathon; code-pulse's pre-download fails on such a URL and records it with evidence, without adding page-text heuristics to the link pulse.
3. Which Wayback snapshot to choose (R4.2). - Recommendation: the 2xx snapshot closest to the publication date; it is the version the paper's code most likely read.
4. Whether a dead code link on a code host should also try Wayback or a Zenodo–GitHub release. - Recommendation: no; product.md names Software Heritage for code, and a Zenodo release found by the resolver is already its own artifact; only code links outside code hosts use Wayback (R5.6).
5. Whether `alive` -> `recovered` should count as `died` in change notifications (R8.3). - Recommendation: yes; the original address did die, and the card already says a copy was found.
6. A dead Kaggle or Drive-hosted Colab notebook is `lost` at once (`no_archive_source`, R6.6). - Recommendation: accept; no public archive covers those hosts, and calling it "could not be checked" would retry forever.
