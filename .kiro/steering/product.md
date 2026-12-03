---
inclusion: always
---

# Product: Notebook Necromancer

Source of truth: `docs/product.md`. This file is the short version; when they disagree, the product document wins and this file gets fixed.

## What it is

A web panel and engine that keep watching the code and data published with scientific papers after publication. A user adds a paper, a person or an institution; at the chosen interval the engine checks every link and notebook underneath, tries to repair what broke inside a sandbox, and delivers a report with notifications.

Three layers, one continuous watch:

- **Link pulse:** checks data, code and supplementary links; looks for dead data links on the Wayback Machine and Zenodo and for vanished repos on Software Heritage.
- **Code pulse:** rebuilds the environment as of the publication date and re-runs the notebook; when code breaks, agents repair the plumbing in a sandbox and keep only fixes that were tried and work.
- **Result verification:** compares produced numbers and figures with the paper and labels each claim replicated / partial / not replicated.

Run final states: **working**, **repaired**, **unrepairable**, **data missing**. Verification levels: 0 static check, 1 smoke test, 2 critical cells, 3 full replication.

## Who it is for

1. **Journal editorial teams and data editors** (first customers): an automatic reproducibility report for each new submission, ready for the reviewer.
2. **Lab teams:** periodic reports and tried fixes for all of a lab's papers.
3. **University repositories and libraries:** periodic link pulse and recovery.
4. **Researchers and ML engineers replicating a paper:** the public pulse board.

## Honesty rules

- Lost data is never fabricated. It is reported as "data missing", and that result is a finding too.
- Necromancer fixes the plumbing, not the science. Formulas, parameters and data cleaning rules are never changed; such problems are flagged "needs the author's attention".
- It never touches anyone's repository: no PRs, no pushes, no published code copies. The report carries the tried fixes; the decision stays with the scientist.
- "Replicated" comes from measurement, not from the LLM. The repairer never sees target numbers; only the verifier does.
- "Replicated on critical cells" means the cells behind the main results ran on the full data and matched; the rest of the notebook was not run. Level 2 never falls back to a sample; over its budget the claims are "could not be checked". The report says so.
- Qualitative claims are labeled "LLM assessment, low confidence"; a human makes the final call.
- "Link dead" and "could not be checked" are different states. If an external service is down, the report says so.
- Public wording: "most of the code does not run", never "the papers are wrong". Public labels are "Reproducible", "Reproducible with a tested fix", "Code or data unavailable", "Not automatically repairable" and "Not checked yet"; never "dead". No author pre-approval for the public board; every paper page has a one-click removal request.

The full invariant list for code lives in `necro-rules.md`.
